"""Long waits from the CLI: chained polls, first-line return, line format, exit codes and shown-once ids."""

import json
import re
import sys

import pytest

from agent_board import cli, cli_wait, client
from agent_board.clock import FakeClock
from agent_board.errors import InvalidInput, SessionReplaced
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
    handle = {"value": "abc"}
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session("worker", handle["value"], "unused"))

    def run(args, replies, *, early_timeout=False, arrive_after=None, wake=None):
        calls = []
        responses = iter(replies)

        def request(client, method, path, *, deadline=None, **fields):
            if (method, path) == ("GET", "/wake"):
                return wake or {}
            assert (method, path) == ("POST", "/wait")
            calls.append(fields)
            reply = next(responses)
            if isinstance(reply, Exception):
                raise reply
            timeout = isinstance(reply, dict) and reply.get("timeout") is True
            if timeout and not early_timeout:
                clock.advance(fields["timeout"])
            elif arrive_after is not None and not timeout:
                clock.advance(arrive_after)
            return reply

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", f"worker@{handle['value']}", *args])
        started = clock.now()
        status = cli.main()
        return status, capsys.readouterr(), calls, clock.now() - started

    run.handle = handle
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


def test_a_stale_claim_names_the_lead_route_for_a_ready_claude_channel(board_wait):
    stale = _action("e-7", "state.stale", {"claim_id": "c-3"})
    wake = {"agent": "worker", "method": "claude_channel", "wake": "verified", "binding_state": "ready"}
    status, output, _, _ = board_wait(["wait"], [{"entries": [stale]}], wake=wake)
    assert status == 0
    assert output.out.splitlines()[1] == (
        'e-7 clear: board ask T3 lead "Please run board task assign T3 --builder worker --restart --cause e-7" '
        "--cause e-7, then wait for the lead's notice; if refused with no_route, no other agent leads this channel, "
        "so tell your user; recovering the claim yourself ends this terminal's wake"
    )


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


def test_every_poll_opts_in_to_server_show_once_and_reports_nothing(board_wait):
    board_wait(["wait"], [ENTRIES])
    status, _, calls, _ = board_wait(["wait", "--timeout", "65s"], [TIMEOUT, TIMEOUT, ENTRIES])
    assert status == 0
    assert calls == [{"timeout": 30, "mode": "all", "show_once": True},
                     {"timeout": 30, "mode": "all", "show_once": True},
                     {"timeout": 5, "mode": "all", "show_once": True}]


def test_wait_keeps_no_local_seen_file(board_wait):
    board_wait(["wait"], [ENTRIES])
    assert not list(Paths().sessions.glob("*.seen"))


def test_a_timeout_with_shown_actions_still_pending_says_how_many(board_wait):
    status, output, _, _ = board_wait(["wait", "--timeout", "65s"], [
        {"timeout": True, "backlog": 9}, {"timeout": True, "backlog": 2}, {"timeout": True, "backlog": 3},
    ])
    assert (status, output.err) == (1, "")
    assert output.out == "timeout; 3 pending actions were already shown. See them with board whoami\n"


def test_one_shown_action_still_pending_is_singular(board_wait):
    status, output, _, _ = board_wait(["wait"], [{"timeout": True, "backlog": 1}])
    assert (status, output.out) == (1, "timeout; 1 pending action was already shown. See it with board whoami\n")


def test_a_timeout_with_no_backlog_is_a_plain_timeout(board_wait):
    status, output, _, _ = board_wait(["wait"], [{"timeout": True, "backlog": 0}])
    assert (status, output.out) == (1, "timeout\n")


def test_json_timeout_keeps_the_backlog(board_wait):
    status, output, _, _ = board_wait(["--json", "wait"], [{"timeout": True, "backlog": 3}])
    assert status == 1 and json.loads(output.out) == {"timeout": True, "backlog": 3}


@pytest.mark.parametrize("backlog", [-1, True, "3", 1.5, None])
def test_a_malformed_backlog_is_an_invalid_response(board_wait, backlog):
    status, output, _, _ = board_wait(["wait"], [{"timeout": True, "backlog": backlog}])
    assert (status, output.out) == (3, "") and output.err.startswith("invalid_response")


def test_a_server_that_refuses_show_once_must_be_restarted(board_wait):
    # A server older than this CLI rejects the show_once field as invalid input.
    status, output, calls, _ = board_wait(["wait", "--timeout", "10m"], [InvalidInput()])
    assert (status, output.out) == (3, "") and len(calls) == 1
    assert output.err == ("server_outdated: the board server is older than this CLI. "
                          "Fix: restart it with board down && board up\n")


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
