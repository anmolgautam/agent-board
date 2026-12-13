"""Run the S0 health app on a pre-bound socket under the board supervisor."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager, suppress
import logging
import socket
from threading import Event, Thread, current_thread
from time import monotonic
from typing import Any, cast

from fastapi import FastAPI
import h11
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Lifespan, Message, Receive, Scope, Send
import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.server import ServerState

from .errors import BoardError
from .web_policy import DEFAULT_CSP
from .web_startup import WEB_START_SECONDS, WebRuntimeStartFailed as WebRuntimeStartFailed, WebStartupReason

_LOG = logging.getLogger(__name__)
_DRAIN_SECONDS = 3
_STREAM_SEND_SECONDS = 2.0
_HTTP_SEND_SECONDS = 5.0
_LOG_INTERVAL_SECONDS = 5.0
_MAX_TCP_CONNECTIONS = 80
# The selector loop can accept this many sockets in one batch before protocol admission.
_TCP_BACKLOG = 16
_REQUEST_HEADER_SECONDS = 5.0
_MAX_HEADER_BYTES = 64 * 1024
_DENIAL_HEADERS = {
    "cache-control": "no-store",
    "content-security-policy": DEFAULT_CSP,
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}
_UNAVAILABLE = JSONResponse({"status": "unavailable"}, status_code=503, headers={**_DENIAL_HEADERS, "Retry-After": "2"})
_UVICORN_CODES = {
    "Exceeded concurrency limit.": "web_request_refused",
    "Invalid HTTP request received.": "web_request_invalid",
    "Unsupported upgrade request.": "web_upgrade_refused",
    "Exception in ASGI application\n": "web_app_failed",
    "web_lifespan_failed": "web_lifespan_failed",
}


class _WebAppFailed(BoardError):
    code = "web_app_failed"


class _BoundedH11Connection(h11.Connection):
    def next_event(self) -> h11.Event | type[h11.NEED_DATA] | type[h11.PAUSED]:
        # h11 limits incomplete events. Also measure the wire bytes consumed by each
        # complete request head before uvicorn dispatches it, including pipelined heads.
        buffered = len(self._receive_buffer)
        event = super().next_event()
        if isinstance(event, h11.Request) and buffered - len(self._receive_buffer) > _MAX_HEADER_BYTES:
            raise h11.RemoteProtocolError("Request headers too large", error_status_hint=431)
        return event


class _BoundedH11Protocol(H11Protocol):
    def __init__(
        self, config: uvicorn.Config, server_state: ServerState, app_state: dict[str, Any], _loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        super().__init__(config, server_state, app_state, _loop)
        self.access_log = False
        self.conn = _BoundedH11Connection(h11.SERVER, max_incomplete_event_size=_MAX_HEADER_BYTES)
        self._admitted = False
        self._header_deadline: asyncio.TimerHandle | None = None

    def send_400_response(self, msg: str) -> None:
        # h11 rejects malformed framing before a route can format the denial.
        body = b'{"error":"invalid_input"}'
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            *((name.encode("ascii"), value.encode("ascii")) for name, value in _DENIAL_HEADERS.items()),
            (b"connection", b"close"),
        ]
        try:
            self.transport.write(self.conn.send(h11.Response(status_code=400, headers=headers)))
            self.transport.write(self.conn.send(h11.Data(data=body)))
            self.transport.write(self.conn.send(h11.EndOfMessage()))
        finally:
            self.transport.close()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        stream = cast(asyncio.Transport, transport)
        if len(self.connections) >= _MAX_TCP_CONNECTIONS:
            stream.abort()
            return
        self._admitted = True
        super().connection_made(stream)
        self._arm_header_deadline()

    def connection_lost(self, exc: Exception | None) -> None:
        if self._admitted:
            self._cancel_header_deadline()
            super().connection_lost(exc)

    def data_received(self, data: bytes) -> None:
        if self._admitted and not self.transport.is_closing():
            super().data_received(data)

    def handle_events(self) -> None:
        previous = self.cycle
        super().handle_events()
        if self.cycle is not previous:
            self._cancel_header_deadline()

    def on_response_complete(self) -> None:
        if not self.transport.is_closing():
            self._arm_header_deadline()
        super().on_response_complete()

    def _arm_header_deadline(self) -> None:
        self._cancel_header_deadline()
        self._header_deadline = self.loop.call_later(_REQUEST_HEADER_SECONDS, self.transport.abort)

    def _cancel_header_deadline(self) -> None:
        if self._header_deadline is not None:
            self._header_deadline.cancel()
            self._header_deadline = None


def create_health_app(*, lifespan: Lifespan[FastAPI] | None = None) -> FastAPI:
    """Create the S0 FastAPI app with only a health endpoint."""
    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False,
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


class AttachmentSendDeadline(ConnectionAbortedError):
    """An attachment response exceeded its write deadline after starting."""


class _RuntimeLogs(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self._thread = current_thread()
        self._buckets: dict[str, tuple[float, int]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if current_thread() is not self._thread:
            return True
        if record.levelno < logging.WARNING:
            return False
        if record.name == "asyncio":
            code = "web_loop_failed"
        else:
            message = record.msg if isinstance(record.msg, str) else ""
            if message.startswith("No supported WebSocket library detected."):
                # Uvicorn already warned about the unsupported upgrade.
                return False
            code = _UVICORN_CODES.get(message, "web_server_failed")
            if code == "web_app_failed" and record.exc_info and type(record.exc_info[1]) is AttachmentSendDeadline:
                return False
        now = monotonic()
        deadline, pending = self._buckets.get(code, (now, 0))
        pending += 1
        if now >= deadline:
            _LOG.warning("%s count=%d", code, pending)
            deadline, pending = now + _LOG_INTERVAL_SECONDS, 0
        self._buckets[code] = (deadline, pending)
        return False

    def flush(self) -> None:
        for code, (_, pending) in self._buckets.items():
            if pending:
                _LOG.warning("%s count=%d", code, pending)


@contextmanager
def _runtime_logs() -> Iterator[None]:
    # Uvicorn's server, lifespan and h11 classes share a library logger.
    # Only records emitted on this runtime's thread go through our log policy.
    loggers = (logging.getLogger("uvicorn.error"), logging.getLogger("asyncio"))
    logs = _RuntimeLogs()
    for logger in loggers:
        logger.addFilter(logs)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(logs)
        logs.flush()


class _BoundedStreamSends:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._pending: set[asyncio.Future[None]] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        is_stream = False

        async def write(message: Message) -> None:
            nonlocal is_stream
            if message["type"] == "http.response.start":
                is_stream = any(
                    key.lower() == b"content-type" and value.partition(b";")[0].strip().lower() == b"text/event-stream"
                    for key, value in message.get("headers", ())
                )
            if not is_stream:
                async with asyncio.timeout(_HTTP_SEND_SECONDS):
                    await send(message)
                return

            pending = asyncio.ensure_future(send(message))
            self._pending.add(pending)
            try:
                async with asyncio.timeout(_STREAM_SEND_SECONDS):
                    await pending
            except asyncio.CancelledError:
                # An aborted send must unwind the stream's response task group. Cancellation
                # of just its send child would leave the disconnect listener waiting.
                caller = asyncio.current_task()
                if caller is not None and not caller.cancelling():
                    raise ConnectionAbortedError("sse_send_stopped") from None
                raise
            finally:
                self._pending.discard(pending)

        await self._app(scope, receive, write)

    def cancel_pending(self) -> None:
        for pending in self._pending:
            pending.cancel()


class WebRuntime:
    """Own a pre-bound socket from start through the exit of one uvicorn thread."""

    def __init__(self, listener: socket.socket, app: ASGIApp | None = None) -> None:
        self.closing = asyncio.Event()
        self._listener = listener
        self._app = _BoundedStreamSends(create_health_app() if app is None else app)
        self._startup_done = Event()
        self._ready = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._admitting = True
        self._stop_requested = False
        self._force_requested = False
        self._server = uvicorn.Server(uvicorn.Config(
            self._dispatch, interface="asgi3", loop="asyncio", http=_BoundedH11Protocol, http2=False, ws="none", lifespan="on",
            proxy_headers=False, forwarded_allow_ips=[], server_header=False, date_header=False,
            access_log=False, log_config=None, reload=False, workers=1, limit_concurrency=80, backlog=_TCP_BACKLOG,
            timeout_keep_alive=5, timeout_graceful_shutdown=_DRAIN_SECONDS,
            h11_max_incomplete_event_size=_MAX_HEADER_BYTES, callback_notify=self._mark_ready,
        ))
        self._thread = Thread(target=self._run, name="board-web", daemon=True)

    def start(self, *, timeout: float = WEB_START_SECONDS) -> None:
        """Start once and wait for lifespan and the listening socket to be ready."""
        self._thread.start()
        if not self._startup_done.wait(timeout):
            self.request_stop(force=True)
            raise WebRuntimeStartFailed(WebStartupReason.WEB_START_TIMEOUT)
        if not self._ready:
            self.request_stop(force=True)
            raise WebRuntimeStartFailed()

    def is_alive(self) -> bool:
        """Return whether the web thread is running."""
        return self._thread.is_alive()

    def hold_admission(self) -> None:
        """Return a fixed unavailable response while the supervisor holds admission."""
        self._admitting = False

    def admit(self) -> None:
        """Allow web requests once the supervisor has completed service startup."""
        self._admitting = True

    def request_stop(self, *, force: bool = False) -> None:
        """Wake the app and request exit, or also abort web requests on a forced stop."""
        self._stop_requested = True
        if force:
            self._force_requested = True
        loop = self._loop
        if loop is not None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(self._apply_stop)

    def wait_closed(self, *, timeout: float = _DRAIN_SECONDS) -> bool:
        """Wait up to the given budget for socket and thread cleanup."""
        if self._thread.ident is not None:
            self._thread.join(timeout)
        return not self.is_alive()

    async def _mark_ready(self) -> None:
        # Uvicorn calls this on its first loop tick after successful lifespan and bind.
        self._ready = True
        self._startup_done.set()
        _LOG.info("web_runtime_ready")

    async def _dispatch(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            scope["board.closing"] = self.closing
            await self._dispatch_lifespan(scope, receive, send)
            return
        if not self._admitting or self._stop_requested:
            await _UNAVAILABLE(scope, receive, send)
            return
        try:
            await self._app(scope, receive, send)
        except Exception as error:
            if type(error) is AttachmentSendDeadline:
                raise
            # Let uvicorn finish or abort the response without logging app exception text.
            raise _WebAppFailed() from None

    async def _dispatch_lifespan(self, scope: Scope, receive: Receive, send: Send) -> None:
        failed = False
        shutdown_complete = False

        async def report(message: Message) -> None:
            nonlocal failed, shutdown_complete
            if message["type"] == "lifespan.shutdown.complete":
                # Uvicorn otherwise exits and cancels the enclosing application cleanup.
                shutdown_complete = True
                return
            if message["type"] in {"lifespan.startup.failed", "lifespan.shutdown.failed"}:
                failed = True
                message = {"type": message["type"], "message": "web_lifespan_failed"}
            await send(message)

        try:
            await self._app(scope, receive, report)
        except (Exception, asyncio.CancelledError):
            # Starlette re-raises after a lifespan failure. Uvicorn already has the failure signal.
            if not failed:
                raise _WebAppFailed() from None
        else:
            if shutdown_complete and not failed:
                await send({"type": "lifespan.shutdown.complete"})

    def _run(self) -> None:
        try:
            with _runtime_logs(), asyncio.Runner(loop_factory=self._server.config.get_loop_factory()) as runner:
                runner.run(self._serve())
        except (OSError, SystemExit):
            # Uvicorn exits its serving thread on a failed lifespan startup.
            _LOG.warning("web_runtime_failed")
        except asyncio.CancelledError:
            pass
        finally:
            self._listener.close()
            self._startup_done.set()
            if self._ready:
                _LOG.info("web_runtime_stopped")

    async def _serve(self) -> None:
        self._serve_task = asyncio.current_task()
        self._loop = asyncio.get_running_loop()
        try:
            if self._stop_requested:
                self.closing.set()
                return
            await self._server.serve(sockets=[self._listener])
        finally:
            self._loop = None
            self._serve_task = None

    def _apply_stop(self) -> None:
        if not self.closing.is_set():
            self.closing.set()
            self._app.cancel_pending()
            self._server.should_exit = True
            asyncio.get_running_loop().call_later(_DRAIN_SECONDS, self._expire_drain)
        if self._force_requested:
            self._abort_requests()

    def _abort_requests(self) -> None:
        if not self._server.started:
            if self._serve_task is not None:
                self._serve_task.cancel()
            return
        # The pinned server only uses h11. Keep lifespan shutdown enabled on forced stop.
        for protocol in self._server.server_state.connections:
            cast(H11Protocol, protocol).transport.abort()
        for request in self._server.server_state.tasks:
            request.cancel()

    def _expire_drain(self) -> None:
        self._abort_requests()
        if self._serve_task is not None:
            self._serve_task.cancel()
