"""Wake texts a woken Claude chat reads, and the connector on a replaced session."""

import json
from threading import Event, Thread

import pytest

from agent_board import wake_claude
from agent_board.client import Client
from agent_board.errors import Busy, SessionReplaced
from agent_board.paths import Paths
from conftest import REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import cli as cli_runner  # noqa: F401
from test_wake_claude import BINDING, FAKE_SESSION, SELECTOR
from agent_board.wake_channel_registry import LEASE_SECONDS, ChannelNotice
from test_wake_join_claude import _BINDING, _INSTANCE, _reviewer_task, _seed, _session, board  # noqa: F401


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
