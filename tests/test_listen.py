"""Long waits from the CLI: chained polls, first-line return, line format, exit codes and shown-once ids."""

import json
import re
import sys

import pytest

from agent_board import cli, cli_wait, client
from agent_board.clock import FakeClock
from agent_board.errors import SessionReplaced
from agent_board.paths import Paths
from agent_board.store_identity import Session


TIMEOUT = {"timeout": True}
REPLACED = {"replaced": True}
POST = {"id": "e-1", "task_id": "T1", "subject": "T1", "type": "post", "author": "observer",
        "data": {"text": "@worker ready for review"}, "delivery": "action"}
INFO = {"id": "e-2", "task_id": "T1", "subject": "T1", "type": "post", "author": "observer",
        "data": {"text": "progress"}, "delivery": "info"}
ENTRIES = {"entries": [POST, INFO]}


def _action(event_id, kind, data, subject="T3"):
    return {"id": event_id, "task_id": subject if subject.startswith("T") else None, "subject": subject, "type": kind,
            "author": "observer", "data": data, "delivery": "action"}


@pytest.fixture
def board_wait(monkeypatch, capsys):
    clock = FakeClock()
    monkeypatch.setattr(cli_wait, "monotonic", clock.now)
    monkeypatch.setattr(cli_wait, "sleep", clock.advance)
    wall = FakeClock(1_000_000)
    monkeypatch.setattr(cli_wait, "time", wall.now)
    handle = {"value": "abc"}
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", handle["value"], "unused"))

    def run(args, replies, *, early_timeout=False, arrive_after=None):
        calls = []
        responses = iter(replies)

        def request(client, method, path, *, deadline=None, **fields):
            assert (method, path) == ("POST", "/wait")
            calls.append(fields)
            reply = next(responses)
            if isinstance(reply, Exception):
                raise reply
            if reply == TIMEOUT and not early_timeout:
                clock.advance(fields["timeout"])
            elif arrive_after is not None and reply != TIMEOUT:
                clock.advance(arrive_after)
            return reply

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", f"worker@{handle['value']}", *args])
        started = clock.now()
        status = cli.main()
        return status, capsys.readouterr(), calls, clock.now() - started

    run.handle = handle
    run.wall = wall
    return run


def _timeouts(calls):
    return [call["timeout"] for call in calls]


def test_ten_minute_wait_polls_past_thirty_seconds(board_wait):
    status, output, calls, _ = board_wait(["wait", "--timeout", "10m"], [TIMEOUT, TIMEOUT, TIMEOUT, ENTRIES])
    assert status == 0 and not output.err
    assert _timeouts(calls) == [30, 30, 30, 30]
    assert all(call["mode"] == "all" for call in calls)


def test_wait_returns_within_one_poll_of_a_new_line(board_wait):
    # The event arrives 15 s into the second poll, 45 s after the wait began.
    status, output, calls, elapsed = board_wait(["wait", "--timeout", "10m"], [TIMEOUT, ENTRIES], arrive_after=15)
    assert status == 0 and "e-1 action" in output.out
    assert _timeouts(calls) == [30, 30] and elapsed < 75


def test_overlong_timeout_is_a_parse_error_naming_the_limit(board_wait, capsys):
    with pytest.raises(SystemExit) as error:
        board_wait(["wait", "--timeout", "61m"], [])
    assert error.value.code == 2
    assert "60m" in capsys.readouterr().err


@pytest.mark.parametrize(("args", "expected"), [
    ([], [30]),
    (["--timeout", "65s"], [30, 30, 5]),
    (["--timeout", "60m"], [30] * 120),
])
def test_empty_waits_consume_the_whole_budget_then_exit_one(board_wait, args, expected):
    status, output, calls, _ = board_wait(["wait", *args], [TIMEOUT] * len(expected))
    assert (status, output.out, _timeouts(calls)) == (1, "timeout\n", expected)


def test_zero_timeout_checks_once(board_wait):
    status, output, calls, _ = board_wait(["wait", "--timeout", "0"], [TIMEOUT])
    assert (status, output.out, _timeouts(calls)) == (1, "timeout\n", [0])


def test_early_server_timeout_pads_the_poll_instead_of_spinning(board_wait):
    status, output, calls, elapsed = board_wait(["wait", "--timeout", "5s"], [TIMEOUT], early_timeout=True)
    assert (status, output.out, _timeouts(calls)) == (1, "timeout\n", [5])
    assert elapsed == 5


def test_replaced_exits_four_and_says_stop(board_wait):
    status, output, calls, _ = board_wait(["wait", "--timeout", "10m"], [TIMEOUT, REPLACED])
    assert status == 4 and len(calls) == 2
    assert output.out.startswith("replaced") and "stop this loop" in output.out


def test_replaced_json_keeps_the_marker(board_wait):
    status, output, _, _ = board_wait(["--json", "wait"], [REPLACED])
    assert (status, json.loads(output.out)) == (4, REPLACED)


def test_session_error_ends_the_wait_with_exit_three(board_wait):
    status, output, calls, _ = board_wait(["wait", "--timeout", "10m"], [TIMEOUT, SessionReplaced()])
    assert (status, output.out, len(calls)) == (3, "", 2)
    assert output.err.startswith("session_replaced")


def test_every_line_starts_with_the_event_id(board_wait):
    status, output, _, _ = board_wait(["wait"], [ENTRIES])
    lines = output.out.splitlines()
    assert status == 0 and lines
    assert all(re.match(r"e-[1-9][0-9]* ", line) for line in lines), lines
    assert lines[0].startswith("e-1 action T1 observer post")
    assert lines[1].startswith("e-1 clear: ")
    assert lines[2].startswith("e-2 info T1 observer post progress")


@pytest.mark.parametrize(("event", "clear"), [
    (_action("e-7", "review.request", {"commit": "abc1234"}),
     'board ack e-7 now, then board review verdict T3 --commit abc1234 --cause e-7 pass|findings "..."'),
    (_action("e-7", "question.ask", {"question_id": "Q-12", "question": "which?"}), 'board answer Q-12 "..."'),
    (_action("e-7", "task.create", {"text": "brief"}), "board task claim T3 --new-worktree --cause e-7, or board ack e-7"),
    (_action("e-7", "task.assign", {"builder": "worker"}), "board task claim T3 --new-worktree --cause e-7, or board ack e-7"),
    (_action("e-7", "decision.answer", {"decision_id": "D-4", "answer": "A"}), "act with --cause e-7, or board ack e-7"),
    (_action("e-7", "verdict", {"result": "pass", "commit": "abc1234", "text": "ok"}), "board ack e-7 after board read T3"),
    (_action("e-7", "claim.lost", {"claim_id": "c-3"}), "board ack e-7; stop editing T3"),
    (_action("e-7", "post", {"text": "@worker hi"}), 'reply with board post T3 "..." --cause e-7, or board ack e-7'),
    (_action("e-7", "state.stale", {"claim_id": "c-3"}),
     "board task claim T3 from your worktree; if refused, post once and wait for the lead"),
    (_action("e-7", "doc.review.request", {"version": 2, "reviewer": "worker"}, subject="DOC-5"),
     'board doc review verdict DOC-5 --version 2 pass|findings "..."'),
    (_action("e-7", "future.kind", {"text": "x"}), "board ack e-7"),
])
def test_each_action_kind_has_its_clear_line(board_wait, event, clear):
    status, output, _, _ = board_wait(["wait"], [{"entries": [event]}])
    assert status == 0
    assert output.out.splitlines()[1] == f"e-7 clear: {clear}"


@pytest.mark.parametrize("event", [
    _action("e-7", "review.request", {"commit": "abc1234; rm -rf"}),
    _action("e-7", "question.ask", {"question_id": "Q-1 extra"}),
    _action("e-7", "post", {"text": "x"}, subject="T3 --all"),
])
def test_a_clear_line_never_echoes_an_unvalidated_value(board_wait, event):
    status, output, _, _ = board_wait(["wait"], [{"entries": [event]}])
    clear = output.out.splitlines()[1]
    assert status == 0 and clear == "e-7 clear: board ack e-7"


def test_json_actions_carry_their_clear_line(board_wait):
    status, output, _, _ = board_wait(["--json", "wait"], [ENTRIES])
    entries = json.loads(output.out)["entries"]
    assert status == 0
    assert entries[0]["clear"].startswith("reply with board post T1")
    assert "clear" not in entries[1]


def test_printed_actions_are_sent_as_seen_once_on_the_next_wait(board_wait):
    _, first, calls, _ = board_wait(["wait"], [ENTRIES])
    assert "seen" not in calls[0] and "e-1 action" in first.out
    _, _, calls, _ = board_wait(["wait", "--timeout", "65s"], [TIMEOUT, TIMEOUT, TIMEOUT])
    # Only the first poll reports the ids; the server keeps them for 30 minutes from then.
    assert [call.get("seen") for call in calls] == [["e-1"], None, None]
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_info_ids_are_never_reported_as_seen(board_wait):
    board_wait(["wait"], [{"entries": [INFO]}])
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_seen_holds_the_last_page_only_and_at_most_fifty_ids(board_wait):
    page = {"entries": [_action(f"e-{n}", "post", {"text": "@worker"}) for n in range(1, 61)]}
    board_wait(["wait"], [page])
    _, _, calls, _ = board_wait(["wait"], [{"entries": [_action("e-99", "post", {"text": "@worker"})]}])
    assert calls[0]["seen"] == [f"e-{n}" for n in range(1, 51)]
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert calls[0]["seen"] == ["e-99"]


def test_a_lost_reply_never_reports_the_same_page_twice(board_wait):
    # The ids are taken off the file before they are sent: a retry cannot restart the server's window.
    board_wait(["wait"], [ENTRIES])
    status, _, calls, _ = board_wait(["wait"], [client.Unreachable()])
    assert status == 3 and calls[0]["seen"] == ["e-1"]
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_an_old_page_is_not_reported_after_thirty_minutes(board_wait):
    board_wait(["wait"], [ENTRIES])
    board_wait.wall.advance(30 * 60)
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_a_page_of_repeats_is_not_returned_and_does_not_spin(board_wait):
    board_wait(["wait"], [ENTRIES])
    # The server's window holds at most 50 ids, so with 51 pending it can hand back an action
    # this window already printed. The client keeps its own 30-minute record and waits instead.
    repeat = {"entries": [POST]}
    status, output, calls, elapsed = board_wait(["wait", "--timeout", "65s"], [repeat, repeat, repeat], early_timeout=True)
    assert (status, output.out) == (1, "timeout\n")
    assert _timeouts(calls) == [30, 30, 5] and elapsed == 65


def test_a_repeat_after_thirty_minutes_is_returned_again(board_wait):
    board_wait(["wait"], [ENTRIES])
    board_wait.wall.advance(30 * 60)
    status, output, _, _ = board_wait(["wait"], [{"entries": [POST]}])
    assert status == 0 and output.out.startswith("e-1 action")


def test_new_lines_next_to_a_repeat_are_returned_alone(board_wait):
    board_wait(["wait"], [ENTRIES])
    newer = {**POST, "id": "e-3"}
    status, output, _, _ = board_wait(["--json", "wait"], [{"entries": [POST, newer]}])
    assert status == 0 and [entry["id"] for entry in json.loads(output.out)["entries"]] == ["e-3"]


def test_an_unwritable_record_prints_the_page_then_stops_the_loop(board_wait, monkeypatch):
    def refuse(path, text):
        raise PermissionError()

    monkeypatch.setattr(cli_wait, "_write_private", refuse)
    status, output, _, _ = board_wait(["wait"], [ENTRIES])
    assert status == 3 and output.out.startswith("e-1 action")
    assert output.err.startswith("local_files")


@pytest.mark.parametrize("cached", ["e-9999999999999999999", "e-01", "e-1x"])
def test_a_cached_id_outside_the_server_bounds_is_dropped(board_wait, cached):
    board_wait(["wait"], [ENTRIES])
    seen = Paths().sessions / "worker@abc.seen"
    record = json.loads(seen.read_text(encoding="utf-8"))
    record["report"] = [cached]
    record["shown"][cached] = record["shown"]["e-1"]
    seen.write_text(json.dumps(record), encoding="utf-8")
    status, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert status == 1 and "seen" not in calls[0]


def test_replaced_wait_reports_seen_and_writes_nothing_new(board_wait):
    board_wait(["wait"], [ENTRIES])
    _, _, calls, _ = board_wait(["wait"], [REPLACED])
    assert calls[0]["seen"] == ["e-1"]
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_seen_belongs_to_one_window_handle(board_wait):
    board_wait(["wait"], [ENTRIES])
    board_wait.handle["value"] = "def"
    _, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert "seen" not in calls[0]


def test_a_damaged_seen_file_shows_actions_again(board_wait):
    board_wait(["wait"], [ENTRIES])
    seen = Paths().sessions / "worker@abc.seen"
    seen.write_text("not json", encoding="utf-8")
    status, _, calls, _ = board_wait(["wait"], [TIMEOUT])
    assert status == 1 and "seen" not in calls[0]


def test_seen_file_is_private(board_wait):
    board_wait(["wait"], [ENTRIES])
    seen = Paths().sessions / "worker@abc.seen"
    assert seen.stat().st_mode & 0o077 == 0
    assert json.loads(seen.read_text(encoding="utf-8")) == {"report": ["e-1"], "shown": {"e-1": 1_000_000}}


def test_listen_is_the_same_long_wait(board_wait):
    status, output, calls, _ = board_wait(["listen", "--timeout", "65s"], [TIMEOUT, TIMEOUT, ENTRIES])
    assert status == 0 and "e-1 action" in output.out
    assert _timeouts(calls) == [30, 30, 5]


def test_deadline_passes_before_client_sends_final_poll(monkeypatch, capsys):
    clock = FakeClock()
    monkeypatch.setattr(cli_wait, "monotonic", clock.now)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", "wait", "--timeout", "0.000001s"])

    def time_before_send():
        clock.advance(0.000002)
        return clock.now()

    monkeypatch.setattr(client, "monotonic", time_before_send)
    monkeypatch.setattr(client.Client, "_send", lambda *args, **kwargs: TIMEOUT)

    status = cli.main()
    output = capsys.readouterr()
    assert (status, output.out, output.err) == (1, "timeout\n", "")


@pytest.mark.parametrize(("duration", "status"), [("5s", 1), ("1m", 3)])
def test_socket_timeout_is_terminal_only_at_overall_deadline(monkeypatch, capsys, duration, status):
    clock = FakeClock()
    monkeypatch.setattr(cli_wait, "monotonic", clock.now)
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", "wait", "--timeout", duration])

    def socket_timeout(self, request, *, timeout):
        clock.advance(timeout)
        raise TimeoutError()

    monkeypatch.setattr(client.Client, "_send", socket_timeout)
    assert cli.main() == status
    output = capsys.readouterr()
    if status == 1:
        assert output.out == "timeout\n"
    else:
        assert output.err.startswith("unreachable ")
