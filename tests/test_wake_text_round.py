"""Wake texts a woken Claude chat reads: stale-claim route, reclaim warning, enable hint, replaced session."""

from contextlib import closing
import json
import os
import re
import shlex
import sys
from threading import Event, Thread

import pytest

from agent_board import cli, wake_claude
from agent_board.client import Client
from agent_board.errors import Busy, InvalidTransition, SessionReplaced
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_repo import Repository
from conftest import COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli as cli_runner  # noqa: F401
from test_wake_claude import BINDING, FAKE_SESSION, SELECTOR
from agent_board.wake_channel_registry import LEASE_SECONDS, ChannelNotice
from test_wake_join_claude import _BINDING, _INSTANCE, _connect, _reviewer_task, _seed, _session, board  # noqa: F401

STALE = {"id": "e-7", "task_id": "T3", "subject": "T3", "type": "state.stale", "author": "system",
         "data": {"claim_id": "c-3"}, "delivery": "action"}
OLD_STALE_LINE = "e-7 clear: board task claim T3 from your worktree; if refused, post once and wait for the lead"
LEAD_ROUTE_LINE = ('e-7 clear: board ask T3 lead "Please run board task assign T3 --builder claude-reviewer --restart '
                   '--cause e-7" --cause e-7, then wait for the lead\'s notice; if refused with no_route, no other agent '
                   "leads this channel, so tell your user; recovering the claim yourself ends this terminal's wake")
READY_CLAUDE = {"agent": "claude-reviewer", "method": "claude_channel", "wake": "verified", "binding_state": "ready"}


def _run(monkeypatch, capsys, args, replies):
    """Run the CLI in process against canned replies; return status, output and the requests made."""
    calls = []

    def request(self, method, path, **fields):
        calls.append((method, path))
        reply = replies[(method, path)]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)
    monkeypatch.setattr(Client, "request", request)
    monkeypatch.setattr(sys, "argv", ["board", "--as", SELECTOR, *args])
    status = cli.main()
    return status, capsys.readouterr(), calls


# --- Stale duty on the pending page -----------------------------------------------------------------


def test_pending_names_the_lead_route_for_a_chat_with_a_ready_claude_binding(monkeypatch, capsys):
    replies = {("GET", "/pending"): {"entries": [STALE]}, ("GET", "/wake"): READY_CLAUDE}
    status, output, calls = _run(monkeypatch, capsys, ["pending"], replies)
    assert status == 0 and LEAD_ROUTE_LINE in output.out.splitlines()
    assert calls == [("GET", "/pending"), ("GET", "/wake")]


def test_pending_json_carries_the_same_lead_route(monkeypatch, capsys):
    replies = {("GET", "/pending"): {"entries": [STALE]}, ("GET", "/wake"): READY_CLAUDE}
    status, output, _ = _run(monkeypatch, capsys, ["--json", "pending"], replies)
    assert status == 0
    assert json.loads(output.out)["entries"][0]["clear"] == LEAD_ROUTE_LINE.removeprefix("e-7 clear: ")


@pytest.mark.parametrize("wake", [
    {"agent": "claude-reviewer", "wake": "verified", "binding_state": "ready"},  # a Codex or other binding
    {**READY_CLAUDE, "binding_state": "expired"},
    {**READY_CLAUDE, "binding_state": "awaiting_verification"},
    {**READY_CLAUDE, "agent": "Not A Name; rm"},
    {"agent": "claude-reviewer", "wake": None},
    {key: value for key, value in READY_CLAUDE.items() if key != "agent"},
    Busy(),
])
def test_pending_keeps_the_stale_line_for_every_other_caller(monkeypatch, capsys, wake):
    replies = {("GET", "/pending"): {"entries": [STALE]}, ("GET", "/wake"): wake}
    status, output, _ = _run(monkeypatch, capsys, ["pending"], replies)
    assert status == 0 and OLD_STALE_LINE in output.out.splitlines()


def test_pending_without_a_stale_duty_makes_no_extra_read(monkeypatch, capsys):
    question = {**STALE, "type": "question.ask", "data": {"question_id": "Q-2"}}
    status, output, calls = _run(monkeypatch, capsys, ["pending"], {("GET", "/pending"): {"entries": [question]}})
    assert status == 0 and 'e-7 clear: board answer Q-2 "..."' in output.out.splitlines()
    assert calls == [("GET", "/pending")]


@pytest.mark.parametrize("command", [["wait"], ["wait", "--needs-me"], ["listen", "--directed"]])
@pytest.mark.parametrize(("wake", "line"), [(READY_CLAUDE, LEAD_ROUTE_LINE), (Busy(), OLD_STALE_LINE)])
def test_wait_and_listen_print_the_same_stale_step_as_pending(monkeypatch, capsys, command, wake, line):
    replies = {("POST", "/wait"): {"entries": [dict(STALE)]}, ("GET", "/wake"): wake}
    status, output, calls = _run(monkeypatch, capsys, [*command, "--timeout", "0"], replies)
    assert status == 0 and line in output.out.splitlines()
    assert calls == [("POST", "/wait"), ("GET", "/wake")]


@pytest.mark.parametrize("kind", [["state.stale"], {"state.stale": 1}, 7, None])
def test_a_malformed_event_type_is_an_invalid_reply_not_a_crash(monkeypatch, capsys, kind):
    replies = {("GET", "/pending"): {"entries": [{**STALE, "type": kind}]}}
    status, output, calls = _run(monkeypatch, capsys, ["pending"], replies)
    assert status != 0 and output.out == "" and output.err.startswith("invalid_response")
    assert calls == [("GET", "/pending")]


def test_wait_without_a_stale_duty_makes_no_extra_read(monkeypatch, capsys):
    question = {**STALE, "type": "question.ask", "data": {"question_id": "Q-2"}}
    status, _, calls = _run(monkeypatch, capsys, ["wait", "--timeout", "0"], {("POST", "/wait"): {"entries": [question]}})
    assert status == 0 and calls == [("POST", "/wait")]


def test_whoami_and_wait_print_the_lead_route_of_a_woken_chat_on_a_real_board(board, cli_runner):
    _, duty = _woken_stale_chat(board, cli_runner)
    line = f"{duty['id']} clear: {duty['clear']}"
    assert " lead " in line
    assert line in cli_runner.ok(REVIEWER, "whoami").splitlines()
    assert line in cli_runner.ok(REVIEWER, "wait", "--needs-me", "--timeout", "0").splitlines()


# --- Enable hint ------------------------------------------------------------------------------------


def test_claude_enable_on_a_disconnected_binding_says_to_run_channel_setup_again(monkeypatch, capsys):
    replies = {("POST", "/wake/enable"): InvalidTransition(),
               ("GET", "/wake"): {"agent": "claude-reviewer", "parent_route": "off", "wake": "stale"}}
    status, output, calls = _run(monkeypatch, capsys, ["wake", "enable", "--claude-channel", BINDING], replies)
    assert status == 3 and output.out == ""
    assert output.err == (
        "invalid_transition This selector's terminal channel is not connected for that binding. "
        "Run board wake channel-setup with your current selector, launch Claude with the new line, "
        "then run the enable command it prints.\n"
    )
    assert "parent-route" not in output.err and BINDING not in output.err
    assert calls == [("POST", "/wake/enable"), ("GET", "/wake")]


@pytest.mark.parametrize("state", ["pending", "approved", "verified"])
def test_enable_and_wake_show_name_the_same_step_for_a_disconnected_channel(board, cli_runner, state):
    _seed(board, state=state)
    shown = cli_runner.ok(REVIEWER, "wake", "show")
    refused = cli_runner.call(REVIEWER, "wake", "enable", "--claude-channel", _BINDING)
    step = "Channel disconnected. In Claude Code, open /mcp and reconnect agent-board."
    assert step in shown
    assert refused.returncode == 3 and refused.stderr == f"invalid_transition {step}\n"
    assert _BINDING not in shown + refused.stderr


@pytest.mark.parametrize(("args", "wake", "reads"), [
    (["--claude-channel", BINDING], {"agent": "claude-reviewer", "parent_route": "on"}, 1),
    (["--claude-channel", BINDING], Busy(), 1),
    (["--codex-thread", BINDING], None, 0),
])
def test_enable_keeps_the_parent_route_hint_only_when_it_may_apply(monkeypatch, capsys, args, wake, reads):
    replies = {("POST", "/wake/enable"): InvalidTransition(), ("GET", "/wake"): wake}
    status, output, calls = _run(monkeypatch, capsys, ["wake", "enable", *args], replies)
    assert status == 3
    assert output.err == "invalid_transition Turn parent routing off first (board wake parent-route off)\n"
    assert len(calls) == 1 + reads


# --- Connector on a replaced session ------------------------------------------------------------------


def test_poll_stops_on_a_replaced_session_after_retrying_a_transient_error(monkeypatch):
    replies = iter([Busy(), SessionReplaced()])
    calls, delays, errors, content = [], [], [], []

    class Board:
        def request(self, *_args, **_fields):
            calls.append("poll")
            raise next(replies)

    stop = Event()
    real_wait = stop.wait
    monkeypatch.setattr(stop, "wait", lambda delay: delays.append(delay) or real_wait(0))
    wake_claude._poll(Board(), SELECTOR, BINDING, BINDING, content.append, stop, errors.append)
    assert calls == ["poll", "poll"] and delays == [1.0]
    assert errors == ["busy", "session_replaced"] and content == []
    assert stop.is_set()


def test_connector_exits_cleanly_on_a_replaced_session_with_stdin_still_open(tmp_path):
    from http.server import BaseHTTPRequestHandler
    from socketserver import UnixStreamServer

    from test_wake_claude import _receive, _send

    paths = Paths()
    paths.save_session(FAKE_SESSION)
    polls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            polls.append(self.path)
            raw = json.dumps({"error": "session_replaced"}).encode()
            self.send_response(409)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with UnixStreamServer(str(paths.socket), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            process = wake_claude_process()
            with process:
                _send(process.stdin, method="initialize", id="init", params={"protocolVersion": "2025-11-25"})
                assert "result" in _receive(process.stdout)
                _send(process.stdin, method="notifications/initialized")
                try:
                    assert process.wait(timeout=5) == 0, "the connector must exit on its own"
                finally:
                    if process.poll() is None:
                        process.kill()
                assert process.stdout.read() == b"", "no notice may reach the chat"
                assert process.stderr.read() == b"Claude channel poll: session_replaced\n"
                assert polls == ["/wake/channel/next"]
        finally:
            server.shutdown()


def test_the_stdin_reader_returns_a_partial_last_line_at_eof():
    reader, writer = os.pipe()
    try:
        os.write(writer, b'{"id":1}\n{"id":2}')
        os.close(writer)
        frames = wake_claude._Frames(reader, Event())
        assert [frames.readline() for _ in range(3)] == [b'{"id":1}\n', b'{"id":2}', b""]
    finally:
        os.close(reader)


def test_the_stdin_reader_sleeps_between_stop_checks_instead_of_spinning():
    reader, writer = os.pipe()
    stop, waits = Event(), []

    class Ready:
        def poll(self, timeout):
            waits.append(timeout)
            stop.set()
            return []

    try:
        frames = wake_claude._Frames(reader, stop)
        frames._ready = Ready()
        assert frames.readline() == b"" and len(waits) == 1
        assert 50 <= waits[0] <= 1000, "a zero wait would spin a core; a long one would delay the exit"
    finally:
        os.close(reader)
        os.close(writer)


def wake_claude_process():
    from test_wake_claude import _connector

    return _connector()


def test_connector_on_a_rotated_session_stops_and_its_lease_lapses(board, cli_runner):
    task = _reviewer_task(board.http)
    cli_runner.data(REVIEWER, "task", "claim", task, "--worktree", ".")
    board.http.clock.advance(601)
    _seed(board)
    old = _session(board.http)
    stop, errors, content = Event(), [], []
    worker = Thread(target=wake_claude._poll, args=(Client(Paths().socket, old), f"{REVIEWER}@{old.handle}", _BINDING,
                                                     _INSTANCE, content.append, stop, errors.append), daemon=True)
    worker.start()
    for _ in range(300):
        if board.registry.holds(REVIEWER, old.handle):
            break
        stop.wait(0.01)
    assert board.registry.holds(REVIEWER, old.handle)

    cli_runner.data(REVIEWER, "task", "reclaim", task)
    # A notice offered to the old lease ends the held poll at once, as a later poll would within its hold.
    outcome = board.registry.send(REVIEWER, old.handle, _BINDING, ChannelNotice(1, count=1, generation=1), timeout=2)

    worker.join(timeout=5)
    try:
        assert not worker.is_alive(), ("the poll loop must stop instead of retrying a replaced session", errors)
        assert errors == ["session_replaced"] and content == [] and stop.is_set() and outcome != "sent"
        board.lease_clock.now += LEASE_SECONDS
        assert not board.registry.holds(REVIEWER, old.handle)
    finally:
        stop.set()


# --- Reclaim warning ----------------------------------------------------------------------------------


def _stale_claim(board, cli_runner):
    task = _reviewer_task(board.http)
    cli_runner.data(REVIEWER, "task", "claim", task, "--worktree", ".")
    board.http.clock.advance(601)
    return task


def test_reclaim_by_task_claim_warns_that_it_ended_this_terminals_wake(board, cli_runner):
    task = _stale_claim(board, cli_runner)
    _seed(board)
    result = cli_runner.call(REVIEWER, "task", "claim", task)
    assert result.returncode == 0, result.stderr
    out = result.stdout.splitlines()
    assert out[0].startswith(f"reclaimed {task} ") and out[1].startswith(f"board --as {REVIEWER}@")
    assert (f"Warning: Wake has ended for this terminal. To restore it, run {out[1]} wake channel-setup, "
            "launch Claude with the new line, and get the lead's approval for its enable command.") in result.stderr
    assert _BINDING not in result.stdout + result.stderr


@pytest.mark.parametrize("state", [None, "off"])
def test_reclaim_without_a_live_claude_binding_prints_no_wake_warning(board, cli_runner, state):
    task = _stale_claim(board, cli_runner)
    if state is not None:
        _seed(board, state=state)
    result = cli_runner.call(REVIEWER, "task", "claim", task)
    assert result.returncode == 0, result.stderr
    assert "wake" not in result.stderr


# --- The lead route, run as printed --------------------------------------------------------------------


def _woken_stale_chat(board, cli_runner):
    """A chat with a ready Claude binding and a stale claim; return its task and printed clear line."""
    task = _stale_claim(board, cli_runner)
    with closing(Store(board.http.database, clock=board.http.clock)) as store:
        store.expire_due()
        with store._write():
            branch = Repository.inspect(board.http.repo).branch
            store._db.execute("UPDATE channels SET branch=? WHERE channel=?", (branch, CHANNEL))
    _seed(board)
    _connect(board)
    return task, _stale_step(cli_runner, task)


def _stale_step(cli_runner, task):
    page = cli_runner.data(REVIEWER, "pending")
    return next(entry for entry in page["entries"] if entry["type"] in ("state.stale", "claim.stale"))


def _printed_ask(duty):
    """The whole ask command of a stale line, as a shell would split it."""
    command = re.match(r'board (ask \S+ lead "[^"]+" --cause e-\d+), then ', duty["clear"])
    assert command is not None, duty["clear"]
    return shlex.split(command[1])


def test_the_printed_ask_gives_the_lead_a_pickup_duty_whose_command_restarts_the_chat(board, cli_runner):
    task, duty = _woken_stale_chat(board, cli_runner)
    handle = _session(board.http).handle
    ask = _printed_ask(duty)
    asked = cli_runner.data(REVIEWER, *ask)
    assert cli_runner.data(REVIEWER, *ask)["id"] == asked["id"], "a second wake must not ask twice"

    duties = [entry for entry in cli_runner.data(COORDINATOR, "pending")["entries"] if entry["type"] == "question.ask"]
    assert [entry["id"] for entry in duties] == [asked["id"]] and duties[0]["delivery"] == "action"
    assert cli_runner.call(COORDINATOR, "pickup", asked["id"]).returncode == 0
    command = duties[0]["data"]["question"].removeprefix("Please run board ")
    cli_runner.ok(COORDINATOR, *shlex.split(command))

    page = cli_runner.data(REVIEWER, "pending")
    assert not [entry for entry in page["entries"] if entry["type"] in ("state.stale", "claim.stale")]
    moved = next(entry for entry in page["entries"] if entry["type"] == "task.move")
    claim = re.match(r"board (task claim \S+ --new-worktree --cause e-\d+)", moved["clear"])
    assert claim is not None, moved["clear"]
    claimed = cli_runner.data(REVIEWER, *shlex.split(claim[1]), cwd=board.http.repo)
    assert (claimed["agent"], claimed["task_id"]) == (REVIEWER, task)
    assert _session(board.http).handle == handle
    assert board.registry.connected(REVIEWER, handle, _BINDING)


@pytest.mark.parametrize("lead", [None, REVIEWER])
def test_the_printed_ask_answers_no_route_without_another_lead(board, cli_runner, lead):
    _, duty = _woken_stale_chat(board, cli_runner)
    with closing(Store(board.http.database, clock=board.http.clock)) as store, store._write():
        store._db.execute("UPDATE channels SET lead=? WHERE channel=?", (lead, CHANNEL))
    result = cli_runner.call(REVIEWER, *_printed_ask(duty))
    assert result.returncode != 0 and result.stderr.startswith("no_route")
    assert "if refused with no_route, no other agent leads this channel, so tell your user" in duty["clear"]


# --- Sentinels ---------------------------------------------------------------------------------------


def test_new_texts_carry_no_secret_binding_or_path():
    from agent_board import cli_claim, cli_pickup

    instructions = wake_claude._initialize({"protocolVersion": "2025-11-25"}, SELECTOR)["instructions"]
    texts = (instructions, LEAD_ROUTE_LINE, cli_claim.wake_ended_warning(f"board --as {SELECTOR}"),
             cli_pickup.CHANNEL_NOT_CONNECTED)
    for value in texts:
        assert FAKE_SESSION.secret not in value and BINDING not in value
        assert "/" not in value.replace("e-N", ""), "no path of any user may appear"
