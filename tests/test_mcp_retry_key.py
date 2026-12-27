"""Operation keys survive a proof reconnect within one MCP server process."""

from contextlib import closing

import pytest

from conftest import COORDINATOR
from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import McpBoard, McpProcess, UnixProxy, mcp_board, proxy  # noqa: F401 -- fixtures

EXPIRE = 3720
KEY = "retry-key-1"
JOIN = {"mode": "new", "kind": "codex", "role": "reviewer", "channel": "#ctx-fix"}


def _read(child: McpProcess, name: str | None, mode: str, task: str) -> None:
    if mode == "status":
        args = {"as": name} if name is not None else {}
        assert child.call("board_status", args, timeout=10).ok
    elif mode == "thread":
        assert child.call("board_read", {"as": name, "target": task}, timeout=10).ok


def _lost_write(child: McpProcess, wire: UnixProxy, tool: str, args: dict[str, object], path: str) -> None:
    gate = wire.hold("POST", path, times=1)
    call = child.start_call(tool, args)
    try:
        wire.wait_held(1, timeout=10)
        reply = child.finish_call(call, timeout=10)
        assert (reply.error, reply.reason) == ("busy", "deadline_exceeded")
    finally:
        gate.set()


def _lost_join(child: McpProcess, wire: UnixProxy, args: dict[str, object]) -> None:
    # Exhaust the normal transport attempts without spending 30 s on each join.
    wire.drop("POST", "/join", times=3)
    reply = child.call("board_join", args, timeout=10)
    assert reply.error == "busy", reply.payload
    assert len(wire.dropped) == 3


def _agents(board: McpBoard) -> set[str]:
    with closing(board.db()) as db:
        return {row[0] for row in db.execute("SELECT name FROM agents")}


@pytest.mark.parametrize("tool", ["board_post", "board_ask"])
@pytest.mark.parametrize("read", ["none", "status", "thread"])
def test_lost_keyed_write_after_expiry_replays_one_event(mcp_board: McpBoard, proxy, tool: str, read: str) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={"BOARD_MCP_TOOL_SECONDS": "1"})
    name = str(child.join()["as"])
    args = {"as": name, "task": task, "text": "retry-key: one", "op_key": KEY}
    rows = mcp_board.posts
    if tool == "board_ask":
        args["target"] = COORDINATOR
        rows = mcp_board.questions
    _lost_write(child, wire, tool, args, f"/tasks/{task}/{tool.removeprefix('board_')}")
    original, = rows(prefix="retry-key:")
    mcp_board.http.clock.advance(EXPIRE)
    _read(child, name, read, task)
    for _attempt in range(2):
        reply = child.call(tool, args, timeout=10)
        assert reply.ok, reply.payload
        assert reply.data["id"] == f"e-{original['id']}"
    assert len(rows(prefix="retry-key:")) == 1


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("read", ["none", "status"])
def test_lost_new_join_after_expiry_names_the_first_agent(mcp_board: McpBoard, proxy, bound: bool, read: str) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = str(child.join()["as"]) if bound else None
    before = _agents(mcp_board)
    args = {**JOIN, "op_key": KEY}
    _lost_join(child, wire, args)
    original, = _agents(mcp_board) - before
    mcp_board.http.clock.advance(EXPIRE)
    _read(child, name, read, task)
    for _attempt in range(2):
        reply = child.call("board_join", args, timeout=10)
        assert (reply.error, reply.reason) == ("identity_conflict", "join_reply_lost"), reply.payload
        assert original in str(reply.payload["fix"])
    assert _agents(mcp_board) - before == {original}


@pytest.mark.parametrize("read", ["none", "status"])
def test_lost_helper_join_after_expiry_names_the_first_helper(mcp_board: McpBoard, proxy, read: str) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    parent = str(child.join()["as"])
    before = _agents(mcp_board)
    args = {**JOIN, "mode": "helper", "as": parent, "role": "helper", "op_key": KEY}
    _lost_join(child, wire, args)
    original, = _agents(mcp_board) - before
    mcp_board.http.clock.advance(EXPIRE)
    _read(child, parent, read, task)
    reply = child.call("board_join", args, timeout=10)
    assert (reply.error, reply.reason) == ("identity_conflict", "join_reply_lost"), reply.payload
    assert original in str(reply.payload["fix"])
    assert _agents(mcp_board) - before == {original}


def _sessions(board: McpBoard, name: str) -> list[tuple[str, bool]]:
    with closing(board.db()) as db:
        return [(row[0], row[1] is None) for row in db.execute(
            "SELECT handle, ended_at FROM sessions WHERE name=? ORDER BY ended_at IS NULL, handle", (name,))]


@pytest.mark.parametrize("read", ["none", "status"])
def test_lost_resume_after_expiry_does_not_rotate_twice(mcp_board: McpBoard, proxy, read: str) -> None:
    task = mcp_board.task()
    wire = proxy()
    original = mcp_board.spawn(state=wire.state)
    joined = original.join()
    name = str(joined["as"])
    original.close(timeout=10)
    child = mcp_board.spawn(state=wire.state)
    other = str(child.join()["as"])
    resume = joined["resume"]
    assert isinstance(resume, dict)
    args = {**resume, "mode": "resume", "op_key": KEY}
    _lost_join(child, wire, args)
    sessions = _sessions(mcp_board, name)
    assert len(sessions) == 2 and sessions[0][1] is False and sessions[1][1] is True
    # Credential material from the lost reply was never saved. The original rotation is replayed,
    # but the MCP tool must report the lost local session instead of rotating again.
    mcp_board.http.clock.advance(EXPIRE)
    _read(child, other, read, task)
    reply = child.call("board_join", args, timeout=10)
    assert reply.error == "session_lost", reply.payload
    assert _sessions(mcp_board, name) == sessions


def test_two_server_processes_do_not_share_an_operation_key_namespace(mcp_board: McpBoard) -> None:
    before = _agents(mcp_board)
    first = mcp_board.spawn().join(op_key=KEY)
    second = mcp_board.spawn().join(op_key=KEY)
    assert first["as"] != second["as"]
    assert _agents(mcp_board) - before == {first["as"], second["as"]}


@pytest.mark.parametrize("expiry", ["clock", "delete"])
def test_keyed_changed_payload_refused_and_same_key_other_actor_allowed(mcp_board: McpBoard, expiry: str) -> None:
    task = mcp_board.task()
    child = mcp_board.spawn()
    first = str(child.join()["as"])
    second = str(child.join()["as"])
    args = {"as": first, "task": task, "text": "retry-payload: first", "op_key": KEY}
    initial = child.call("board_post", args, timeout=10)
    assert initial.ok
    if expiry == "clock":
        mcp_board.http.clock.advance(EXPIRE)
    else:
        with closing(mcp_board.db()) as db, db:
            db.execute("DELETE FROM connections")
    assert child.call("board_status", {"as": first}, timeout=10).ok
    changed = child.call("board_post", {**args, "text": "retry-payload: changed"}, timeout=10)
    assert (changed.error, changed.reason) == ("invalid_input", "op_key_reused"), changed.payload
    another = child.call("board_post", {**args, "as": second}, timeout=10)
    assert another.ok, another.payload
    rows = mcp_board.posts(prefix="retry-payload:")
    assert [row["author"] for row in rows] == [first, second]
    assert rows[0]["connection"] != rows[1]["connection"]
    assert all(row["via"] == "mcp" for row in rows)
    asked = child.call("board_ask", {**args, "target": COORDINATOR}, timeout=10)
    assert asked.ok, asked.payload
    assert len(mcp_board.questions(prefix="retry-payload:")) == 1


@pytest.mark.parametrize("tool", ["board_post", "board_ask"])
@pytest.mark.parametrize("read", ["none", "status"])
def test_cause_replay_after_expiry_is_unchanged(mcp_board: McpBoard, proxy, tool: str, read: str) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={"BOARD_MCP_TOOL_SECONDS": "1"})
    name = str(child.join()["as"])
    cause = child.call("board_post", {"as": name, "task": task, "text": "cause for a retry"}).data["id"]
    args = {"as": name, "task": task, "text": "retry-cause: one", "cause": cause}
    rows = mcp_board.posts
    if tool == "board_ask":
        args["target"] = COORDINATOR
        rows = mcp_board.questions
    _lost_write(child, wire, tool, args, f"/tasks/{task}/{tool.removeprefix('board_')}")
    original, = rows(prefix="retry-cause:")
    mcp_board.http.clock.advance(EXPIRE)
    _read(child, name, read, task)
    replay = child.call(tool, args, timeout=10)
    assert replay.ok and replay.data["id"] == f"e-{original['id']}"
    assert len(rows(prefix="retry-cause:")) == 1
