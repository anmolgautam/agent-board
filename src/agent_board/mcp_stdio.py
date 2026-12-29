"""Serve the board tools as newline-delimited MCP JSON-RPC over stdio."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
import json
import os
from queue import Full, Queue
import selectors
import signal
import stat
import sys
from threading import Lock, Thread, current_thread, main_thread
from time import monotonic
from typing import BinaryIO, Never

from . import mcp_tools
from .errors import BoardError, IdentityConflict, error_reason
from .mcp_chats import ChatContexts, open_contexts
from .mcp_context import CodexToolCall, ToolContext, call_deadline, tool_call_seconds
from .paths import Paths
from .wake_claude import _MAX_FRAME_BYTES, _PROTOCOLS

_MAX_OUTPUT_BYTES = 256 * 1024
_WORKER_COUNT = 4
_QUEUE_SIZE = 32
_SERVER_ERROR = -32000
_INTERNAL_ERROR = -32603
_SHUTDOWN_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
_CLOSE_GRACE_SECONDS = 2
_DRAIN_SECONDS = 5.0
_READ_CHUNK_BYTES = 64 * 1024
_SELECT_FD_LIMIT = 1024  # FD_SETSIZE on Linux and macOS
_Host = ToolContext | ChatContexts


@dataclass(frozen=True)
class _Request:
    id: int | str
    method: str
    params: object = field(repr=False)
    codex_call: CodexToolCall | IdentityConflict | None = field(default=None, repr=False)
    # Accepted from stdin: a tool call's deadline counts its time in the queue.
    received: float = field(default_factory=monotonic, repr=False)

    @property
    def is_join(self) -> bool:
        return self.method == "tools/call" and isinstance(self.params, dict) and self.params.get("name") == "board_join"


def _error(code: int, message: str, request_id: int | str | None = None, *, reason: str | None = None) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if reason is not None:
        error["data"] = {"reason": reason}
    return {"id": request_id, "error": error}


def _encode(message: dict[str, object]) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _invalid_number(_value: str) -> Never:
    raise ValueError


def _pin_request(request: _Request, context: _Host) -> _Request:
    params = request.params
    if (request.codex_call is not None or not isinstance(context, ToolContext)
            or not context.trusted_codex_transport or context.host_kind != "codex"
            or request.method != "tools/call" or not isinstance(params, dict)):
        return request
    name = params.get("name")
    if not isinstance(name, str) or not name or not isinstance(params.get("arguments", {}), dict):
        return request
    try:
        return replace(request, codex_call=context.pin_codex_call(params.get("_meta")))
    except IdentityConflict as exc:
        return replace(request, codex_call=exc)


def _dispatch(request: _Request, context: _Host | None) -> dict[str, object]:
    request_id, method, params = request.id, request.method, request.params
    if method not in {"ping", "tools/list", "tools/call"}:
        return _error(-32601, "Method not found", request_id)
    if not isinstance(params, dict):
        return _error(-32602, "Invalid params", request_id)
    if method == "ping":
        return {"id": request_id, "result": {}}
    if context is None:
        return _error(_SERVER_ERROR, "not_initialized", request_id)
    if method == "tools/list":
        return {"id": request_id, "result": {"tools": mcp_tools.tool_descriptors()}}
    name, arguments = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str) or not name or not isinstance(arguments, dict):
        return _error(-32602, "Invalid params", request_id)
    # Count the encoded ID and newline before the tool cuts a page.
    envelope_size = len(_encode({"id": request_id, "result": {}})) - len(b"{}")
    budget = _MAX_OUTPUT_BYTES - envelope_size
    codex_call = _pin_request(request, context).codex_call
    with call_deadline(request.received + tool_call_seconds(name)):
        if isinstance(context, ChatContexts):
            result = context.call(name, arguments, params.get("_meta"), budget=budget)
        else:
            result = mcp_tools.call_tool(context, name, arguments, budget=budget, codex_call=codex_call)
    return {"id": request_id, "result": result}


class _WakeableInput:
    """Read bounded input lines on the main thread without sleeping through a pending signal.

    A signal's C handler can run just after Python's last check for pending signals and
    before the main thread enters its read, or on another thread. Either way the Python
    handler stays pending while the read blocks on open input. The C handler also writes
    to the signal wakeup pipe, so watching that pipe ends the wait. This covers only the
    wait for input, not the main thread's other blocking calls.
    """

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._buffer = bytearray()
        self._eof = False
        # select(), unlike kqueue, reports the end of a named pipe.
        self._selector = selectors.SelectSelector()
        self._wake_read = self._wake_write = -1
        try:
            self._selector.register(fd, selectors.EVENT_READ)
            self._wake_read, self._wake_write = os.pipe()
            if max(fd, self._wake_read) >= _SELECT_FD_LIMIT:
                raise ValueError("descriptor beyond the select limit")
            os.set_blocking(self._wake_read, False)
            os.set_blocking(self._wake_write, False)
            self._selector.register(self._wake_read, selectors.EVENT_READ)
            self._previous_wakeup = signal.set_wakeup_fd(self._wake_write, warn_on_full_buffer=False)
        except BaseException:
            # A shutdown signal can land just after set_wakeup_fd returns: never leave it aimed at a closed pipe.
            if (current := signal.set_wakeup_fd(-1)) != self._wake_write:
                signal.set_wakeup_fd(current)
            self._release()
            raise

    def readline(self, limit: int) -> bytes:
        """Return one line of at most ``limit`` bytes, a shorter tail at EOF, or empty at EOF."""
        while True:
            end = self._buffer.find(b"\n", 0, limit)
            if end >= 0 or len(self._buffer) >= limit or self._eof:
                size = end + 1 if end >= 0 else min(limit, len(self._buffer))
                line = bytes(self._buffer[:size])
                del self._buffer[:size]
                return line
            for key, _events in self._selector.select():
                if key.fd == self._wake_read:
                    # A handler that raises runs before the loop waits again.
                    with suppress(BlockingIOError):
                        os.read(self._wake_read, _READ_CHUNK_BYTES)
                    continue
                chunk = os.read(self._fd, _READ_CHUNK_BYTES)
                self._buffer += chunk
                self._eof = not chunk

    def close(self) -> None:
        """Restore the previous wakeup target, or none if it is gone, then close the pipe."""
        try:
            signal.set_wakeup_fd(self._previous_wakeup)
        except (OSError, ValueError):
            # The previous owner closed its target; never leave the wakeup aimed at this pipe.
            signal.set_wakeup_fd(-1)
        self._release()

    def _release(self) -> None:
        self._selector.close()
        for fd in (self._wake_read, self._wake_write):
            if fd >= 0:
                os.close(fd)


def _wakeable_input(stdin: BinaryIO) -> _WakeableInput | None:
    """Watch the input's descriptor when this thread owns signal handling; otherwise return None."""
    if current_thread() is not main_thread():
        return None
    try:
        fd = stdin.fileno()
        # Reads of a regular file never wait on a peer.
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return _WakeableInput(fd)
    except (OSError, ValueError):
        # No descriptor, or one beyond the select limit.
        return None


@dataclass
class _WorkerQueue:
    requests: Queue[_Request | None] = field(default_factory=lambda: Queue(maxsize=_QUEUE_SIZE))
    workers: list[Thread] = field(default_factory=list)

    def start(self, count: int, prefix: str, context: _Host,
              work: Callable[[_Host, Queue[_Request | None]], None]) -> None:
        for index in range(count):
            worker = Thread(target=work, args=(context, self.requests), name=f"{prefix}-{index}", daemon=True)
            worker.start()
            self.workers.append(worker)


def _drain(*queues: _WorkerQueue) -> None:
    """Let workers from both queues finish accepted calls until one shared deadline.

    A call still running, or still queued, at the deadline gets no reply: the caller then stops
    output and closes the connection.
    """
    end = monotonic() + _DRAIN_SECONDS
    for pool in queues:
        try:
            for _worker in pool.workers:
                pool.requests.put(None, timeout=max(0.0, end - monotonic()))
        except Full:
            # A saturated queue must not prevent a different idle pool from being stopped.
            continue
    for pool in queues:
        for worker in pool.workers:
            worker.join(max(0.0, end - monotonic()))


def serve_stdio(
    stdin: BinaryIO, stdout: BinaryIO, *, open_connection: Callable[[], _Host],
    close_connection: Callable[[_Host], None],
) -> None:
    """Serve requests through EOF or a shutdown signal, then close any used connection."""
    output_lock = Lock()
    output_fd = None
    with suppress(OSError):
        output_fd = stdout.fileno()
    tools, joins = _WorkerQueue(), _WorkerQueue()
    context: _Host | None = None
    stopping = False
    starting_workers = False
    deferred_signal: int | None = None
    previous_handlers = {}

    def interrupt(signum: int, _frame: object) -> None:
        nonlocal stopping, deferred_signal
        if stopping:
            return
        if starting_workers:
            # An exception raised inside Thread.start can break threading's own locks.
            deferred_signal = deferred_signal or signum
            return
        stopping = True
        raise SystemExit(128 + signum)

    def close(active_context: _Host) -> None:
        # Shutdown has no peer for a reply. Keep cleanup exceptions out of the process logs.
        with suppress(BoardError, OSError):
            close_connection(active_context)

    def send(reply: dict[str, object]) -> None:
        frame = _encode(reply)
        if len(frame) > _MAX_OUTPUT_BYTES:
            request_id = reply["id"]
            frame = _encode(_error(_SERVER_ERROR, "too_large", request_id if isinstance(request_id, (int, str)) else None))
            if len(frame) > _MAX_OUTPUT_BYTES:
                frame = _encode(_error(_SERVER_ERROR, "too_large"))
        with output_lock:
            if stopping:
                return
            try:
                remaining = memoryview(frame)
                while remaining:
                    # A daemon worker must never hold Python's buffered stdout lock at exit.
                    count = os.write(output_fd, remaining) if output_fd is not None else stdout.write(remaining)
                    if not count:
                        return
                    remaining = remaining[count:]
                if output_fd is None:
                    stdout.flush()
            except OSError:
                # The peer can stop reading before it closes stdin.
                return

    def respond(request: _Request, active_context: _Host | None) -> None:
        try:
            send(_dispatch(request, active_context))
        except Exception:
            # A tool or its result encoder can fail in an unexpected way. Neither
            # exception text nor a traceback belongs on the protocol or in its logs.
            send(_error(_INTERNAL_ERROR, "internal", request.id))

    def work(active_context: _Host, requests: Queue[_Request | None]) -> None:
        while not stopping:
            request = requests.get()
            if request is None or stopping:
                return
            respond(request, active_context)

    wakeable: _WakeableInput | None = None
    try:
        if current_thread() is main_thread():
            for sig in _SHUTDOWN_SIGNALS:
                previous_handlers[sig] = signal.signal(sig, interrupt)
        wakeable = _wakeable_input(stdin)
        readline = stdin.readline if wakeable is None else wakeable.readline
        while frame := readline(_MAX_FRAME_BYTES + 1):
            if len(frame) > _MAX_FRAME_BYTES or not frame.endswith(b"\n"):
                # Discard chunks of this line without parsing its tail as a request.
                while frame and not frame.endswith(b"\n"):
                    frame = readline(_MAX_FRAME_BYTES + 1)
                send(_error(-32700, "Parse error"))
                continue
            try:
                message = json.loads(frame.decode("utf-8"), parse_constant=_invalid_number)
            except (ValueError, RecursionError):
                send(_error(-32700, "Parse error"))
                continue
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(method := message.get("method"), str):
                send(_error(-32600, "Invalid Request"))
                continue
            if "id" not in message:
                continue
            request_id = message["id"]
            if type(request_id) not in {int, str}:
                send(_error(-32600, "Invalid Request"))
                continue
            params = message.get("params", {})
            request = _Request(request_id, method, params)
            if method == "initialize":
                if context is not None:
                    send(_error(-32600, "Invalid Request", request_id))
                    continue
                if not isinstance(params, dict) or not isinstance(version := params.get("protocolVersion"), str):
                    send(_error(-32602, "Invalid params", request_id))
                    continue
                try:
                    context = open_connection()
                except BoardError as exc:
                    send(_error(_SERVER_ERROR, exc.code, request_id, reason=error_reason(exc.code, exc.details.get("reason"))))
                    continue
                except Exception:
                    # Enrollment has not started, and the next initialize can retry.
                    send(_error(_INTERNAL_ERROR, "internal", request_id))
                    continue
                send({"id": request_id, "result": {
                    "protocolVersion": version if version in _PROTOCOLS else _PROTOCOLS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agent-board", "version": "1.0"},
                }})
                starting_workers = True
                tools.start(_WORKER_COUNT, "board-mcp", context, work)
                joins.start(1, "board-mcp-join", context, work)
                starting_workers = False
                if deferred_signal is not None:
                    interrupt(deferred_signal, None)
            elif method == "ping" or context is None:
                respond(request, context)
            else:
                try:
                    # Bind in frame order, before workers can run tools out of order.
                    pool = joins if request.is_join else tools
                    pool.requests.put_nowait(_pin_request(request, context))
                except Full:
                    send(_error(_SERVER_ERROR, "busy", request_id))
        # EOF drains accepted requests within one bound. A shutdown signal can interrupt the drain.
        _drain(tools, joins)
    finally:
        stopping = True
        try:
            if context is not None:
                # Time out even if a worker is still inside the adapter's connection lock.
                closer = Thread(target=close, args=(context,), name="board-mcp-close", daemon=True)
                closer.start()
                closer.join(_CLOSE_GRACE_SECONDS)
        finally:
            try:
                if wakeable is not None:
                    wakeable.close()
            finally:
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)


def serve_opencode(paths: Paths) -> int:
    """Serve every chat of an OpenCode project from this one process."""
    chats = open_contexts(paths, os.environ)
    serve_stdio(sys.stdin.buffer, sys.stdout.buffer, open_connection=lambda: chats, close_connection=lambda _: chats.close())
    return 0
