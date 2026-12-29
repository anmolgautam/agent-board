"""CLI boundary checks for the MCP stdio command."""

from contextlib import suppress
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
from io import BytesIO
from types import SimpleNamespace
from time import monotonic

import pytest

from agent_board import cli, mcp_context, mcp_stdio
from agent_board.client import Unreachable
from agent_board.errors import InvalidInput
from agent_board.mcp_tools import call_tool
from agent_board.paths import Paths
from agent_board.store_identity import Session
from waits import MUST_HAPPEN


def test_mcp_ignores_ambient_selector_and_bypasses_cli_dispatch(monkeypatch):
    received = []
    monkeypatch.setenv("BOARD_AS", "invalid-selector")
    monkeypatch.setattr(sys, "argv", ["board", "mcp"])
    monkeypatch.setattr(cli, "_serve_mcp", lambda paths: received.append(paths) or 0, raising=False)
    assert cli.main() == 0
    assert len(received) == 1 and isinstance(received[0], Paths)


def test_mcp_adapter_uses_bound_session_and_deadline_only_for_join(monkeypatch, tmp_path):
    calls = []

    class FakeClient:
        def __init__(self, path, session=None, *, connection=None, **_options):
            calls.append((path, session, connection))

        def open_connection(self):
            return proof

        def request(self, method, path, **fields):
            calls.append((method, path, fields))
            return {}

    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(mcp_context, "Client", FakeClient)
    paths = Paths()
    session = Session("builder", "a" * 12, "b" * 64)
    proof = "c-" + "1" * 12 + "." + "2" * 64
    adapter = mcp_context.StdioClient(paths)
    assert adapter.connection_id() == proof.partition(".")[0]
    calls.clear()
    before = monotonic()
    key = adapter.connection_id() + ":attempt-key"
    adapter.request(None, "POST", "/join", {"kind": "codex"}, op_key=key)
    deadline = calls[1][2]["deadline"]
    assert before + 30 <= deadline <= monotonic() + 30
    assert calls[1][2]["op_key"] == key
    adapter.request(session, "GET", "/whoami", {})
    assert calls[0] == (paths.socket, None, proof)
    assert calls[2] == (paths.socket, session, proof)
    assert calls[3][2].get("deadline") is None
    assert "op_key" not in calls[3][2]
    adapter.save(session)
    assert adapter.load(session.name, session.handle) == session


@pytest.mark.parametrize("is_repo", [True, False])
def test_unbound_stdio_tools_work_offline_and_join_reports_cause(monkeypatch, tmp_path, is_repo):
    cwd = tmp_path / str(is_repo)
    cwd.mkdir()
    if is_repo:
        subprocess.run(["git", "init", "-q", str(cwd)], check=True)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "board"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_THREAD_ID", "test-window")
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CURSOR_AGENT", raising=False)

    def exercise(stdin, stdout, *, open_connection, close_connection):
        ctx = open_connection()
        def data(name, args):
            return json.loads(call_tool(ctx, name, args)["content"][0]["text"])
        assert data("board_status", {})["data"] == {"bound": []}
        assert data("board_status", {"as": "stranger"})["reason"] == "not_bound_here"
        result = data("board_join", {"mode": "new", "kind": "codex", "role": "builder", "channel": "demo"})
        assert result["error"] == ("unreachable" if is_repo else "not_git_root")
        assert data("board_status", {})["data"] == {"bound": []}
        close_connection(ctx)

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO()))
        patch.setattr(sys, "stdout", SimpleNamespace(buffer=BytesIO()))
        patch.setattr(mcp_stdio, "serve_stdio", exercise)
        assert cli._serve_mcp(Paths()) == 0


def test_mcp_adapter_shutdown_never_reopens_or_repeats_a_failed_close(monkeypatch, tmp_path):
    opened, closed = [], []
    proof = "c-" + "1" * 12 + "." + "2" * 64

    class FakeClient:
        def __init__(self, path, *, connection=None, **_options):
            self.connection = connection

        def open_connection(self):
            opened.append(proof)
            return proof

        def request(self, method, path, *, deadline):
            assert (method, path) == ("POST", "/connections/close")
            self.close_connection()

        def close_connection(self):
            closed.append(self.connection)
            raise Unreachable()

    monkeypatch.setenv("BOARD_HOME", str(tmp_path))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(mcp_context, "Client", FakeClient)
    adapter = mcp_context.StdioClient(Paths())
    adapter.connection_id()
    with pytest.raises(Unreachable):
        adapter.close()
    adapter.close()
    with pytest.raises(InvalidInput) as error:
        adapter.connection_id()
    assert error.value.details["reason"] == "connection_unknown"
    assert opened == closed == [proof]


_SIGNAL_CLIENT = """
import os
from pathlib import Path
import signal
import sys
import threading
from threading import Event
from time import monotonic

from agent_board import cli, mcp_context

trace = Path(sys.argv[1])
mode = sys.argv[2]
proof = "c-" + "1" * 12 + "." + "2" * 64
pending = False

class FakeClient:
    def __init__(self, path, session=None, *, connection=None, **_options):
        self.connection = connection

    def open_connection(self):
        return proof

    def request(self, method, path, *, deadline=None, **fields):
        global pending
        if path == "/join":
            return {"name": "builder", "handle": "a" * 12, "secret": "b" * 64}
        if path == "/whoami":
            return {"name": "builder", "channels": ["demo"]}
        if path == "/who":
            return {"agents": []}
        if path == "/pending":
            if pending and mode == "blocked_worker":
                os.write(sys.stderr.fileno(), b"worker waiting\\n")
                Event().wait(15)
            pending = True
            return {"entries": []}
        if (method, path) == ("POST", "/connections/close"):
            self.close_connection(deadline=deadline)
            return {}
        raise AssertionError(path)

    def close_connection(self, *, deadline=None):
        assert self.connection == proof
        with trace.open("a") as log:
            log.write(f"{None if deadline is None else deadline - monotonic()}\\n")
        if mode == "blocked_close":
            os.write(sys.stderr.fileno(), b"close waiting\\n")
            Event().wait(15)

mcp_context.Client = FakeClient
if mode == "worker_signal":
    def signal_a_worker():
        # A signal taken off the main thread leaves its handler pending while main waits for input.
        os.read(int(sys.argv[3]), 1)
        while not (workers := [thread for thread in threading.enumerate() if thread.name == "board-mcp-0"]):
            Event().wait(0.01)
        signal.pthread_kill(workers[0].ident, signal.SIGTERM)
    threading.Thread(target=signal_a_worker, daemon=True).start()
if mode == "start_signal":
    signal_at = sys.argv[3]
    start_thread = threading.Thread.start
    def start_and_record(thread):
        if thread.name == signal_at:
            signal.raise_signal(signal.SIGTERM)
        start_thread(thread)
        if thread.name.startswith("board-mcp-") and thread.name != "board-mcp-close":
            with trace.open("a") as log:
                log.write(thread.name + "\\n")
    threading.Thread.start = start_and_record
sys.argv = ["board", "mcp"]
raise SystemExit(cli.main())
"""


def _ready_line(stream):
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        assert selector.select(timeout=MUST_HAPPEN), "timed out waiting for test process"
    return stream.readline()


@pytest.mark.parametrize(("sig", "mode"), [
    (signal.SIGTERM, "blocked_worker"),
    (signal.SIGINT, "used"),
    (signal.SIGHUP, "used"),
    (signal.SIGTERM, "blocked_close"),
    (signal.SIGTERM, "unused"),
])
def test_mcp_signal_closes_only_its_used_connection_within_a_short_deadline(tmp_path, sig, mode):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    trace = tmp_path / "close-attempts"
    source = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(source), "BOARD_HOME": str(tmp_path), "BOARD_STATE": str(tmp_path / "state"),
           "CLAUDECODE": "", "CURSOR_AGENT": "", "CODEX_THREAD_ID": "test-window"}
    with subprocess.Popen(
        [sys.executable, "-c", _SIGNAL_CLIENT, str(trace), mode], cwd=tmp_path, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    ) as process:
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None

        def send(method, request_id, params):
            request = {"jsonrpc": "2.0", "method": method, "id": request_id, "params": params}
            process.stdin.write(json.dumps(request).encode() + b"\n")

        try:
            send("initialize", 1, {"protocolVersion": "2025-11-25"})
            assert json.loads(_ready_line(process.stdout))["id"] == 1
            if mode != "unused":
                send("tools/call", 2, {"name": "board_join", "arguments": {
                    "mode": "new", "kind": "codex", "role": "builder", "channel": "demo",
                }})
                assert json.loads(_ready_line(process.stdout))["result"]["isError"] is False
            if mode == "blocked_worker":
                send("tools/call", 3, {"name": "board_status", "arguments": {"as": "builder"}})
                assert _ready_line(process.stderr) == b"worker waiting\n"

            process.send_signal(sig)
            if mode == "blocked_close":
                assert _ready_line(process.stderr) == b"close waiting\n"
                process.send_signal(signal.SIGINT)
                process.stdin.close()
            assert process.wait(timeout=4) == 128 + sig
            assert not process.stdout.read() and not process.stderr.read()
        finally:
            if process.poll() is None:
                process.kill()

    if mode == "unused":
        assert not trace.exists()
    else:
        budget, = trace.read_text().splitlines()
        assert 0 < float(budget) <= 1


def test_mcp_signal_left_pending_while_waiting_for_input_still_ends_the_server(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(source), "BOARD_HOME": str(tmp_path), "BOARD_STATE": str(tmp_path / "state"),
           "CLAUDECODE": "", "CURSOR_AGENT": "", "CODEX_THREAD_ID": "test-window"}
    trigger_read, trigger_write = os.pipe()
    try:
        with subprocess.Popen(
            [sys.executable, "-c", _SIGNAL_CLIENT, str(tmp_path / "close-attempts"), "worker_signal", str(trigger_read)],
            cwd=tmp_path, env=env, pass_fds=(trigger_read,),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
        ) as process:
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None
            try:
                request = {"jsonrpc": "2.0", "method": "initialize", "id": 1, "params": {"protocolVersion": "2025-11-25"}}
                process.stdin.write(json.dumps(request).encode() + b"\n")
                assert json.loads(_ready_line(process.stdout))["id"] == 1
                # Let the main thread settle in its wait for input; a worker then takes the signal.
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=0.5)
                os.write(trigger_write, b"x")
                assert process.wait(timeout=4) == 128 + signal.SIGTERM
                assert not process.stdout.read() and not process.stderr.read()
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        os.close(trigger_read)
        os.close(trigger_write)


@pytest.mark.parametrize("signal_at", ["board-mcp-1", "board-mcp-join-0"])
def test_mcp_signal_while_workers_start_ends_the_server_after_they_start(tmp_path, signal_at):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    started = tmp_path / "started"
    source = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(source), "BOARD_HOME": str(tmp_path), "BOARD_STATE": str(tmp_path / "state"),
           "CLAUDECODE": "", "CURSOR_AGENT": "", "CODEX_THREAD_ID": "test-window"}
    with subprocess.Popen(
        [sys.executable, "-c", _SIGNAL_CLIENT, str(started), "start_signal", signal_at], cwd=tmp_path, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    ) as process:
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None
        try:
            request = {"jsonrpc": "2.0", "method": "initialize", "id": 1, "params": {"protocolVersion": "2025-11-25"}}
            process.stdin.write(json.dumps(request).encode() + b"\n")
            assert json.loads(_ready_line(process.stdout))["id"] == 1
            assert process.wait(timeout=4) == 128 + signal.SIGTERM
            assert not process.stdout.read() and not process.stderr.read()
        finally:
            if process.poll() is None:
                process.kill()
    # The signal waits until no worker start is in flight, so it never lands inside threading internals.
    assert started.read_text().splitlines() == [*(f"board-mcp-{index}" for index in range(4)), "board-mcp-join-0"]
