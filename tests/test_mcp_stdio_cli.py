"""CLI boundary checks for the MCP stdio command."""

import json
import subprocess
import sys
from io import BytesIO
from types import SimpleNamespace
from time import monotonic

import pytest

from agent_board import cli, mcp_context, mcp_stdio
from agent_board.mcp_tools import call_tool
from agent_board.paths import Paths
from agent_board.store_identity import Session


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
        def __init__(self, path, session=None, *, connection=None):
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
