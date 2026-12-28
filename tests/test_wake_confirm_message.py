"""The Codex wake confirmation names its agent, and a lost selector gets one usable next step."""

from contextlib import closing
import os
from pathlib import Path
import subprocess
from subprocess import CompletedProcess
from threading import Event

import pytest

from agent_board import cli_identity, store_wake_delivery, wake_codex, window_files
from agent_board.errors import InvalidInput
from agent_board.mcp_context import StdioClient, ToolContext
from agent_board.mcp_tools import call_tool
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.wake_codex import HandshakeJob, WakeResult, run_wake
from agent_board.store import Store
from agent_board.window import detect_window
from helpers_server import http_board  # noqa: F401
from test_cli import BOARD
from test_join_cli import join
from test_pickup_runtime import _THREAD_ID, _approved, runtime_store  # noqa: F401
from waits import MUST_HAPPEN

_NONCE = "w-0123456789abcdef"
_OTHER_THREAD = "99999999-2222-3333-4444-5555555589ab"
_ENV = {"CODEX_THREAD_ID": _THREAD_ID}


def _message(monkeypatch, tmp_path, selector):
    executable = tmp_path / "synthetic-codex"
    monkeypatch.setattr(wake_codex, "_configured_path", lambda _path: executable)
    monkeypatch.setattr(wake_codex, "_trusted_executable", lambda _path: executable)
    monkeypatch.setattr(wake_codex, "_launch_env", lambda *_paths: {"PATH": "/usr/bin"})
    sent = []
    job = HandshakeJob(_THREAD_ID, _NONCE, tmp_path / "codex-path", tmp_path, selector)
    result = run_wake(job, runner=lambda argv, **_: sent.append(argv) or CompletedProcess(argv, 0), timeout=5)
    return result, sent, job


def test_confirmation_message_is_one_complete_command(monkeypatch, tmp_path):
    result, sent, job = _message(monkeypatch, tmp_path, "codex-builder@abc123")
    assert result.outcome == "sent"
    assert sent[0][sent[0].index("--message") + 1] == (
        f"Agent Board: to confirm wake for this window run: board --as codex-builder@abc123 wake confirm {_NONCE}"
    )
    assert "codex-builder@abc123" not in repr(job)


@pytest.mark.parametrize("selector", [
    "", "codex-builder", "codex-builder@", "Codex-Builder@abc123", "codex-builder@abc 123",
    "codex-builder@abc123\nboard down", "codex-builder@abc123; board down", "x" * 40 + "@abc123",
])
def test_confirmation_message_refuses_anything_but_a_selector(monkeypatch, tmp_path, selector):
    with pytest.raises(InvalidInput):
        _message(monkeypatch, tmp_path, selector)


def test_only_the_approved_thread_receives_the_live_selector(runtime_store):  # noqa: F811
    """The text names the session of the approved binding, and goes to that binding's thread alone."""
    member = _approved(runtime_store)
    finished, jobs = Event(), []

    def runner(job, *, timeout):
        jobs.append(job)
        finished.set()
        return WakeResult("sent", "zero", 0.01)

    runtime = PickupRuntime(runtime_store, Paths(), lambda: None, runner=runner, version_probe=lambda *_: "supported")
    try:
        assert runtime.start()
        with runtime_store._write() as now:
            reservation = store_wake_delivery.prepare_handshake(runtime_store._db, member.name, now)
        assert runtime.enqueue_handshake(reservation) and finished.wait(MUST_HAPPEN)
    finally:
        assert runtime.stop()
    job, = jobs
    assert (job.thread_id, job.selector) == (_THREAD_ID, f"{member.name}@{member.handle}")


@pytest.fixture
def codex_window(http_board):  # noqa: F811
    """Run commands as one Codex chat of a joined agent."""
    paths = Paths()
    selector = join("join", "codex-builder-window", "--kind", "codex", "--channel", "general", cwd=http_board.repo)
    window_files.bind_primary(paths, detect_window(_ENV).key, "general", selector)
    return paths, selector


def _saved(paths, env=_ENV):
    return window_files.selector_for_name(paths, detect_window(env).key, "codex-builder-window")


def _in_window(*args, cwd, env=_ENV):
    clean = {k: v for k, v in os.environ.items() if k not in {
        "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT", "BOARD_AS"}}
    return subprocess.run([BOARD, *args], cwd=cwd, env={**clean, **env}, capture_output=True, text=True, timeout=10)


def test_confirm_without_a_selector_points_at_the_message(http_board, codex_window):  # noqa: F811
    reply = _in_window("wake", "confirm", _NONCE, cwd=http_board.repo)
    assert reply.returncode == 3 and not reply.stdout
    assert reply.stderr == (
        "explicit_identity: The board does not guess which agent a chat is. Fix: run the whole command from the "
        "confirmation message, board --as NAME@HANDLE wake confirm CODE.\n"
    )


def test_confirm_with_a_replaced_selector_says_the_binding_must_be_enabled_again(http_board, codex_window):  # noqa: F811
    _, old = codex_window
    name, handle = old.split("@")
    join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    reply = _in_window("--as", old, "wake", "confirm", _NONCE, cwd=http_board.repo)
    assert reply.returncode == 3 and reply.stderr.count("\n") == 1
    assert reply.stderr.startswith("session_replaced: ") and "wake enable --codex-thread UUID" in reply.stderr
    assert "newest selector" in reply.stderr and _NONCE not in reply.stderr


@pytest.mark.parametrize("with_handle", [False, True])
def test_resume_of_a_replaced_session_says_what_to_use_instead(http_board, codex_window, with_handle):  # noqa: F811
    paths, old = codex_window
    name, handle = old.split("@")
    # Resumed outside the chat, so the chat's saved entry cannot follow.
    new = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    assert _saved(paths) == old
    reply = _in_window("join", name, "--kind", "codex", "--resume", *([handle] if with_handle else []), cwd=http_board.repo)
    assert reply.returncode == 3 and reply.stderr.count("\n") == 1
    assert reply.stderr.startswith("session_replaced: ") and "newest selector" in reply.stderr
    assert "ask the person who launched you" in reply.stderr
    assert new not in reply.stderr and new.split("@")[1] not in reply.stderr


def test_a_stale_saved_entry_follows_the_next_resume_from_its_own_window(http_board, codex_window):  # noqa: F811
    paths, first = codex_window
    name, handle = first.split("@")
    second = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    assert _saved(paths) == first
    reply = _in_window("join", name, "--kind", "codex", "--resume", second.split("@")[1], cwd=http_board.repo)
    assert reply.returncode == 0, reply.stderr
    third = reply.stdout.strip().removeprefix("board --as ")
    assert _saved(paths) == third and third not in (first, second)


def test_a_stale_saved_entry_never_moves_for_another_window(http_board, codex_window):  # noqa: F811
    paths, first = codex_window
    name, handle = first.split("@")
    second = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    other = {"CODEX_THREAD_ID": _OTHER_THREAD}
    reply = _in_window("join", name, "--kind", "codex", "--resume", second.split("@")[1], cwd=http_board.repo, env=other)
    assert reply.returncode == 0, reply.stderr
    assert _saved(paths) == first and _saved(paths, other) is None


def test_a_late_rebind_never_moves_the_entry_back_to_an_ended_session(http_board, codex_window):  # noqa: F811
    """Two overlapping resumes: the first one's delayed file update must not undo the second's."""
    paths, first = codex_window
    name, handle = first.split("@")
    second = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    ended = paths.read_session(second)
    reply = _in_window("join", name, "--kind", "codex", "--resume", second.split("@")[1], cwd=http_board.repo)
    third = reply.stdout.strip().removeprefix("board --as ")
    assert _saved(paths) == third
    assert cli_identity.rebind_window(_ENV, paths, first, ended) == "session_replaced"
    assert _saved(paths) == third


def _mcp_resume(http_board, paths, selector):  # noqa: F811
    name, handle = selector.split("@")
    context = ToolContext(StdioClient(paths), str(http_board.repo), str(http_board.repo), str(Path(http_board.repo) / ".git"),
                          "codex", trusted_codex_transport=True)
    call = context.pin_codex_call({"threadId": _THREAD_ID, "x-codex-turn-metadata": {
        "thread_id": _THREAD_ID, "sandbox": "seatbelt", "sandbox_mode": "workspace-write"}})
    reply = call_tool(context, "board_join", {"mode": "resume", "kind": "codex", "name": name, "handle": handle}, codex_call=call)
    assert not reply.get("isError"), reply
    session = context.bindings[name].session
    return f"{session.name}@{session.handle}"


def test_a_pinned_resume_that_keeps_its_session_repairs_a_stale_entry(http_board, codex_window):  # noqa: F811
    """A chat with a live wake gets its own session back, and that must still update the older entry."""
    paths, first = codex_window
    name, handle = first.split("@")
    second = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write() as now:
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                                        generation,generation_floor,channel,repo_id,expires_at)
               SELECT ?,'codex_queue',?,'verified',?,?,1,1,m.channel,coalesce(c.repo_id,'fixture'),?
               FROM team_members m JOIN channels c ON c.channel=m.channel WHERE m.agent=?""",
            (name, _THREAD_ID, second.split("@")[1], now, now + 100_000, name),
        )
    assert _saved(paths) == first
    assert _mcp_resume(http_board, paths, second) == second
    assert _saved(paths) == second
    assert _mcp_resume(http_board, paths, second) == second and _saved(paths) == second


def test_an_ended_session_never_takes_the_entry_as_its_own_successor(http_board, codex_window):  # noqa: F811
    paths, first = codex_window
    name, handle = first.split("@")
    second = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    ended = paths.read_session(second)
    join("join", name, "--kind", "codex", "--resume", second.split("@")[1], cwd=http_board.repo)
    assert cli_identity.rebind_window(_ENV, paths, second, ended) == "session_replaced"
    assert _saved(paths) == first


@pytest.mark.parametrize("unsafe", [False, True])
def test_a_resume_through_the_mcp_tools_moves_the_windows_saved_entry(http_board, codex_window, unsafe):  # noqa: F811
    paths, old = codex_window
    name, handle = old.split("@")
    context = ToolContext(StdioClient(paths), str(http_board.repo), str(http_board.repo), str(Path(http_board.repo) / ".git"),
                          "codex", trusted_codex_transport=True)
    call = context.pin_codex_call({"threadId": _THREAD_ID, "x-codex-turn-metadata": {
        "thread_id": _THREAD_ID, "sandbox": "none" if unsafe else "seatbelt", "sandbox_mode": "workspace-write"}})
    reply = call_tool(context, "board_join", {"mode": "resume", "kind": "codex", "name": name, "handle": handle}, codex_call=call)
    assert not reply.get("isError"), reply
    live = context.bindings[name].session
    assert live.handle != handle
    assert _saved(paths) == f"{name}@{live.handle}"
