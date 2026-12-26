"""One deadline for every ``board mcp`` tool call.

The deadline starts when the request frame is accepted, so queue time counts. It bounds the
connection lock, the first connection open and every board request the tool makes. When it
fires the tool answers ``busy`` with reason ``deadline_exceeded`` and the worker is free again.

The override ``BOARD_MCP_TOOL_SECONDS`` keeps this file fast. Time limits assert an upper
bound with a margin for slow runners; nothing here measures speed.
"""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from io import BytesIO
import json
import os
from pathlib import Path
import errno
import re
import socket
import tempfile
from threading import Condition, Event, Thread
from time import monotonic, sleep
from typing import BinaryIO
from urllib.request import OpenerDirector

import pytest

from agent_board import client, mcp_context, mcp_stdio, mcp_tools
from agent_board.cli_errors import fix_line
from agent_board.errors import BoardError
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.paths import Paths
from agent_board.store_identity import Session
from conftest import BUILDER
from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import TRICKLE_SECONDS, McpBoard, ToolReply, UnixProxy, mcp_board, proxy  # noqa: F401 -- fixtures


ENV = "BOARD_MCP_TOOL_SECONDS"
DEFAULT_SECONDS = 20.0
JOIN_SECONDS = 30.0
# Hostile calls use a short budget; success paths in the same child still get this much.
SHORT = 3.0
# Slack on top of a deadline for a busy machine; upper bounds only, never a speed claim.
MARGIN = 5.0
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
        sleep(max(0.0, queued_at + 2.5 - monotonic()))  # Well past the queued call's 1 s deadline.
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
    child = mcp_board.spawn()  # The default budget: this proves size alone never trips a deadline.
    name = child.join()["as"]

    reply = child.call("board_read", {"as": name, "target": task, "limit": 20}, timeout=_within(monotonic(), DEFAULT_SECONDS))
    assert reply.ok, reply.payload
    assert len(json.dumps(reply.payload)) > 100_000


def test_slow_reply_well_inside_the_deadline_passes(mcp_board: McpBoard, proxy) -> None:
    seconds = 8.0
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state, extra_env={ENV: str(seconds)})
    name = child.join()["as"]
    gate = wire.hold("GET", f"/tasks/{task}/thread", times=1)

    started = monotonic()
    pending = child.start_call("board_read", {"as": name, "target": task})
    wire.wait_held(1)
    sleep(max(0.0, started + 1.0 - monotonic()))  # Held 1 s of an 8 s budget.
    gate.set()
    reply = child.finish_call(pending, timeout=_within(started, seconds))
    assert reply.ok, reply.payload


# In-process: the socket clock inside and outside a call ---------------------------------------
#
# A raw Unix server stands in for the board. Its socket path is short and private to the test.
# ``_ShortRead`` gives every connection a 0.3 s per-operation timeout: the production regime
# (a call budget longer than the 10 s per-read timeout) scaled down so the file stays fast.

PER_READ = 0.3
OPENED = json.dumps({"id": PROOF.partition(".")[0], "secret": PROOF.partition(".")[2]}).encode()


class _RawBoard:
    """Answer ``POST /connections`` with a proof; treat every other request by ``mode``.

    ``silent`` reads the request and never answers; ``slow`` answers after ``delay``;
    ``deaf`` reads only the request headers, so a large body fills the socket buffers;
    ``drip`` sends one status-line byte every ``delay`` seconds for 8 s, never finishing the reply.
    """

    def __init__(self, path: Path, mode: str, delay: float = 0.0) -> None:
        self.path = path
        self.mode, self.delay = mode, delay
        self.stop = Event()
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(self.path))
        self._server.listen(8)
        self._peers: list[socket.socket] = []
        Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self.stop.is_set():
            try:
                peer, _ = self._server.accept()
            except OSError:
                return
            self._peers.append(peer)
            Thread(target=self._serve, args=(peer,), daemon=True).start()

    def _serve(self, peer: socket.socket) -> None:
        with suppress(OSError):
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = peer.recv(65536)
                if not chunk:
                    return
                head += chunk
            if head.startswith(b"POST /connections "):
                length = int(re.search(rb"(?i)content-length: *([0-9]+)", head)[1])
                body = head.partition(b"\r\n\r\n")[2]
                while len(body) < length:
                    body += peer.recv(65536)
                self._reply(peer, OPENED)
                return
            if self.mode == "slow" and not self.stop.wait(self.delay):
                self._reply(peer, b'{"events": []}')
                return
            # The drip stops after a cap, so a client that never cuts it off fails instead of hanging.
            cap = monotonic() + 8
            while self.mode == "drip" and monotonic() < cap and not self.stop.wait(self.delay):
                peer.sendall(b"H")
            if self.mode == "drip":
                return
            self.stop.wait(30)

    @staticmethod
    def _reply(peer: socket.socket, body: bytes) -> None:
        peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)

    def close(self) -> None:
        self.stop.set()
        for item in (self._server, *self._peers):
            with suppress(OSError):
                item.close()


@pytest.fixture
def short_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A board state folder with a socket path short enough for a Unix socket, removed on every exit.

    ``TemporaryDirectory`` cleans up when the block ends and, after an interrupt, when the
    interpreter exits; the pytest temp folder is too deep for a socket path.
    """
    with tempfile.TemporaryDirectory(prefix="dl-", dir="/tmp") as name:
        directory = Path(name)
        monkeypatch.setenv("BOARD_HOME", str(directory / "home"))
        monkeypatch.setenv("BOARD_STATE", str(directory))
        yield directory


@pytest.fixture
def raw_board(monkeypatch: pytest.MonkeyPatch, short_state: Path) -> Iterator[Callable[..., _RawBoard]]:
    made: list[_RawBoard] = []

    class _ShortRead(client.UnixConnection):
        def __init__(self, path: Path, timeout: float, *, deadline: float | None = None) -> None:
            super().__init__(path, PER_READ, deadline=deadline)

    monkeypatch.setattr(client, "UnixConnection", _ShortRead)

    def make(mode: str, delay: float = 0.0) -> _RawBoard:
        made.append(_RawBoard(Paths().socket, mode, delay))
        return made[-1]

    try:
        yield make
    finally:
        for board in made:
            board.close()


def _timed(seconds: float, action: Callable[[], object]) -> tuple[float, object]:
    started = monotonic()
    with mcp_context.call_deadline(started + seconds):
        try:
            result: object = action()
        except BoardError as error:
            result = error
    return monotonic() - started, result


def _code(result: object) -> tuple[object, object]:
    if isinstance(result, BoardError):
        return result.code, result.details.get("reason")
    return "ok", None


def test_in_a_call_a_reply_after_the_per_read_timeout_but_before_the_deadline_passes(raw_board) -> None:
    raw_board("slow", delay=PER_READ * 3)
    adapter = StdioClient(Paths())
    elapsed, result = _timed(5.0, lambda: adapter.request(SESSION, "GET", "/tasks/T1/thread", {}))
    assert result == {"events": []}, result
    assert elapsed < 5.0 + MARGIN


def test_in_a_call_a_silent_board_ends_at_the_deadline_with_the_deadline_refusal(raw_board) -> None:
    seconds = 1.5
    raw_board("silent")
    adapter = StdioClient(Paths())
    elapsed, result = _timed(seconds, lambda: adapter.request(SESSION, "GET", "/tasks/T1/thread", {}))
    assert _code(result) == ("busy", "deadline_exceeded"), result
    # The lower bound proves the per-read timeout (0.3 s) did not end it.
    assert seconds - 0.1 <= elapsed < seconds + MARGIN


def test_in_a_call_a_write_the_board_never_reads_ends_at_the_deadline(raw_board) -> None:
    seconds = 1.5
    raw_board("deaf")
    adapter = StdioClient(Paths())
    big = "x" * (4 * 1024 * 1024)
    elapsed, result = _timed(seconds, lambda: adapter.request(SESSION, "POST", "/tasks/T1/post", {"text": big}))
    assert _code(result) == ("busy", "deadline_exceeded"), result
    assert seconds - 0.1 <= elapsed < seconds + MARGIN


def test_in_a_call_a_reply_that_drips_inside_each_read_timeout_ends_at_the_deadline(raw_board) -> None:
    seconds = 1.5
    raw_board("drip", delay=PER_READ / 3)
    adapter = StdioClient(Paths())
    elapsed, result = _timed(seconds, lambda: adapter.request(SESSION, "GET", "/tasks/T1/thread", {}))
    assert _code(result) == ("busy", "deadline_exceeded"), result
    assert elapsed < seconds + MARGIN


def test_outside_a_call_the_per_read_timeout_still_applies(raw_board) -> None:
    raw_board("silent")
    board_client = client.Client(Paths().socket)
    started = monotonic()
    with pytest.raises(client.Unreachable):
        board_client.request("GET", "/whoami", deadline=started + 5.0)
    assert monotonic() - started < PER_READ + MARGIN


DOWN_SECONDS = 1.0


class _LateAbsent(client.UnixConnection):
    """The socket file is found missing only after the call deadline has passed."""

    def connect(self) -> None:
        sleep(DOWN_SECONDS + 0.3)
        raise FileNotFoundError(errno.ENOENT, "absent")


@pytest.mark.parametrize("state", ["refused", "absent", "absent_late"])
def test_a_board_that_is_down_stays_unreachable_whatever_time_is_left(
    short_state: Path, monkeypatch: pytest.MonkeyPatch, state: str,
) -> None:
    """A refused connect retries until the time left runs out, so it ends at the deadline; the
    late-absent case does the same for a missing socket. Neither may become a deadline refusal."""
    if state == "refused":
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(Paths().socket))
        stale.close()  # The file stays; connecting is refused.
    if state == "absent_late":
        monkeypatch.setattr(client, "UnixConnection", _LateAbsent)
    adapter = StdioClient(Paths())
    elapsed, result = _timed(DOWN_SECONDS, lambda: adapter.request(SESSION, "GET", "/whoami", {}))
    assert isinstance(result, client.Unreachable), result
    assert result.details == {f"socket_{state.removesuffix('_late')}": True}
    assert elapsed < DOWN_SECONDS + MARGIN


def test_far_deadline_sets_the_time_left_on_the_socket_with_no_per_read_cap(raw_board) -> None:
    """A fixed cap (the old 10 s read timeout) would show here at once, without waiting for it."""
    raw_board("silent")
    far = monotonic() + 60
    connection = client.UnixConnection(Paths().socket, PER_READ, deadline=far)
    try:
        connection.connect()
        connection.sock.sendall(b"GET /whoami HTTP/1.1\r\nHost: localhost\r\n\r\n")
        timeout = connection.sock.gettimeout()
    finally:
        connection.close()
    assert timeout is not None and 50 < timeout <= 60, timeout


def test_bounded_requests_only_inside_whole_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def open_request(self, request, *, timeout):
        seen.append((type(request).__name__, getattr(request, "deadline", None)))
        return BytesIO(b"{}")

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    end = monotonic() + 30
    with client.whole_deadline(end):
        client.Client(Path("/nonexistent")).request("GET", "/whoami")
        client.Client(Path("/nonexistent")).request("GET", "/whoami", deadline=end - 10)
    client.Client(Path("/nonexistent")).request("GET", "/whoami")
    assert seen == [("_BoundedRequest", end), ("_BoundedRequest", end - 10), ("Request", None)]


def test_the_call_deadline_ends_with_its_block(fake_board: _FakeBoard) -> None:
    adapter = StdioClient(Paths())
    with mcp_context.call_deadline(monotonic() + 30):
        adapter.request(SESSION, "GET", "/whoami", {})
    adapter.request(SESSION, "GET", "/whoami", {})
    deadlines = [deadline for _method, path, deadline in fake_board.calls if path == "/whoami"]
    assert isinstance(deadlines[0], float) and deadlines[1] is None, deadlines


@pytest.mark.parametrize(("path", "fields", "present", "absent"), [
    # A new join or helper join: the same caller key names the created agent; without one, a repeat makes another.
    ("/join", {"kind": "codex", "role": "builder"}, ("may have created an agent", "if you passed one", "join_reply_lost",
                                                     "without that key creates another agent"), ("board_read", "session_lost")),
    # A resume: the same key answers session_lost when it was applied; the old name is no longer usable.
    ("/join", {"kind": "codex", "name": "builder", "resume": "a" * 12},
     ("may have replaced", "if you passed one", "session_lost", "join fresh", "session_replaced"),
     ("join_reply_lost", "creates another agent", "board_read")),
    ("/tasks/T1/post", {"text": "x"}, ("A write may still have been applied", "board_read"), ("join_reply_lost", "session_lost")),
])
def test_a_request_that_ran_out_of_time_gets_the_text_for_its_kind(
    fake_board: _FakeBoard, monkeypatch: pytest.MonkeyPatch, path: str, fields: dict[str, object],
    present: tuple[str, ...], absent: tuple[str, ...],
) -> None:
    def lost(self, method: str, path: str, **fields: object) -> dict[str, object]:
        sleep(max(0.0, fields["deadline"] - monotonic()))
        raise client.Unreachable()

    adapter = StdioClient(Paths())
    adapter.connection_id()
    monkeypatch.setattr(mcp_context.Client, "request", lost)
    _elapsed, result = _timed(0.3, lambda: adapter.request(None, "POST", path, fields, op_key=adapter.connection_id() + ":deadline-key"))
    assert _code(result) == ("busy", "deadline_exceeded"), result
    line = fix_line(result, None)
    assert line is not None, result
    assert [text for text in present if text not in line] == [], line
    assert [text for text in absent if text in line] == [], line
