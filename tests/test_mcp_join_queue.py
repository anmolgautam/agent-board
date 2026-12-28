"""Join enrollment has independent worker capacity and shares the EOF drain bound."""

from collections import Counter
from collections.abc import Callable
import json
from time import monotonic, sleep

from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import McpBoard, McpProcess, UnixProxy, mcp_board, proxy  # noqa: F401 -- fixtures

JOIN = {"mode": "new", "kind": "codex", "role": "reviewer", "channel": "#ctx-fix"}
QUEUE = 32
MARGIN = 4.0


def _read(child: McpProcess, name: str, task: str) -> int:
    return child.start_call("board_read", {"as": name, "target": task})


def _join(child: McpProcess) -> int:
    return child.start_call("board_join", {**JOIN, "op_key": "queued-join-1"})


def _deadline(child: McpProcess, call: int, end: float) -> None:
    reply = child.finish_call(call, timeout=max(0.1, end + MARGIN - monotonic()))
    assert (reply.error, reply.reason) == ("busy", "deadline_exceeded"), reply.payload
    assert monotonic() <= end + MARGIN


def _one_reply_each(child: McpProcess, calls: list[int]) -> None:
    messages = (json.loads(frame) for frame in child.frames)
    counts = Counter(message["id"] for message in messages if "id" in message)
    assert all(counts[call] == 1 for call in calls)


def test_read_finishes_while_four_joins_are_still_blocked(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={"BOARD_MCP_TOOL_SECONDS": "1"})
    name = str(child.join()["as"])
    gate = wire.hold("POST", "/join")
    joins = [_join(child) for _ in range(4)]
    try:
        wire.wait_held(1, timeout=10)
        started = monotonic()
        read = _read(child, name, task)
        child.request("ping", timeout=5)  # All the input frames were accepted.
        reply = child.finish_call(read, timeout=2.5)
        assert reply.ok, reply.payload
        assert monotonic() - started < 2.5
        assert not any(child.has_reply(call) for call in joins)
        assert wire.held == 1, "only one join may be sent while the first is blocked"
    finally:
        gate.set()
    for call in joins:
        child.finish_call(call, timeout=10)
    _one_reply_each(child, [*joins, read])


def test_reads_saturating_their_own_queue_still_use_one_budget(mcp_board: McpBoard, proxy) -> None:
    seconds = 2.0
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={"BOARD_MCP_TOOL_SECONDS": str(seconds)})
    name = str(child.join()["as"])
    gate = wire.hold("GET", f"/tasks/{task}/thread")
    first = monotonic()
    active = [_read(child, name, task) for _ in range(4)]
    try:
        wire.wait_held(4, timeout=10)
        queued = monotonic()
        pending = [_read(child, name, task) for _ in range(5)]
        for call in active:
            _deadline(child, call, first + seconds)
        for call in pending:
            _deadline(child, call, queued + seconds)
        print(f"read saturation: 9 replies within {monotonic() - first:.3f}s (2s budget)")
    finally:
        gate.set()
    _one_reply_each(child, [*active, *pending])


def test_joins_saturating_their_own_queue_still_use_one_budget(mcp_board: McpBoard, proxy) -> None:
    seconds = 30.0
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    gate = wire.hold("POST", "/join")
    first = monotonic()
    active = _join(child)
    try:
        wire.wait_held(1, timeout=10)
        sleep(1.0)  # Give the next calls a later deadline while the join worker is still occupied.
        queued = monotonic()
        pending = [_join(child) for _ in range(3)]
        child.request("ping", timeout=5)
        _deadline(child, active, first + seconds)
        for call in pending:
            _deadline(child, call, queued + seconds)
        print(f"join saturation: 4 replies within {monotonic() - first:.3f}s (30s budget)")
    finally:
        gate.set()
    _one_reply_each(child, [active, *pending])


def test_eof_drains_joins_in_flight_with_one_reply_each(mcp_board: McpBoard, proxy: Callable[[], UnixProxy]) -> None:
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    gate = wire.hold("POST", "/join")
    try:
        joins = [child.start_call("board_join", {**JOIN}) for _ in range(3)]
        wire.wait_held(1, timeout=10)
        child.request("ping", timeout=5)  # All three joins were accepted; one is running.
        assert child.proc.stdin is not None
        child.proc.stdin.close()
        sleep(1.0)  # Release inside the 5 s drain, after the server has read end of input.
        assert not any(child.has_reply(call) for call in joins)
    finally:
        gate.set()
    assert child.close(timeout=15) == 0
    names = {child.finish_call(call, timeout=1).data["as"] for call in joins}
    assert len(names) == 3
    _one_reply_each(child, joins)


def _fill_both_queues(child: McpProcess, wire: UnixProxy, name: str, task: str) -> tuple[list[int], list[int]]:
    join = _join(child)
    wire.wait_held(1, timeout=10)
    reads = [_read(child, name, task) for _ in range(4)]
    wire.wait_held(5, timeout=10)
    joins = [join, *(_join(child) for _ in range(QUEUE))]
    reads.extend(_read(child, name, task) for _ in range(QUEUE))
    child.request("ping", timeout=5)
    return joins, reads


def test_both_full_queues_each_refuse_overflow_with_one_reply_per_id(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = str(child.join()["as"])
    wire.hold("POST", "/join")
    wire.hold("GET", f"/tasks/{task}/thread")
    try:
        joins, reads = _fill_both_queues(child, wire, name, task)
        overflow = [_join(child), _read(child, name, task), _join(child), _read(child, name, task)]
        for call in overflow:
            refused = child.reply(call, timeout=5)
            assert refused["error"] == {"code": -32000, "message": "busy"}
        assert not any(child.has_reply(call) for call in (*joins, *reads))
    finally:
        wire.release_all()
    end = monotonic() + 15
    for call in (*joins, *reads):
        reply = child.reply(call, timeout=max(0.1, end - monotonic()))
        assert "result" in reply, reply
    assert child.close(timeout=10) == 0
    _one_reply_each(child, [*joins, *reads, *overflow])


def test_eof_drains_both_full_queues_under_one_bound(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = str(child.join()["as"])
    wire.hold("POST", "/join")
    wire.hold("GET", f"/tasks/{task}/thread")
    try:
        joins, reads = _fill_both_queues(child, wire, name, task)
        started = monotonic()
        assert child.close(timeout=10) == 0
        elapsed = monotonic() - started
        assert 4.5 <= elapsed < 5 + 2 + MARGIN
        assert not any(child.has_reply(call) for call in (*joins, *reads))
        print(f"both full queues: EOF exit in {elapsed:.3f}s")
    finally:
        wire.release_all()
