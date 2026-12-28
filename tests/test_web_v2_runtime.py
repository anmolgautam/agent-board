"""Exercise the S0 ASGI runtime with a disposable loopback listener."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from http.client import HTTPConnection
import logging
import signal
import socket
from threading import Event, current_thread, main_thread
from time import monotonic

import pytest

from agent_board.web_runtime import WebRuntime, WebRuntimeStartFailed, create_health_app
from waits import MUST_HAPPEN


def _prebound(*, listen=False):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    if listen:
        listener.listen()
    return listener, listener.getsockname()[1]


def _get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path)
        return conn, conn.getresponse()
    except (OSError, TimeoutError):
        conn.close()
        raise


def test_runtime_serves_only_health_with_pinned_config(monkeypatch):
    from uvicorn import Config
    from uvicorn.protocols.http.h11_impl import H11Protocol

    configured_loops = []
    real_loop_factory = Config.get_loop_factory

    def record_loop_factory(config):
        configured_loops.append(config.loop)
        return real_loop_factory(config)

    monkeypatch.setattr(Config, "get_loop_factory", record_loop_factory)
    monkeypatch.setenv("WEB_CONCURRENCY", "8")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    old_sigint = signal.getsignal(signal.SIGINT)
    old_sigterm = signal.getsignal(signal.SIGTERM)
    try:
        runtime.start()
        assert runtime.is_alive()
        assert configured_loops == ["asyncio"]
        assert signal.getsignal(signal.SIGINT) is old_sigint
        assert signal.getsignal(signal.SIGTERM) is old_sigterm
        config = runtime._server.config
        assert (config.loop, config.ws, config.lifespan) == ("asyncio", "none", "on")
        assert issubclass(config.http, H11Protocol)
        assert config.http_protocol_class is config.http
        assert config.workers == 1
        assert not (config.proxy_headers or config.server_header or config.date_header or config.access_log or config.reload)
        assert config.log_config is None
        assert config.limit_concurrency == 80
        assert config.timeout_keep_alive == 5
        assert config.timeout_graceful_shutdown == 3
        assert config.h11_max_incomplete_event_size == 64 * 1024
        with ExitStack() as requests:
            conn, health = _get(port, "/health")
            requests.callback(conn.close)
            assert health.status == 200
            assert health.getheader("Server") is None
            assert health.getheader("Date") is None
            assert health.read() == b'{"status":"ok"}'
            for path in ("/", "/docs", "/openapi.json", "/redoc"):
                conn, absent = _get(port, path)
                requests.callback(conn.close)
                assert absent.status == 404
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()
    assert listener.fileno() == -1


def test_start_waits_for_lifespan_and_accepts_queued_health_only_after_it_is_ready():
    starting = Event()
    release = Event()
    stopped = Event()

    @asynccontextmanager
    async def lifespan(app):
        assert current_thread() is not main_thread()
        starting.set()
        await asyncio.to_thread(release.wait, MUST_HAPPEN)
        yield
        assert runtime.closing.is_set()
        stopped.set()

    listener, port = _prebound(listen=True)
    runtime = WebRuntime(listener, create_health_app(lifespan=lifespan))
    try:
        with ThreadPoolExecutor(max_workers=1) as executor, socket.create_connection(("127.0.0.1", port), timeout=1) as conn:
            readiness = executor.submit(runtime.start)
            try:
                assert starting.wait(MUST_HAPPEN)
                assert not readiness.done()
                conn.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                conn.settimeout(0.05)
                with pytest.raises(TimeoutError):
                    conn.recv(1)
            finally:
                release.set()
            readiness.result(timeout=MUST_HAPPEN)
            conn.settimeout(1)
            assert conn.recv(1024).startswith(b"HTTP/1.1 200 OK\r\n")
    finally:
        runtime.request_stop()
        assert runtime.wait_closed()
    assert stopped.is_set()


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_start_failure_closes_prebound_listener(failure, caplog):
    @asynccontextmanager
    async def lifespan(app):
        if failure == "error":
            raise RuntimeError("injected lifespan failure")
        await asyncio.Event().wait()
        yield

    listener, _ = _prebound()
    runtime = WebRuntime(listener, create_health_app(lifespan=lifespan))
    with pytest.raises(WebRuntimeStartFailed, match="web_runtime_start_failed"):
        runtime.start(timeout=0.25)
    assert runtime.wait_closed(timeout=1)
    assert listener.fileno() == -1
    assert "injected lifespan failure" not in caplog.text


def test_supervisor_can_hold_admission_until_the_service_is_ready():
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    runtime.hold_admission()
    runtime.start()
    try:
        for expected in (503, 200, 503):
            conn, health = _get(port, "/health")
            with health:
                try:
                    assert health.status == expected
                    if expected == 503:
                        _assert_denial_headers(health)
                finally:
                    conn.close()
            if expected == 503:
                runtime.admit()
            else:
                runtime.hold_admission()
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


@pytest.mark.parametrize("app_error", [ValueError, ConnectionAbortedError])
def test_web_error_log_omits_app_exception_text(caplog, app_error):
    listener, port = _prebound()
    app = create_health_app()
    runtime = WebRuntime(listener, app)

    @app.get("/probe")
    async def probe():
        asyncio.get_running_loop().call_exception_handler({
            "message": "injected loop failure",
            "exception": RuntimeError("injected loop exception"),
        })
        raise app_error("injected request failure")

    runtime.start()
    try:
        conn, response = _get(port, "/probe")
        with response:
            conn.close()
            assert response.status == 500
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()
    assert "injected request failure" not in caplog.text
    assert "injected loop" not in caplog.text
    assert "web_loop_failed count=1" in caplog.text
    assert "Traceback" not in caplog.text
    assert str(__file__) not in caplog.text
    assert "web_app_failed count=1" in caplog.text


def test_idle_fastapi_sse_disconnects_and_shutdown_wakes_four_streams():
    from fastapi.sse import EventSourceResponse, ServerSentEvent

    app = create_health_app()
    listener, port = _prebound()
    runtime = WebRuntime(listener, app)
    streams = {i: Event() for i in range(5)}

    @app.get("/probe/{index}", response_class=EventSourceResponse)
    async def probe(index: int):
        try:
            yield ServerSentEvent(raw_data="ready")
            await runtime.closing.wait()
        finally:
            streams[index].set()

    runtime.start()
    try:
        with ExitStack() as requests:
            for index in streams:
                conn, response = _get(port, f"/probe/{index}")
                requests.callback(conn.close)
                requests.callback(response.close)
                assert response.status == 200
                assert response.getheader("Content-Type").startswith("text/event-stream")
                assert response.read(len(b"data: ready\n\n")) == b"data: ready\n\n"
            conn.close()
            response.close()
            assert streams[4].wait(MUST_HAPPEN)
            assert not any(streams[i].is_set() for i in range(4))
            runtime.request_stop()
            assert runtime.wait_closed(timeout=1)
            assert all(ended.is_set() for ended in streams.values())
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


@pytest.mark.parametrize("stop", ["deadline", "graceful", "force"])
def test_sse_stalled_send_is_cancelled_without_blocking_other_requests(monkeypatch, stop):
    from fastapi.sse import EventSourceResponse, ServerSentEvent
    from uvicorn.protocols.http.h11_impl import RequestResponseCycle

    stalled = Event()
    cancelled = Event()
    ended = Event()
    lifespan_ended = Event()
    real_send = RequestResponseCycle.send

    async def stalled_send(cycle, message):
        if cycle.scope["path"] == "/probe" and message["type"] == "http.response.body" and message.get("more_body"):
            stalled.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        await real_send(cycle, message)

    @asynccontextmanager
    async def lifespan(app):
        yield
        lifespan_ended.set()

    monkeypatch.setattr(RequestResponseCycle, "send", stalled_send)
    app = create_health_app(lifespan=lifespan)
    listener, port = _prebound()
    runtime = WebRuntime(listener, app)

    @app.get("/probe", response_class=EventSourceResponse)
    async def probe():
        try:
            yield ServerSentEvent(raw_data="stalled")
            await asyncio.Event().wait()
        finally:
            ended.set()

    runtime.start()
    try:
        with ExitStack() as requests:
            conn, response = _get(port, "/probe")
            requests.callback(conn.close)
            requests.callback(response.close)
            began = monotonic()
            assert stalled.wait(MUST_HAPPEN)
            conn, health = _get(port, "/health")
            requests.callback(conn.close)
            assert health.status == 200
            if stop != "deadline":
                runtime.request_stop(force=stop == "force")
                assert cancelled.wait(1)
                assert monotonic() - began < 1
                assert runtime.wait_closed(timeout=1)
                assert lifespan_ended.is_set()
            else:
                assert cancelled.wait(2.5)
                assert 1.8 <= monotonic() - began < 2.5
            assert ended.wait(MUST_HAPPEN)
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


def test_forced_stop_interrupts_an_existing_http_drain_and_runs_lifespan():
    from starlette.responses import StreamingResponse

    closing = Event()
    request_ended = Event()
    lifespan_ended = Event()

    @asynccontextmanager
    async def lifespan(app):
        yield
        assert request_ended.is_set()
        lifespan_ended.set()

    app = create_health_app(lifespan=lifespan)
    listener, port = _prebound()
    runtime = WebRuntime(listener, app)

    @app.get("/probe")
    async def probe():
        async def chunks():
            try:
                yield b"ready"
                await runtime.closing.wait()
                closing.set()
                await asyncio.Event().wait()
            finally:
                request_ended.set()

        return StreamingResponse(chunks())

    runtime.start()
    try:
        with ExitStack() as requests:
            conn, response = _get(port, "/probe")
            requests.callback(conn.close)
            requests.callback(response.close)
            assert response.read(5) == b"ready"
            runtime.request_stop()
            assert closing.wait(MUST_HAPPEN)
            assert runtime.is_alive()
            assert not request_ended.is_set()
            runtime.request_stop(force=True)
            assert runtime.wait_closed(timeout=1)
            assert request_ended.is_set()
            assert lifespan_ended.is_set()
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


def test_fastapi_telemetry_does_not_touch_configured_providers(monkeypatch):
    from fastapi.telemetry import _asgi, _runtime

    providers = []

    def configured_provider():
        providers.append("provider accessed")
        return object()

    configured = []
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setattr(_asgi.trace, "get_tracer_provider", configured_provider)
    monkeypatch.setattr(_asgi.metrics, "get_meter_provider", configured_provider)
    monkeypatch.setattr(_asgi, "get_logger_provider", configured_provider)

    configure = _runtime._configure_from_environment

    def record_auto_configuration(config):
        if config["auto_configure"]:
            configured.append("auto-configure enabled")
        configure(config)

    monkeypatch.setattr(_runtime, "_configure_from_environment", record_auto_configuration)
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    runtime.start()
    try:
        conn, response = _get(port, "/health?code=telemetry-sentinel")
        with response:
            conn.close()
            assert response.status == 200
    finally:
        runtime.request_stop()
        assert runtime.wait_closed()
    assert providers == []
    assert configured == []


def test_runtime_aggregates_refusal_logs_and_leaves_other_uvicorn_threads_alone(caplog):
    caplog.set_level(logging.INFO)
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    runtime._server.config.limit_concurrency = 1
    runtime.start()
    try:
        logging.getLogger("uvicorn.error").warning("external uvicorn warning")
        for _ in range(20):
            conn, response = _get(port, "/health?code=log-sentinel")
            with response:
                conn.close()
                assert response.status == 503
    finally:
        runtime.request_stop()
        assert runtime.wait_closed()

    assert "external uvicorn warning" in caplog.text
    assert "log-sentinel" not in caplog.text
    assert "Exceeded concurrency limit" not in caplog.text
    refusals = [record.getMessage() for record in caplog.records if "web_request_refused" in record.getMessage()]
    assert refusals == ["web_request_refused count=1", "web_request_refused count=19"]
    assert "web_runtime_ready" in caplog.text
    assert "web_runtime_stopped" in caplog.text


def test_protocol_rejects_connections_before_recording_them_and_reuses_slots(monkeypatch):
    from unittest.mock import Mock

    from agent_board import web_runtime

    monkeypatch.setattr(web_runtime, "_MAX_TCP_CONNECTIONS", 3, raising=False)
    listener, _ = _prebound()
    with listener, asyncio.Runner() as runner:
        loop = runner.get_loop()
        server = WebRuntime(listener)._server
        server.config.load()

        def connect():
            protocol = server.config.http_protocol_class(server.config, server.server_state, {}, _loop=loop)
            transport = Mock(spec=asyncio.Transport)
            transport.get_extra_info.return_value = None
            protocol.connection_made(transport)
            return protocol, transport

        admitted = [connect() for _ in range(3)]
        for _ in range(301):
            rejected, transport = connect()
            transport.abort.assert_called_once_with()
            rejected.connection_lost(None)
            assert len(server.server_state.connections) == 3

        for _, transport in admitted:
            transport.abort.assert_not_called()
        admitted.pop()[0].connection_lost(None)
        admitted.append(connect())
        assert len(server.server_state.connections) == 3
        admitted[-1][1].abort.assert_not_called()
        for protocol, _ in admitted:
            protocol.connection_lost(None)


@pytest.mark.parametrize("stage", ["idle", "first_headers", "reused_headers"])
def test_socket_closes_when_complete_headers_miss_the_deadline(monkeypatch, stage):
    from agent_board import web_runtime

    monkeypatch.setattr(web_runtime, "_REQUEST_HEADER_SECONDS", 0.15, raising=False)
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    runtime.start()
    try:
        with ExitStack() as requests:
            if stage == "reused_headers":
                conn, health = _get(port, "/health")
                requests.callback(conn.close)
                requests.callback(health.close)
                assert health.read() == b'{"status":"ok"}'
                tcp = conn.sock
                assert tcp is not None
            else:
                tcp = requests.enter_context(socket.create_connection(("127.0.0.1", port), timeout=1))
            tcp.settimeout(1)
            if stage != "idle":
                tcp.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n")
            assert tcp.recv(1) == b""
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


@pytest.mark.parametrize("size, status", [(128, 200), (129, 400)])
def test_exact_wire_header_bound_applies_to_complete_headers(monkeypatch, size, status):
    from agent_board import web_runtime

    monkeypatch.setattr(web_runtime, "_MAX_HEADER_BYTES", 128, raising=False)
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    runtime.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as tcp:
            head = b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nX-Probe: "
            tcp.sendall(head + b"a" * (size - len(head) - 4) + b"\r\n\r\n")
            assert tcp.recv(1024).startswith(f"HTTP/1.1 {status} ".encode())
    finally:
        runtime.request_stop(force=True)
        assert runtime.wait_closed()


def test_nonstream_send_has_a_deadline(monkeypatch):
    from agent_board import web_runtime

    monkeypatch.setattr(web_runtime, "_HTTP_SEND_SECONDS", 0.02, raising=False)

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def stalled(message):
        await asyncio.sleep(0.2)

    async def exercise():
        wrapped = web_runtime._BoundedStreamSends(app)
        with pytest.raises(TimeoutError):
            await wrapped({"type": "http"}, None, stalled)

    asyncio.run(exercise())


def _assert_denial_headers(response):
    assert response.getheader("X-Content-Type-Options") == "nosniff"
    assert response.getheader("Referrer-Policy") == "no-referrer"
    assert response.getheader("Cache-Control") == "no-store"
    assert "default-src 'none'" in response.getheader("Content-Security-Policy")


def test_parser_error_preserves_legacy_json():
    listener, port = _prebound()
    runtime = WebRuntime(listener)
    try:
        runtime.start()
        client = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            client.putrequest("GET", "/", skip_host=True)
            client.endheaders()
            response = client.getresponse()
            assert response.status == 400
            _assert_denial_headers(response)
            assert response.headers.get_content_type() == "application/json"
            assert response.read() == b'{"error":"invalid_input"}'
        finally:
            client.close()
    finally:
        runtime.request_stop()
        assert runtime.wait_closed()


def test_legacy_lane_bounds_execution_and_queue(monkeypatch):
    from agent_board.web_workers import LegacyWorkers
    from agent_board.errors import Busy

    async def exercise():
        lane = LegacyWorkers()
        started = [Event(), Event()]
        release = Event()

        def work(i):
            started[i].set()
            assert release.wait(MUST_HAPPEN)
            return i

        tasks = [asyncio.create_task(lane.run(lambda i=i: work(i))) for i in range(2)]
        try:
            for event in started:
                assert await asyncio.to_thread(event.wait, MUST_HAPPEN)
            queued = [asyncio.create_task(lane.run(lambda: "ran")) for _ in range(4)]
            await asyncio.sleep(0)
            with pytest.raises(Busy):
                await lane.run(lambda: "overflow")
            results = await asyncio.gather(*queued, return_exceptions=True)
            assert all(isinstance(result, Busy) for result in results)
            release.set()
            assert await asyncio.gather(*tasks) == [0, 1]
            assert await lane.run(lambda: "reused") == "reused"
        finally:
            release.set()
            lane.close()
            lane.wait_closed()

    monkeypatch.setattr("agent_board.web_workers._RESULT_SECONDS", 3.0)
    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [True, False])
def test_legacy_lane_retains_worker_after_caller_leaves(monkeypatch, cancel):
    from agent_board.errors import Busy
    from agent_board.web_workers import LegacyWorkers

    monkeypatch.setattr("agent_board.web_workers._RESULT_SECONDS", 2 if cancel else 0.05)

    async def exercise():
        lane = LegacyWorkers()
        started, release = Event(), Event()

        def blocking():
            started.set()
            assert release.wait(MUST_HAPPEN)

        task = asyncio.create_task(lane.run(blocking))
        try:
            assert await asyncio.to_thread(started.wait, MUST_HAPPEN)
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else Busy):
                await task
            assert not lane.close()
            with pytest.raises(Busy):
                await lane.run(lambda: "unexpected")
        finally:
            release.set()
            lane.wait_closed()
        assert lane.close()

    asyncio.run(exercise())
