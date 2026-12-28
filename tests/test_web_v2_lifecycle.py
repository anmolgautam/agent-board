"""S0 supervisor integration with disposable sockets and state."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from http.client import HTTPConnection
from pathlib import Path
import selectors
import signal
import socket
import sqlite3
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep

import pytest

from agent_board import cli_lifecycle, server, store, store_wake, store_wake_delivery
from agent_board.auth import Unauthorized
from agent_board.client import Client, Unreachable
from agent_board.errors import BoardError, BoardRunning
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.wake_codex import HandshakeJob, WakeResult
from waits import MUST_HAPPEN


@pytest.fixture
def asgi_paths(monkeypatch):
    _web_factory(monkeypatch)
    paths = Paths()
    paths.prepare_home()
    return paths


def _web_factory(monkeypatch, *, lifespan=None, with_streams=False):
    from fastapi.sse import EventSourceResponse, ServerSentEvent

    from agent_board.web_runtime import WebRuntime, create_health_app

    def make_web(service):
        listener = service.socket
        app = create_health_app(lifespan=lifespan)
        runtime = WebRuntime(listener, app)
        if with_streams:
            @app.get("/fixture-stream", response_class=EventSourceResponse)
            async def stream():
                yield ServerSentEvent(raw_data="ready")
                await runtime.closing.wait()

        return runtime

    monkeypatch.setattr(server, "_make_web", make_web)


def _wait_for(predicate, timeout=MUST_HAPPEN):
    deadline = monotonic() + timeout
    while not predicate():
        if monotonic() >= deadline:
            pytest.fail("condition did not become true within the test deadline")
        sleep(0.01)


def _http(stack, port, url, *, status=200):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    stack.callback(client.close)
    client.request("GET", url)
    response = stack.enter_context(client.getresponse())
    assert response.status == status
    return response


def test_tcp_bind_failure_releases_service_lock(asgi_paths):
    paths = asgi_paths
    with socket.create_server(("127.0.0.1", 0)) as occupied:
        with pytest.raises(OSError):
            server.create_server(paths.db, port=occupied.getsockname()[1])
    assert not paths.socket.exists()
    with paths.server_lock(paths.db):
        pass


def test_lifespan_failure_unlinks_unix_and_releases_tcp_and_store(asgi_paths, monkeypatch):
    @asynccontextmanager
    async def broken(_app):
        raise RuntimeError("fixture lifespan failure")
        yield

    _web_factory(monkeypatch, lifespan=broken)
    paths = asgi_paths
    ready = Event()
    with pytest.raises(BoardError) as failed, server.create_server(paths.db, port=0) as board:
        port = board.port
        board.serve_forever(on_ready=ready.set)

    assert failed.value.code == "web_runtime_start_failed"
    assert not ready.is_set()
    assert not paths.socket.exists()
    with pytest.raises(sqlite3.ProgrammingError):
        board.store._db.execute("SELECT 1")
    with paths.server_lock(paths.db), socket.create_server(("127.0.0.1", port)):
        pass


def test_slow_migration_outlives_cli_probe_and_unix_waits_for_web_and_worker(asgi_paths, monkeypatch):
    paths = asgi_paths
    migrating, release_migration = Event(), Event()
    starting_web, release_web = Event(), Event()
    starting_worker, release_worker = Event(), Event()
    ready = Event()

    initialize = store.initialize

    def slow_migration(*args):
        migrating.set()
        assert release_migration.wait(MUST_HAPPEN)
        return initialize(*args)

    @asynccontextmanager
    async def lifespan(_app):
        starting_web.set()
        assert await asyncio.to_thread(release_web.wait, MUST_HAPPEN)
        yield

    class StartingWorker(PickupRuntime):
        def start(self):
            starting_worker.set()
            assert release_worker.wait(MUST_HAPPEN)
            return super().start()

    servers = []
    create = server.create_server

    def open_server(*args, **kwargs):
        board = create(*args, **kwargs)
        servers.append(board)
        return board

    monkeypatch.setattr(store, "initialize", slow_migration)
    monkeypatch.setattr(server, "create_server", open_server)
    monkeypatch.setattr(server, "_make_runtime", StartingWorker)
    _web_factory(monkeypatch, lifespan=lifespan)

    with ThreadPoolExecutor(max_workers=1) as executor:
        serving = executor.submit(server.serve, paths.db, port=0, on_ready=ready.set)

        class Child:
            def poll(self):
                return None if not serving.done() else 1

        monkeypatch.setattr(cli_lifecycle, "_spawn", lambda *_: Child())
        try:
            assert migrating.wait(MUST_HAPPEN)
            assert not paths.socket.exists()
            with pytest.raises(BoardRunning):
                create(paths.db, port=0)
            with pytest.raises(Unreachable):
                cli_lifecycle.start(paths)
            assert not serving.done()
            assert not ready.is_set()

            release_migration.set()
            assert starting_web.wait(MUST_HAPPEN)
            assert paths.socket.is_socket()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as queued:
                queued.settimeout(0.1)
                queued.connect(str(paths.socket))
                queued.sendall(b"GET /whoami HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with pytest.raises(TimeoutError):
                    queued.recv(4096)
                assert not ready.is_set()
                release_web.set()
                assert starting_worker.wait(MUST_HAPPEN)
                with ExitStack() as connections:
                    _http(connections, servers[0].port, "/health", status=503).read()
                with pytest.raises(TimeoutError):
                    queued.recv(4096)
                assert not ready.is_set()
                release_worker.set()
                assert ready.wait(MUST_HAPPEN)
                queued.settimeout(5)
                with queued.makefile("rb") as reply:
                    assert reply.readline().startswith(b"HTTP/1.0 401")

            with ExitStack() as connections:
                assert _http(connections, servers[0].port, "/health").read() == b'{"status":"ok"}'

            # The retry observes the same service via the established Unix probe.
            monkeypatch.setattr(cli_lifecycle, "_spawn", lambda *_: pytest.fail("unexpected second spawn"))
            cli_lifecycle.start(paths)
            with pytest.raises(Unauthorized):
                Client(paths.socket).request("GET", "/whoami")
        finally:
            release_migration.set()
            release_web.set()
            release_worker.set()
            if servers or ready.wait(MUST_HAPPEN):
                servers[0].request_stop()
            serving.result(timeout=MUST_HAPPEN)


def test_pickup_start_failure_does_not_report_ready(asgi_paths, monkeypatch):
    paths = asgi_paths
    ready = Event()
    monkeypatch.setattr(PickupRuntime, "start", lambda _: False)

    with pytest.raises(BoardError) as failed:
        server.serve(paths.db, port=0, on_ready=ready.set)

    assert failed.value.code == "pickup_runtime_start_failed"
    assert not ready.is_set() and not paths.socket.exists()
    with paths.server_lock(paths.db):
        pass


def _prepare_wake(store):
    lead = store.join("test-lead", "claude")
    member = store.join("test-member", "codex")
    store.lead_take(lead.name, "general")
    with store._write() as now:
        store._db.execute("INSERT INTO board_control(singleton, channel) VALUES (1, 'general')")
        assert store_wake.enable(
            store._db, member.name, member.handle, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", now,
        ) == "pending"
        store_wake.approve(store._db, lead.name, member.name, now)
    return lead, member


def test_down_replies_and_releases_four_streams_and_unix_wait_before_wake_drain(asgi_paths, monkeypatch):
    from agent_board.web_runtime import WebRuntime

    order = []
    original_start = Thread.start
    original_admit = WebRuntime.admit
    original_send = server._Handler._send

    def start(thread):
        if thread.name == "board-unix":
            order.append("unix")
        original_start(thread)

    def admit(runtime):
        original_admit(runtime)
        order.append("web")

    def send(handler, status, payload=None, **headers):
        original_send(handler, status, payload, **headers)
        if handler.path == "/down":
            order.append("late reply" if handler.board._stop.is_set() else "reply")

    monkeypatch.setattr(Thread, "start", start)
    monkeypatch.setattr(WebRuntime, "admit", admit)
    monkeypatch.setattr(server._Handler, "_send", send)
    paths = asgi_paths
    ready, entered, release = Event(), Event(), Event()

    def run(job, *, timeout):
        assert isinstance(job, HandshakeJob)
        assert timeout == 15
        entered.set()
        assert release.wait(timeout)
        return WakeResult("sent", "zero", 0.01)

    def runtime(*args):
        return PickupRuntime(*args, runner=run, version_probe=lambda *_: "supported")

    monkeypatch.setattr(server, "_make_runtime", runtime)
    _web_factory(monkeypatch, with_streams=True)

    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=2) as executor:
        lead, member = _prepare_wake(board.store)

        def serve():
            with board:
                board.serve_forever(poll_interval=0.01, on_ready=ready.set)

        serving = executor.submit(serve)
        try:
            assert ready.wait(MUST_HAPPEN)
            with board.store._write() as now:
                reservation = store_wake_delivery.prepare_handshake(board.store._db, member.name, now)
            assert reservation is not None
            assert board.pickup_runtime.enqueue_handshake(reservation)
            assert entered.wait(MUST_HAPPEN)

            def unix_wait_is_blocked():
                with board._changed:
                    ticket = board._waits.get(member.name)
                    return ticket is not None and ticket.blocked_since is not None

            with ExitStack() as connections:
                streams = [_http(connections, board.port, "/fixture-stream") for _ in range(4)]
                for stream in streams:
                    assert stream.readline() == b"data: ready\n"
                    assert stream.readline() == b"\n"

                wait = executor.submit(
                    Client(paths.socket, member).request, "GET", "/wait", timeout=30, type="task.create",
                )
                _wait_for(unix_wait_is_blocked)

                started = monotonic()
                assert cli_lifecycle.down(paths, None, owner=Client(paths.socket, lead)) == {"stopped": True}
                assert not paths.socket.exists()
                assert wait.result(timeout=1) == {"timeout": True}
                for stream in streams:
                    assert stream.read() == b""
                assert monotonic() - started < 1

            # Returning from the serving context may defer the live worker's final settlement.
            serving.result(timeout=MUST_HAPPEN)
            attempt = board.store._db.execute("SELECT state FROM wake_attempts WHERE stage='H'").fetchone()
            assert attempt[0] == "dispatching"
            with pytest.raises(BoardRunning):
                server.create_server(paths.db, port=0)
        finally:
            release.set()
            if not serving.done() and ready.is_set():
                board.request_stop()
            serving.result(timeout=MUST_HAPPEN)
            if board._drain is not None:
                board._drain.join(timeout=MUST_HAPPEN)
                assert not board._drain.is_alive()

    with paths.server_lock(paths.db), ExitStack() as resources:
        connection = sqlite3.connect(paths.db)
        resources.callback(connection.close)
        assert connection.execute("SELECT state FROM wake_attempts WHERE stage='H'").fetchone()[0] == "sent"
    assert order == ["web", "unix", "reply"]


def test_asgi_and_unix_admission_are_independent(asgi_paths, monkeypatch):
    monkeypatch.setenv("BOARD_MAX_REQUESTS", "2")
    paths = asgi_paths
    ready = Event()
    _web_factory(monkeypatch, with_streams=True)
    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as executor:
        serving = executor.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            with ExitStack() as web_connections:
                # uvicorn counts the probe's own connection toward its cap of 80.
                for _ in range(79):
                    stream = _http(web_connections, board.port, "/fixture-stream")
                    assert stream.readline() == b"data: ready\n"
                _http(web_connections, board.port, "/health", status=503).read()
                with pytest.raises(Unauthorized):
                    Client(paths.socket).request("GET", "/whoami")

            with ExitStack() as unix_connections:
                clients = []
                # The third connection observes the first refusal at this configured cap.
                for _ in range(3):
                    connection = unix_connections.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                    connection.settimeout(3)
                    connection.connect(str(paths.socket))
                    clients.append(connection)
                with clients[-1].makefile("rb") as reply:
                    assert reply.readline().startswith(b"HTTP/1.0 503")
                with ExitStack() as web_connections:
                    _http(web_connections, board.port, "/health").read()
        finally:
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)


_FORCE_SIGNAL_SERVICE = """
import asyncio

from fastapi.responses import StreamingResponse

from agent_board import server
from agent_board.paths import Paths
from agent_board.web_runtime import WebRuntime, create_health_app

port = None

def make_web(service):
    listener = service.socket
    global port
    port = listener.getsockname()[1]
    app = create_health_app()

    @app.get("/held-response")
    async def held_response():
        async def chunks():
            yield b"held\\n"
            await asyncio.Event().wait()
        return StreamingResponse(chunks())

    return WebRuntime(listener, app)

server._make_tcp = server._AsgiServer
server._make_web = make_web
server.serve(Paths().db, port=0, on_ready=lambda: print(port, flush=True))
"""


def test_second_signal_forces_remaining_web_connections_closed(asgi_paths, tmp_path):
    paths = asgi_paths
    source = str(Path(server.__file__).resolve().parents[1])
    # Pass only the isolated test paths and the implementation under test to the child.
    env = {"BOARD_HOME": str(paths.home), "BOARD_STATE": str(paths.state), "PYTHONPATH": source}
    log = tmp_path / "child.log"
    with log.open("wb") as stderr, subprocess.Popen(
        [sys.executable, "-P", "-c", _FORCE_SIGNAL_SERVICE],
        env=env, stdout=subprocess.PIPE, stderr=stderr,
    ) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=MUST_HAPPEN), log.read_text()
                announcement = child.stdout.readline()
                assert announcement, log.read_text()
                port = int(announcement)
            with ExitStack() as connections:
                response = _http(connections, port, "/held-response")
                assert response.readline() == b"held\n"

                child.send_signal(signal.SIGINT)
                _wait_for(lambda: not paths.socket.exists(), timeout=2)
                assert child.poll() is None
                child.send_signal(signal.SIGTERM)
                assert child.wait(timeout=1) == 0
            with paths.server_lock(paths.db), socket.create_server(("127.0.0.1", port)):
                pass
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=MUST_HAPPEN)


def test_unix_handler_retains_store_after_listener_unlink(monkeypatch):
    """An accepted request may still be recording presence after sending its reply."""
    handling, release, finished = Event(), Event(), Event()
    paths = Paths()
    paths.prepare_home()

    def late_handler(handler):
        handling.set()
        assert release.wait(MUST_HAPPEN)
        assert handler.board.store._db.execute("SELECT 1").fetchone()[0] == 1
        finished.set()

    monkeypatch.setattr(server._Handler, "handle", late_handler)
    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()
        serving = pool.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(paths.socket))
                assert handling.wait(MUST_HAPPEN)
                board.shutdown()
                serving.result(timeout=MUST_HAPPEN)
                board.server_close()
                assert not paths.socket.exists()
                with pytest.raises(BoardRunning), paths.server_lock(paths.db):
                    pass
        finally:
            release.set()
            board.shutdown()
        assert finished.wait(MUST_HAPPEN)
        board._drain.join(timeout=MUST_HAPPEN)
        assert not board._drain.is_alive()
    with paths.server_lock(paths.db):
        pass


def test_idle_tcp_bound_preserves_unix_service(asgi_paths, monkeypatch):
    from agent_board import web_runtime

    monkeypatch.setattr(web_runtime, "_MAX_TCP_CONNECTIONS", 8, raising=False)
    with server.create_server(asgi_paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()
        serving = pool.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            with ExitStack() as connections:
                address = ("127.0.0.1", board.port)
                for _ in range(8):
                    connections.enter_context(socket.create_connection(address, timeout=1))
                extra = [connections.enter_context(socket.create_connection(address, timeout=1)) for _ in range(4)]
                for excess in extra:
                    try:
                        assert excess.recv(1) == b""
                    except ConnectionResetError:
                        pass
                with pytest.raises(Unauthorized):
                    Client(asgi_paths.socket).request("GET", "/whoami")
        finally:
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)


def test_worker_exit_after_readiness_is_distinct(asgi_paths):
    with server.create_server(asgi_paths.db, port=0) as board:
        def stop_web():
            board._web.request_stop()

        with pytest.raises(BoardError) as failed:
            board.serve_forever(poll_interval=0.01, on_ready=stop_web)
        assert failed.value.code == "web_runtime_stopped"
        assert not asgi_paths.socket.exists()


@pytest.mark.parametrize("adapter", ["_BoardServer", "_AsgiServer"])
def test_sigterm_cleans_listener(adapter):
    paths = Paths()
    paths.prepare_home()
    source = str(Path(server.__file__).resolve().parents[1])
    env = {"BOARD_HOME": str(paths.home), "BOARD_STATE": str(paths.state), "PYTHONPATH": source}
    script = (
        f"from agent_board import server; server._make_tcp=server.{adapter}; "
        "from agent_board.server import serve; from agent_board.paths import Paths; "
        "serve(Paths().db, port=0, on_ready=lambda: print('ready', flush=True))"
    )
    with subprocess.Popen([sys.executable, "-P", "-c", script], env=env, stdout=subprocess.PIPE) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=MUST_HAPPEN)
                assert child.stdout.readline() == b"ready\n"
            assert paths.socket.exists()
            child.send_signal(signal.SIGTERM)
            assert child.wait(timeout=MUST_HAPPEN) == 0
            assert not paths.socket.exists()
            with paths.server_lock(paths.db):
                pass
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=MUST_HAPPEN)


def test_default_listener_uses_asgi_adapter():
    paths = Paths()
    paths.prepare_home()
    with server.create_server(paths.db, port=0) as board:
        assert isinstance(board, server._AsgiServer)
        assert board.server_port == board.port


def test_slow_page_returns_busy_and_keeps_store_until_worker_finishes(monkeypatch):
    from agent_board import web

    paths = Paths()
    paths.prepare_home()
    started, release, finished = Event(), Event(), Event()
    monkeypatch.setattr("agent_board.web_workers._RESULT_SECONDS", 0.05)
    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as pool:
        def slow_page():
            started.set()
            assert release.wait(MUST_HAPPEN)
            assert board.store._db.execute("SELECT 1").fetchone()[0] == 1
            finished.set()
            return "late"

        monkeypatch.setattr(web, "login_required", slow_page)
        ready = Event()
        serving = pool.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            with ExitStack() as stack:
                response = _http(stack, board.port, "/login-required", status=503)
                assert response.getheader("Retry-After") == "2"
                assert response.read() == b'{"error":{"code":"busy","message":"Try again shortly."}}'
            assert started.is_set()
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)
            assert not paths.socket.exists()
            with pytest.raises(BoardRunning), paths.server_lock(paths.db):
                pass
        finally:
            release.set()
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)
            if board._drain is not None:
                board._drain.join(timeout=MUST_HAPPEN)
        assert finished.is_set()
    with paths.server_lock(paths.db):
        pass


def test_default_listener_enforces_policy_before_legacy_routes(monkeypatch):
    from agent_board import web

    paths = Paths()
    paths.prepare_home()
    rendered = Event()

    def page():
        rendered.set()
        return "ok"

    monkeypatch.setattr(web, "login_required", page)
    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()
        serving = pool.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            client = HTTPConnection("127.0.0.1", board.port, timeout=2)
            try:
                client.request("GET", "/login-required", headers={"Origin": "null"})
                response = client.getresponse()
                assert response.status == 403
                response.read()
                assert not rendered.is_set()
            finally:
                client.close()
        finally:
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)


def test_stdlib_fixture_uses_the_shared_owner_renderer(monkeypatch):
    from starlette.responses import HTMLResponse

    from agent_board import web_legacy

    paths = Paths()
    paths.prepare_home()
    monkeypatch.setattr(server, "_make_tcp", server._BoardServer)
    monkeypatch.setattr(web_legacy, "render_owner_page", lambda *_: HTMLResponse("shared page"), raising=False)
    with server.create_server(paths.db, port=0) as board, ThreadPoolExecutor(max_workers=1) as pool:
        ready = Event()
        serving = pool.submit(board.serve_forever, poll_interval=0.01, on_ready=ready.set)
        try:
            assert ready.wait(MUST_HAPPEN)
            with ExitStack() as stack:
                assert _http(stack, board.port, "/login-required").read() == b"shared page"
        finally:
            board.request_stop()
            serving.result(timeout=MUST_HAPPEN)
