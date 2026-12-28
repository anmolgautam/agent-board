"""Black-box harness for ``board mcp``: real child processes on a temporary board.

Every test drives ``board mcp`` over stdio, exactly as an MCP client app does. The
board server runs in the test process (the ``http_board`` fixture); the children
reach it through the Unix socket named by the inherited ``BOARD_STATE``.

``UnixProxy`` sits between one child and the board when a test needs to lose or
hold a reply on the wire. Wall-clock limits are generous on purpose: CI runners
are slow, and a limit here only bounds a hung test, it never proves speed.
"""

from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, field
import itertools
import json
import os
from pathlib import Path
import re
import selectors
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Event, Lock, Thread
from time import monotonic, sleep

import pytest

from agent_board.client import Client
from agent_board.paths import Paths
from agent_board.store_identity import Session
from helpers_server import BoardHTTP


SRC = Path(__file__).resolve().parents[1] / "src"
PROTOCOL = "2025-06-18"
CALL_SECONDS = 120.0
EXIT_SECONDS = 60.0
# A held reply sends one byte this often: well inside the board client's 10 s per-read timeout.
TRICKLE_SECONDS = 2.0
TOOLS = ("board_join", "board_status", "board_inbox", "board_pending", "board_wake_enable",
         "board_wake_confirm", "board_wake_show", "board_wake_disable", "board_pickup", "board_answer",
         "board_ack", "board_read", "board_handoff", "board_tasks", "board_post", "board_ask",
         "board_review")
# Host markers that would make the child detect a host kind; the tests pick kinds explicitly.
HOST_MARKERS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT",
                "GROK_SESSION_ID", "BOARD_AS", "BOARD_AGENT", "BOARD_TOKEN", "BOARD_URL")


class RpcError(AssertionError):
    """A JSON-RPC error object where a result was expected."""

    def __init__(self, error: object) -> None:
        super().__init__(f"JSON-RPC error: {error!r}")
        self.error = error


@dataclass
class ToolReply:
    """One decoded ``tools/call`` result: the MCP ``isError`` flag and the JSON text item."""

    is_error: bool
    payload: dict[str, object]

    @property
    def ok(self) -> bool:
        return not self.is_error and self.payload.get("ok") is True

    @property
    def data(self) -> dict[str, object]:
        assert self.ok, self.payload
        data = self.payload["data"]
        assert isinstance(data, dict)
        return data

    @property
    def error(self) -> object:
        return self.payload.get("error")

    @property
    def reason(self) -> object:
        return self.payload.get("reason")


def decode_tool_result(message: dict[str, object]) -> ToolReply:
    """Check the section 3 envelope: one text item holding a JSON object, ``isError`` matching ``ok``."""
    if "error" in message:
        raise RpcError(message["error"])
    result = message["result"]
    assert isinstance(result, dict), message
    content = result.get("content")
    assert isinstance(content, list) and len(content) == 1, result
    item = content[0]
    assert isinstance(item, dict) and item.get("type") == "text", item
    payload = json.loads(item["text"])
    assert isinstance(payload, dict), payload
    is_error = result.get("isError", False) is True
    assert is_error == (payload.get("ok") is not True), result
    return ToolReply(is_error, payload)


def child_env(*, state: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Inherit the test's temporary ``BOARD_HOME`` and ``BOARD_STATE``; import this checkout's source."""
    env = {key: value for key, value in os.environ.items() if key not in HOST_MARKERS}
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(SRC), os.environ.get("PYTHONPATH", "")) if part)
    env["PYTHONUNBUFFERED"] = "1"
    if state is not None:
        env["BOARD_STATE"] = str(state)
    env.update(extra or {})
    return env


class McpProcess:
    """One ``board mcp`` child. Replies are matched by id, so calls may be in flight together."""

    def __init__(self, cwd: Path, env: dict[str, str], log: Path, *, argv: Sequence[str] | None = None) -> None:
        self.stderr_path = log
        self._stderr = log.open("wb")
        self.proc = subprocess.Popen(
            list(argv or (sys.executable, "-m", "agent_board.cli", "mcp")),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr, cwd=cwd, env=env,
        )
        assert self.proc.stdin is not None
        # Frames go straight to the descriptor; the buffered writer is only ever closed.
        self._stdin_fd = self.proc.stdin.fileno()
        os.set_blocking(self._stdin_fd, False)
        self.frames: list[bytes] = []
        self._replies: dict[object, dict[str, object]] = {}
        self._changed = Condition()
        self._eof = False
        self._ids = itertools.count(1)
        # Request ids of board_join calls: the only replies whose resume handle a leak scan may skip.
        self.join_ids: set[int] = set()
        self._write_lock = Lock()
        self._reader = Thread(target=self._read, daemon=True, name="mcp-harness-reader")
        self._reader.start()

    def _read(self) -> None:
        stdout = self.proc.stdout
        assert stdout is not None
        for line in stdout:
            with self._changed:
                self.frames.append(line)
                try:
                    message = json.loads(line)
                except ValueError:
                    message = None
                if isinstance(message, dict) and ("result" in message or "error" in message):
                    self._replies[message.get("id")] = message
                self._changed.notify_all()
        with self._changed:
            self._eof = True
            self._changed.notify_all()

    # Wire level -------------------------------------------------------------------------

    def write_raw(self, frame: bytes, *, timeout: float = CALL_SECONDS) -> None:
        """Write a whole frame to the child's stdin by ``timeout``, or kill and reap the child and fail.

        The pipe is non-blocking, so a child that stops reading fails the test instead of hanging it.
        """
        stdin = self.proc.stdin
        assert stdin is not None
        end = monotonic() + timeout
        with self._write_lock, selectors.DefaultSelector() as ready:
            ready.register(self._stdin_fd, selectors.EVENT_WRITE)
            remaining = memoryview(frame)
            while remaining:
                left = end - monotonic()
                if left <= 0:
                    self.kill()
                    raise AssertionError(f"board mcp did not take a {len(frame)}-byte frame within {timeout:g}s; "
                                         f"{len(frame) - len(remaining)} bytes written; child killed")
                if ready.select(min(left, 1.0)):
                    with suppress(BlockingIOError):
                        remaining = remaining[os.write(self._stdin_fd, remaining):]

    def send(self, method: str, params: dict[str, object] | None = None) -> int:
        request_id = next(self._ids)
        message: dict[str, object] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.write_raw(json.dumps(message).encode() + b"\n")
        return request_id

    def notify(self, method: str, params: dict[str, object] | None = None) -> None:
        message: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.write_raw(json.dumps(message).encode() + b"\n")

    def reply(self, request_id: object, timeout: float = CALL_SECONDS) -> dict[str, object]:
        end = monotonic() + timeout
        with self._changed:
            while request_id not in self._replies:
                left = end - monotonic()
                if self._eof:
                    raise AssertionError(f"board mcp closed stdout before replying to {request_id!r}; "
                                         f"exit={self.proc.poll()!r}; stderr tail: {self.stderr_text[-400:]!r}")
                if left <= 0:
                    raise AssertionError(f"no reply to {request_id!r} within {timeout:g}s")
                self._changed.wait(min(left, 1.0))
            return self._replies[request_id]

    def has_reply(self, request_id: object) -> bool:
        with self._changed:
            return request_id in self._replies

    def request(self, method: str, params: dict[str, object] | None = None, *, timeout: float = CALL_SECONDS) -> dict[str, object]:
        message = self.reply(self.send(method, params), timeout)
        if "error" in message:
            raise RpcError(message["error"])
        result = message["result"]
        assert isinstance(result, dict), message
        return result

    # MCP level --------------------------------------------------------------------------

    def initialize(self) -> dict[str, object]:
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "board-test-harness", "version": "0"},
        })
        self.notify("notifications/initialized")
        return result

    def start_call(self, tool: str, args: dict[str, object]) -> int:
        request_id = self.send("tools/call", {"name": tool, "arguments": args})
        if tool == "board_join":
            self.join_ids.add(request_id)
        return request_id

    def finish_call(self, request_id: int, *, timeout: float = CALL_SECONDS) -> ToolReply:
        return decode_tool_result(self.reply(request_id, timeout))

    def call(self, tool: str, args: dict[str, object], *, timeout: float = CALL_SECONDS) -> ToolReply:
        return self.finish_call(self.start_call(tool, args), timeout=timeout)

    def join(self, *, kind: str = "codex", role: str = "builder", channel: str = "#ctx-fix",
             op_key: str | None = None) -> dict[str, object]:
        """Enroll a new agent on this connection and return the join ``data``."""
        args: dict[str, object] = {"mode": "new", "kind": kind, "role": role, "channel": channel}
        if op_key is not None:
            args["op_key"] = op_key
        reply = self.call("board_join", args)
        assert reply.ok, reply.payload
        return reply.data

    # Lifecycle and logs -----------------------------------------------------------------

    def close(self, timeout: float = EXIT_SECONDS) -> int:
        """Close stdin, the way an app ends the session, and wait for a clean exit."""
        stdin = self.proc.stdin
        if stdin is not None and not stdin.closed:
            with suppress(OSError):
                stdin.close()
        code = self.proc.wait(timeout=timeout)
        self._reader.join(timeout=timeout)
        return code

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=EXIT_SECONDS)
        with suppress(OSError):
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        self._stderr.close()

    def scan_text(self) -> str:
        """Everything the child wrote to stdout, decoded for a leak scan, without join handles."""
        return without_join_handles(self.stdout_text, self.join_ids)

    @property
    def stdout_text(self) -> str:
        with self._changed:
            return b"".join(self.frames).decode("utf-8", "replace")

    @property
    def stderr_text(self) -> str:
        with suppress(ValueError):  # Already closed by kill().
            self._stderr.flush()
        return self.stderr_path.read_bytes().decode("utf-8", "replace")


@dataclass
class McpBoard:
    """A temporary board served in this process, with factories for ``board mcp`` children."""

    http: BoardHTTP
    service: object
    logs: Path
    children: list[McpProcess] = field(default_factory=list)

    @property
    def database(self) -> Path:
        return self.http.database

    @property
    def repo(self) -> Path:
        return self.http.repo

    def spawn(self, *, state: Path | None = None, cwd: Path | None = None,
              extra_env: dict[str, str] | None = None, initialize: bool = True) -> McpProcess:
        child = McpProcess(cwd or self.repo, child_env(state=state, extra=extra_env),
                           self.logs / f"mcp-{len(self.children) + 1}.stderr")
        self.children.append(child)
        if initialize:
            child.initialize()
        return child

    def client(self, name: str) -> Client:
        """A plain CLI-path client for a fixture agent (no connection header)."""
        selector, _, secret = self.http.tokens[name].partition(".")
        agent, _, handle = selector.partition("@")
        return Client(Paths().socket, Session(agent, handle, secret))

    def task(self) -> str:
        """Create a task on the shared channel; any channel member may post on it."""
        return str(self.http.create()["task_id"])

    def listening(self, name: str) -> bool:
        """True while the board holds a parked wait for ``name`` (a sync point, never an assertion target)."""
        waits = getattr(self.service, "_waits", None)
        assert isinstance(waits, dict), "the board service no longer exposes its wait table"
        return name in dict(waits)

    def db(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def posts(self, *, prefix: str) -> list[sqlite3.Row]:
        """Every post event whose text starts with ``prefix``, oldest first."""
        with closing(self.db()) as db:
            return db.execute(
                "SELECT id, author, via, connection, json_extract(data,'$.text') AS text FROM events "
                "WHERE type='post' AND substr(json_extract(data,'$.text'),1,?)=? ORDER BY id",
                (len(prefix), prefix),
            ).fetchall()

    def questions(self, *, prefix: str) -> list[sqlite3.Row]:
        """Every ``question.ask`` event whose question starts with ``prefix``, oldest first."""
        with closing(self.db()) as db:
            return db.execute(
                "SELECT id, author, json_extract(data,'$.question') AS text FROM events "
                "WHERE type='question.ask' AND substr(json_extract(data,'$.question'),1,?)=? ORDER BY id",
                (len(prefix), prefix),
            ).fetchall()

    def unacked(self, agent: str) -> list[int]:
        with closing(self.db()) as db:
            return [row[0] for row in db.execute(
                "SELECT event_id FROM inbox WHERE agent=? AND acked_at IS NULL ORDER BY event_id", (agent,))]

    def live_connections(self) -> int:
        with closing(self.db()) as db:
            return int(db.execute("SELECT count(*) FROM connections").fetchone()[0])

    def agent_exists(self, name: str) -> bool:
        with closing(self.db()) as db:
            return db.execute("SELECT 1 FROM agents WHERE name=?", (name,)).fetchone() is not None

    def stop_children(self) -> None:
        for child in self.children:
            with suppress(OSError, subprocess.TimeoutExpired, ValueError):
                if child.proc.poll() is None:
                    child.close(timeout=10)
            child.kill()


@pytest.fixture
def mcp_board(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[McpBoard]:
    """``http_board`` plus a handle on its service, for the one wait-table sync point."""
    from agent_board import server

    services: list[object] = []
    real = server.create_server

    def capture(*args: object, **kwargs: object) -> object:
        service = real(*args, **kwargs)  # type: ignore[arg-type]
        services.append(service)
        return service

    monkeypatch.setattr(server, "create_server", capture)
    http = request.getfixturevalue("http_board")
    assert len(services) == 1
    logs = tmp_path / "mcp-logs"
    logs.mkdir()
    board = McpBoard(http, services[0], logs)
    try:
        yield board
    finally:
        board.stop_children()


def wait_until(predicate: Callable[[], bool], *, timeout: float = CALL_SECONDS, what: str = "condition") -> None:
    end = monotonic() + timeout
    while not predicate():
        if monotonic() > end:
            raise AssertionError(f"timed out after {timeout:g}s waiting for {what}")
        sleep(0.05)


# Leak scans -------------------------------------------------------------------------------


_HANDLE_SHAPE = re.compile(r"[a-z0-9]{1,32}")
_RESUME_KEYS = {"name", "handle", "kind"}
HANDLE_PLACEHOLDER = "<handle>"


def _tool_payload(message: object) -> dict[str, object] | None:
    """The JSON object inside a ``tools/call`` result's single text item, if there is one."""
    result = message.get("result") if isinstance(message, dict) else None
    content = result.get("content") if isinstance(result, dict) else None
    if not (isinstance(content, list) and content and isinstance(content[0], dict)):
        return None
    text = content[0].get("text")
    if not isinstance(text, str):
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _scrub_join(payload: dict[str, object]) -> None:
    """Check a successful join's ``data.resume`` is exactly name, handle and kind; blank the handle."""
    data = payload.get("data")
    assert isinstance(data, dict), "join reply without data"
    resume = data.get("resume")
    assert isinstance(resume, dict) and set(resume) == _RESUME_KEYS, \
        f"join reply resume has keys {sorted(resume) if isinstance(resume, dict) else type(resume).__name__}"
    assert resume["name"] == data.get("as"), "join reply resume names another agent"
    assert resume["kind"] == data.get("kind"), "join reply resume has another kind"
    handle = resume["handle"]
    assert isinstance(handle, str) and _HANDLE_SHAPE.fullmatch(handle), "join reply resume handle has the wrong shape"
    resume["handle"] = HANDLE_PLACEHOLDER


def without_join_handles(frame_text: str, join_ids: Collection[object]) -> str:
    """Text for a leak scan: every frame, minus only the resume handle of each successful join.

    A reply counts as a join only when its id is one of ``join_ids`` (the ids of ``board_join``
    calls) and its result is ``ok``; its ``data.resume`` must then hold exactly name, handle and
    kind for the joined agent, and only the handle value is replaced. Every other frame and field
    stays in the scan. Each decoded payload is added unescaped, so a non-ASCII value that the wire
    escapes twice is still found.
    """
    out = []
    for line in frame_text.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        payload = _tool_payload(message)
        if payload is not None and message.get("id") in join_ids and payload.get("ok") is True:
            _scrub_join(payload)
            message["result"]["content"][0]["text"] = json.dumps(payload, ensure_ascii=False)
        else:
            out.append(line)
        out.append(json.dumps(message, ensure_ascii=False))
        if payload is not None:
            out.append(json.dumps(payload, ensure_ascii=False))
    return "\n".join(out)


def leaks(text: str, forbidden: dict[str, str]) -> list[str]:
    """Return the labels of every forbidden value found in ``text`` (labels only, never the values)."""
    return sorted(label for label, value in forbidden.items() if value and value in text)


# Wire proxy -------------------------------------------------------------------------------


@dataclass
class _Rule:
    prefix: bytes
    action: str  # "drop", "hold" or "replace"
    remaining: int
    gate: Event = field(default_factory=Event)
    body: bytes = b""
    then: Callable[[], object] | None = None


class UnixProxy:
    """A Unix-socket proxy in front of the board for one child's ``BOARD_STATE``.

    ``drop`` forwards a matching request, lets the board commit and answer, then closes the
    child's connection without the reply: a lost reply. ``hold`` keeps the board's reply until
    ``release``: a slow read. ``replace`` keeps the board's status and headers but swaps the body
    (a well-formed reply the child does not expect). Everything else passes straight through.
    """

    def __init__(self, upstream: Path, *, parent: Path | None = None) -> None:
        # A short parent keeps the socket path inside the Unix limit; the smoke passes its scratch dir.
        self._dir = TemporaryDirectory(dir=str(parent or "/tmp"), prefix="mcpx-")
        self.state = Path(self._dir.name)
        self.path = self.state / "board.sock"
        self.upstream = upstream
        self._rules: list[_Rule] = []
        self._lock = Condition()
        self.dropped: list[str] = []
        self.replaced: list[str] = []
        self.held = 0
        self.seen: list[str] = []
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(self.path))
        self._server.listen(64)
        self._closed = False
        self._accepter = Thread(target=self._accept, daemon=True, name="mcp-proxy-accept")
        self._accepter.start()

    def drop(self, method: str, path_prefix: str, *, times: int = 1, then: Callable[[], object] | None = None) -> None:
        """Lose the reply after the board has answered; ``then`` runs before the child sees the loss."""
        with self._lock:
            self._rules.append(_Rule(f"{method} {path_prefix}".encode(), "drop", times, then=then))

    def hold(self, method: str, path_prefix: str, *, times: int = 1_000) -> Event:
        rule = _Rule(f"{method} {path_prefix}".encode(), "hold", times)
        with self._lock:
            self._rules.append(rule)
        return rule.gate

    def replace(self, method: str, path_prefix: str, body: bytes, *, times: int = 1) -> None:
        with self._lock:
            self._rules.append(_Rule(f"{method} {path_prefix}".encode(), "replace", times, body=body))

    def wait_held(self, count: int, *, timeout: float = CALL_SECONDS) -> None:
        end = monotonic() + timeout
        with self._lock:
            while self.held < count:
                left = end - monotonic()
                if left <= 0:
                    raise AssertionError(f"proxy holds {self.held} replies, expected {count}")
                self._lock.wait(min(left, 1.0))

    def release_all(self) -> None:
        with self._lock:
            for rule in self._rules:
                rule.gate.set()

    def close(self) -> None:
        self.release_all()
        self._closed = True
        with suppress(OSError):
            self._server.close()
        self._dir.cleanup()

    @staticmethod
    def _trickle(down: socket.socket, reply: bytes, gate: Event) -> int:
        """Hold a reply until ``gate``, sending one header byte at a time so the child's own
        per-read socket timeout never fires; the headers are never completed while held."""
        limit = max(0, reply.find(b"\r\n\r\n"))
        sent = 0
        end = monotonic() + CALL_SECONDS * 2
        while not gate.wait(TRICKLE_SECONDS) and monotonic() < end:
            if sent < limit:
                down.sendall(reply[sent:sent + 1])
                sent += 1
        return sent

    def _match(self, head: bytes) -> _Rule | None:
        with self._lock:
            for rule in self._rules:
                if rule.remaining > 0 and head.startswith(rule.prefix):
                    rule.remaining -= 1
                    return rule
        return None

    def _accept(self) -> None:
        while not self._closed:
            try:
                down, _ = self._server.accept()
            except OSError:
                return
            Thread(target=self._serve, args=(down,), daemon=True, name="mcp-proxy-conn").start()

    def _serve(self, down: socket.socket) -> None:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(str(self.upstream))
            head = b""
            while b"\r\n" not in head:
                chunk = down.recv(65536)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0]
            with self._lock:
                self.seen.append(line.decode("latin-1"))
            rule = self._match(line)
            up.sendall(head)
            Thread(target=_pump, args=(down, up), daemon=True, name="mcp-proxy-pump").start()
            reply = _read_reply(up)
            if rule is not None and rule.action == "drop":
                with self._lock:
                    self.dropped.append(line.decode("latin-1"))
                if rule.then is not None:
                    rule.then()
                return
            if rule is not None and rule.action == "replace":
                with self._lock:
                    self.replaced.append(line.decode("latin-1"))
                reply = _with_body(reply, rule.body)
            if rule is not None and rule.action == "hold":
                with self._lock:
                    self.held += 1
                    self._lock.notify_all()
                sent = self._trickle(down, reply, rule.gate)
                reply = reply[sent:]
            down.sendall(reply)
        except OSError:
            return
        finally:
            for side in (down, up):
                with suppress(OSError):
                    side.shutdown(socket.SHUT_RDWR)
                side.close()


def _pump(source: socket.socket, sink: socket.socket) -> None:
    with suppress(OSError):
        while chunk := source.recv(65536):
            sink.sendall(chunk)


def _read_reply(up: socket.socket) -> bytes:
    """Read one complete HTTP reply: headers, then Content-Length bytes or until the board closes."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = up.recv(65536)
        if not chunk:
            return data
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    length = None
    for header in head.split(b"\r\n")[1:]:
        name, _, value = header.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    while length is None or len(body) < length:
        chunk = up.recv(65536)
        if not chunk:
            break
        body += chunk
    return head + b"\r\n\r\n" + body


def _with_body(reply: bytes, body: bytes) -> bytes:
    """The same status line and headers with ``body`` and a matching Content-Length."""
    head = reply.partition(b"\r\n\r\n")[0].split(b"\r\n")
    kept = [line for line in head if line.partition(b":")[0].strip().lower() != b"content-length"]
    return b"\r\n".join([*kept, b"Content-Length: " + str(len(body)).encode()]) + b"\r\n\r\n" + body


@pytest.fixture
def proxy() -> Iterator[Callable[[], UnixProxy]]:
    """Make proxies in front of the test board's socket; each has its own ``state`` dir for a child."""
    made: list[UnixProxy] = []

    def make() -> UnixProxy:
        made.append(UnixProxy(Paths().socket))
        return made[-1]

    try:
        yield make
    finally:
        for item in made:
            item.close()
