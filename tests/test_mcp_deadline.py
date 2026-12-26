"""One deadline for every ``board mcp`` tool call.

The deadline starts when the request frame is accepted, so queue time counts. It bounds the
connection lock, the first connection open and every board request the tool makes. When it
fires the tool answers ``busy`` with reason ``deadline_exceeded`` and the worker is free again.

The override ``BOARD_MCP_TOOL_SECONDS`` keeps this file fast. Time limits assert an upper
bound with a margin for slow runners; nothing here measures speed.
"""

from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
import json
import os
from pathlib import Path
from threading import Condition, Event, Thread
from time import monotonic, sleep
from typing import BinaryIO

import pytest

from agent_board import mcp_context, mcp_stdio, mcp_tools
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.paths import Paths
from agent_board.store_identity import Session
from conftest import BUILDER
from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import TRICKLE_SECONDS, McpBoard, ToolReply, UnixProxy, mcp_board, proxy  # noqa: F401 -- fixtures


ENV = "BOARD_MCP_TOOL_SECONDS"
DEFAULT_SECONDS = 20.0
JOIN_SECONDS = 30.0
SHORT = 2.0
# Slack for slow CI runners on top of a deadline; still far below the 10 s per-read timeout.
MARGIN = 3.0
PROOF = "c-" + "1" * 12 + "." + "2" * 64
AGENT = "builder-a"
SESSION = Session(AGENT, "a" * 12, "b" * 64)


def _within(started: float, seconds: float) -> float:
    """Time left to wait for a reply that must arrive by ``started + seconds + MARGIN``."""
    return max(0.1, started + seconds + MARGIN - monotonic())


def _is_deadline(reply: ToolReply) -> bool:
    return (reply.error, reply.reason) == ("busy", "deadline_exceeded")


# In-process service with a fake board ---------------------------------------------------------


class _Replies:
    """Collect reply frames from ``serve_stdio`` by request id."""

    def __init__(self) -> None:
        self._changed = Condition()
        self.messages: dict[object, dict[str, object]] = {}
        self.arrived: dict[object, float] = {}

    def fileno(self) -> int:
        raise OSError("no descriptor")

    def write(self, data: bytes) -> int:
        message = json.loads(bytes(data))
        with self._changed:
            self.messages[message.get("id")] = message
            self.arrived[message.get("id")] = monotonic()
            self._changed.notify_all()
        return len(data)

    def flush(self) -> None:
        return None

    def wait(self, request_id: object, timeout: float) -> dict[str, object]:
        end = monotonic() + timeout
        with self._changed:
            while request_id not in self.messages:
                left = end - monotonic()
                if left <= 0:
                    raise AssertionError(f"no reply to {request_id!r} within {timeout:g}s")
                self._changed.wait(left)
            return self.messages[request_id]


def _tool_payload(message: dict[str, object]) -> dict[str, object]:
    result = message["result"]
    assert isinstance(result, dict), message
    payload = json.loads(result["content"][0]["text"])
    assert isinstance(payload, dict)
    return payload


class _FakeBoard:
    """Stands in for the board behind ``StdioClient``. Blocked calls ignore any deadline, like a stuck socket."""

    def __init__(self) -> None:
        self.gate = Event()
        self.block_open = False
        self.block_paths: set[str] = set()
        self.reply: dict[str, object] = {"events": []}
        self.calls: list[tuple[str, str, object]] = []
        self.blocked = 0
        self._lock = Condition()

    def _hold(self) -> None:
        with self._lock:
            self.blocked += 1
            self._lock.notify_all()
        self.gate.wait(30)

    def wait_blocked(self, count: int, timeout: float = 10) -> None:
        end = monotonic() + timeout
        with self._lock:
            while self.blocked < count:
                left = end - monotonic()
                if left <= 0:
                    raise AssertionError(f"{self.blocked} calls blocked, expected {count}")
                self._lock.wait(left)

    def client_type(self) -> type:
        board = self

        class FakeClient:
            def __init__(self, _path: Path, session: Session | None = None, *, connection: str | None = None,
                         **_options: object) -> None:
                self.session = session

            def open_connection(self, **options: object) -> str:
                with board._lock:
                    board.calls.append(("POST", "/connections", options.get("deadline")))
                if board.block_open:
                    board._hold()
                return PROOF

            def request(self, method: str, path: str, **fields: object) -> dict[str, object]:
                with board._lock:
                    board.calls.append((method, path, fields.get("deadline")))
                if path in board.block_paths:
                    board._hold()
                return dict(board.reply)

        return FakeClient

    def paths(self, path: str) -> list[tuple[str, str, object]]:
        with self._lock:
            return [call for call in self.calls if call[1] == path]


@pytest.fixture
def fake_board(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _FakeBoard:
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    board = _FakeBoard()
    monkeypatch.setattr(mcp_context, "Client", board.client_type())
    return board


def _context(tmp_path: Path) -> ToolContext:
    ctx = ToolContext(StdioClient(Paths()), str(tmp_path), str(tmp_path), str(tmp_path / ".git"), "codex")
    ctx.bindings[AGENT] = Binding(SESSION, "codex", "builder", ("#ctx-fix",), None)
    return ctx


def _frame(request_id: object, method: str, params: dict[str, object]) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}).encode() + b"\n"


def _call(request_id: object, tool: str, arguments: dict[str, object]) -> bytes:
    return _frame(request_id, "tools/call", {"name": tool, "arguments": arguments})


def _read(request_id: object) -> bytes:
    return _call(request_id, "board_read", {"as": AGENT, "target": "T1"})


@contextmanager
def _service(ctx: ToolContext) -> Iterator[tuple[BinaryIO, _Replies]]:
    """Run ``serve_stdio`` on a pipe in a thread; yield its input and the collected replies."""
    read_fd, write_fd = os.pipe()
    stdin, stdout = os.fdopen(read_fd, "rb"), _Replies()
    feed = os.fdopen(write_fd, "wb", buffering=0)
    service = Thread(target=mcp_stdio.serve_stdio, args=(stdin, stdout), daemon=True,
                     kwargs={"open_connection": lambda: ctx, "close_connection": lambda _: None})
    service.start()
    feed.write(_frame("init", "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))
    stdout.wait("init", 10)
    try:
        yield feed, stdout
    finally:
        with suppress(OSError):
            feed.close()
        service.join(10)
        stdin.close()


# Hostile: a board that never answers (real child, real board, proxy on the wire) -------------


def test_h1_hung_board_frees_all_four_workers_at_the_deadline(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(SHORT)})
    name = child.join()["as"]
    gate = wire.hold("GET", f"/tasks/{task}/thread")

    started = monotonic()
    calls = [child.start_call("board_read", {"as": name, "target": task}) for _ in range(4)]
    replies = [child.finish_call(request_id, timeout=_within(started, SHORT)) for request_id in calls]
    assert all(_is_deadline(reply) for reply in replies), [reply.payload for reply in replies]
    assert all(reply.is_error for reply in replies)

    gate.set()  # The board recovers: a fifth call must find a free worker.
    after = monotonic()
    fifth = child.call("board_read", {"as": name, "target": task}, timeout=_within(after, SHORT))
    assert fifth.ok, fifth.payload


def test_h4_slow_drip_reply_is_cut_off_at_the_deadline(mcp_board: McpBoard, proxy) -> None:
    """The held reply drips a byte every TRICKLE_SECONDS, inside each read's own timeout; only a total bound ends it."""
    seconds = TRICKLE_SECONDS * 2.5
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(seconds)})
    name = child.join()["as"]
    wire.hold("GET", f"/tasks/{task}/thread", times=1)

    started = monotonic()
    reply = child.call("board_read", {"as": name, "target": task}, timeout=_within(started, seconds))
    assert _is_deadline(reply), reply.payload


def test_h2_hung_first_open_bounds_every_caller_and_the_next_open_is_fresh(mcp_board: McpBoard, proxy) -> None:
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(SHORT)})
    name = child.join()["as"]
    # The board forgets this process's connection: the next call is refused and the one after reopens.
    with closing(mcp_board.db()) as db, db:
        db.execute("DELETE FROM connections")
    refused = child.call("board_read", {"as": name, "target": task})
    assert (refused.error, refused.reason) == ("invalid_input", "connection_unknown"), refused.payload

    gate = wire.hold("POST", "/connections")
    first_started = monotonic()
    first = child.start_call("board_read", {"as": name, "target": task})
    wire.wait_held(1)
    second_started = monotonic()
    second = child.start_call("board_read", {"as": name, "target": task})
    assert _is_deadline(child.finish_call(first, timeout=_within(first_started, SHORT)))
    assert _is_deadline(child.finish_call(second, timeout=_within(second_started, SHORT)))

    gate.set()
    again = child.call("board_read", {"as": name, "target": task}, timeout=_within(monotonic(), SHORT))
    assert again.ok, again.payload


def test_h2_lock_wait_is_bounded_even_if_the_open_never_returns(fake_board: _FakeBoard, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The opener ignores its deadline; a second caller still stops at its own deadline, not the lock holder's."""
    monkeypatch.setenv(ENV, "1")
    fake_board.block_open = True
    with _service(_context(tmp_path)) as (feed, replies):
        feed.write(_read("opener"))
        fake_board.wait_blocked(1)
        started = monotonic()
        feed.write(_read("waiter"))
        try:
            waiter = _tool_payload(replies.wait("waiter", 1 + MARGIN))
        finally:
            fake_board.gate.set()
        assert replies.arrived["waiter"] - started < 1 + MARGIN
        assert (waiter.get("error"), waiter.get("reason")) == ("busy", "deadline_exceeded"), waiter
        replies.wait("opener", 10)
    assert len(fake_board.paths("/connections")) == 1, "the waiter opened a second connection"


def test_queued_request_past_its_deadline_answers_without_contacting_the_board(
    fake_board: _FakeBoard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "1")
    fake_board.block_paths.add("/tasks/T1/thread")
    with _service(_context(tmp_path)) as (feed, replies):
        feed.write(b"".join(_read(number) for number in range(4)))
        fake_board.wait_blocked(4)
        queued_at = monotonic()
        feed.write(_read("queued"))
        sleep(max(0.0, queued_at + 1.3 - monotonic()))  # Past the queued call's 1 s deadline.
        fake_board.gate.set()
        queued = _tool_payload(replies.wait("queued", 10))
        for number in range(4):
            replies.wait(number, 10)
    assert (queued.get("error"), queued.get("reason")) == ("busy", "deadline_exceeded"), queued
    assert len(fake_board.paths("/tasks/T1/thread")) == 4, "the queued call reached the board"


# One budget per call: join, other tools, and the override --------------------------------------


def _deadlines_of(tool: str, fake_board: _FakeBoard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                  ) -> tuple[float, float, list[object]]:
    """Run one call of ``tool`` that makes three board requests; return (sent, replied, deadlines)."""
    def several_requests(ctx: ToolContext, name: str, _args: dict[str, object], **_limits: object) -> dict[str, object]:
        for path in ("/join", "/whoami", "/who"):
            ctx.client.request(SESSION, "GET", path, {})
        return {"content": [{"type": "text", "text": json.dumps({"ok": True, "data": name})}]}

    monkeypatch.setattr(mcp_tools, "call_tool", several_requests)
    with _service(_context(tmp_path)) as (feed, replies):
        sent = monotonic()
        feed.write(_call("one", tool, {}))
        replies.wait("one", 10)
        replied = monotonic()
    deadlines = [deadline for _method, path, deadline in fake_board.calls if path in {"/join", "/whoami", "/who"}]
    assert len(deadlines) == 3, fake_board.calls
    return sent, replied, deadlines


def _one_budget(sent: float, replied: float, deadlines: list[object], seconds: float) -> None:
    assert all(isinstance(deadline, float) for deadline in deadlines), deadlines
    assert len(set(deadlines)) == 1, f"each request got its own budget: {deadlines}"
    assert sent + seconds - 0.05 <= deadlines[0] <= replied + seconds, (deadlines[0] - sent, seconds)


def test_join_has_thirty_seconds_for_the_whole_call(fake_board: _FakeBoard, tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "5")  # The override never shortens or stretches join.
    _one_budget(*_deadlines_of("board_join", fake_board, tmp_path, monkeypatch), JOIN_SECONDS)


def test_other_tools_share_the_default_budget_across_requests(fake_board: _FakeBoard, tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)
    _one_budget(*_deadlines_of("board_read", fake_board, tmp_path, monkeypatch), DEFAULT_SECONDS)


@pytest.mark.parametrize(("value", "seconds"), [
    ("1", 1.0), ("2.5", 2.5), ("120", 120.0), ("45", 45.0),
    ("0.5", DEFAULT_SECONDS), ("0", DEFAULT_SECONDS), ("121", DEFAULT_SECONDS), ("120.5", DEFAULT_SECONDS),
    ("-5", DEFAULT_SECONDS), ("abc", DEFAULT_SECONDS), ("nan", DEFAULT_SECONDS), ("inf", DEFAULT_SECONDS),
    ("1e1", DEFAULT_SECONDS), ("", DEFAULT_SECONDS), (" 5", DEFAULT_SECONDS), ("5s", DEFAULT_SECONDS),
])
def test_override_is_honoured_inside_one_to_one_twenty_only(fake_board: _FakeBoard, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch, value: str,
                                                            seconds: float) -> None:
    monkeypatch.setenv(ENV, value)
    _one_budget(*_deadlines_of("board_read", fake_board, tmp_path, monkeypatch), seconds)


# Leak scan and write ambiguity -----------------------------------------------------------------


def test_timed_out_write_reply_has_fixed_text_only_and_a_keyed_retry_is_safe(mcp_board: McpBoard, proxy,
                                                                            tmp_path: Path) -> None:
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(SHORT)})
    name = child.join()["as"]
    sentinel = "deadline-sentinel-7f3a9c payload text"
    args = {"as": name, "task": task, "text": sentinel, "op_key": "deadline-key-1"}
    gate = wire.hold("POST", f"/tasks/{task}/post", times=1)

    started = monotonic()
    timed_out = child.call("board_post", args, timeout=_within(started, SHORT))
    assert _is_deadline(timed_out), timed_out.payload
    assert set(timed_out.payload) == {"ok", "error", "reason", "fix"}, timed_out.payload
    fix = timed_out.payload["fix"]
    assert isinstance(fix, str) and fix, timed_out.payload
    assert "failed" not in fix.lower(), "a timed-out write may have been applied"
    text = json.dumps(timed_out.payload)
    forbidden = {"payload": sentinel, "task": task, "proxy state": str(wire.state), "repo": str(mcp_board.repo),
                 "home": os.environ.get("BOARD_HOME", ""), "tmp": str(tmp_path), "socket": str(Paths().socket)}
    assert [label for label, value in forbidden.items() if value and value in text] == []
    assert child.stderr_text == ""

    # The board applied the write before the reply was held; the keyed retry returns it once.
    assert len(mcp_board.posts(prefix="deadline-sentinel-7f3a9c")) == 1
    gate.set()
    again = child.call("board_post", args)
    assert again.ok, again.payload
    assert len(mcp_board.posts(prefix="deadline-sentinel-7f3a9c")) == 1


# Realistic: large and slow-but-legitimate replies still pass -----------------------------------


def test_reply_ten_times_a_normal_page_passes(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    builder = mcp_board.client(BUILDER)
    for number in range(20):
        builder.request("POST", f"/tasks/{task}/post", text=f"large-{number:02d} " + "x" * 8_000)
    child = mcp_board.spawn(extra_env={ENV: str(SHORT)})
    name = child.join()["as"]

    reply = child.call("board_read", {"as": name, "target": task, "limit": 20}, timeout=_within(monotonic(), SHORT))
    assert reply.ok, reply.payload
    assert len(json.dumps(reply.payload)) > 100_000


def test_slow_reply_well_inside_the_deadline_passes(mcp_board: McpBoard, proxy) -> None:
    seconds = 3.0
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(seconds)})
    name = child.join()["as"]
    gate = wire.hold("GET", f"/tasks/{task}/thread", times=1)

    started = monotonic()
    pending = child.start_call("board_read", {"as": name, "target": task})
    wire.wait_held(1)
    sleep(max(0.0, started + seconds * 0.4 - monotonic()))
    gate.set()
    reply = child.finish_call(pending, timeout=_within(started, seconds))
    assert reply.ok, reply.payload
