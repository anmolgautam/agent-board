"""Server lifecycle with isolated listeners and a controlled reminder runtime."""

import logging
from threading import Event, Thread

import pytest

from agent_board import server, store_wake
from agent_board.errors import BoardError, BoardRunning
from agent_board.paths import Paths
from waits import MUST_HAPPEN


class Runtime:
    def __init__(self, slow):
        self.slow = slow
        self.starts = 0
        self.stops = 0
        self.waiting = Event()
        self.release = Event()
        self.on_stop = lambda: None

    def start(self):
        self.starts += 1
        return True

    def stop(self):
        self.stops += 1
        self.on_stop()
        return not self.slow

    def wait_closed(self):
        self.waiting.set()
        if not self.release.wait(MUST_HAPPEN):
            raise RuntimeError("test synchronization expired")


@pytest.mark.parametrize("slow", [False, True])
def test_runtime_lifetime_keeps_store_locked_until_callbacks_drain(tmp_path, monkeypatch, slow):
    runtime = Runtime(slow)
    monkeypatch.setattr(server, "_make_runtime", lambda *_: runtime, raising=False)
    paths, path = Paths(), tmp_path / "test.db"
    board = server.create_server(path, port=0)

    def check_close_order():
        assert not paths.socket.exists() and board.socket.fileno() == -1
        assert board.store._db.execute("SELECT 1").fetchone()[0] == 1
        with pytest.raises(BoardRunning), paths.server_lock(path):
            pass

    runtime.on_stop = check_close_order
    ready = Event()
    thread = Thread(target=board.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
    thread.start()
    try:
        assert ready.wait(MUST_HAPPEN)
        assert runtime.starts == 1
    finally:
        if ready.is_set():
            board.shutdown()
        thread.join(5)
        board.server_close()
    assert runtime.stops == 1 and not paths.socket.exists() and board.socket.fileno() == -1
    board.server_close()
    assert runtime.stops == 1
    if slow:
        try:
            assert runtime.waiting.wait(MUST_HAPPEN)
            assert board.store._db.execute("SELECT 1").fetchone()[0] == 1
            with pytest.raises(BoardRunning), paths.server_lock(path):
                pass
        finally:
            runtime.release.set()
            board._drain.join(5)
        assert not board._drain.is_alive()
    with paths.server_lock(path):
        pass


def test_close_without_serving_never_starts_scheduler(tmp_path, monkeypatch):
    runtime = Runtime(False)
    monkeypatch.setattr(server, "_make_runtime", lambda *_: runtime, raising=False)
    with server.create_server(tmp_path / "test.db", port=0):
        assert runtime.starts == 0
    assert runtime.starts == 0


def test_failed_runtime_start_does_not_announce_listener_ready(tmp_path, monkeypatch):
    runtime = Runtime(False)
    monkeypatch.setattr(runtime, "start", lambda: False)
    monkeypatch.setattr(server, "_make_runtime", lambda *_: runtime)
    monkeypatch.setattr(server.HTTPServer, "serve_forever", lambda *_: None)
    ready = Event()
    with server.create_server(tmp_path / "test.db", port=0) as board:
        with pytest.raises(BoardError, match="Pickup runtime could not start") as refused:
            board.serve_forever(poll_interval=0.01, on_ready=ready.set)
    assert refused.value.code == "pickup_runtime_start_failed"
    assert not ready.is_set()


def test_serve_enables_pickup_runtime_metadata_logging(tmp_path, monkeypatch, caplog):
    runtime = Runtime(False)
    monkeypatch.setattr(runtime, "start", lambda: False)
    monkeypatch.setattr(server, "_make_runtime", lambda *_: runtime)
    logger = logging.getLogger("agent_board.pickup_runtime")

    with caplog.at_level(logging.WARNING, logger=logger.name):
        with pytest.raises(BoardError, match="Pickup runtime could not start"):
            server.serve(tmp_path / "test.db", port=0)
        assert logger.isEnabledFor(logging.INFO)


def test_resume_retires_verified_wake_binding_in_same_transaction(board):
    store = board.store
    session = store.join("window", "codex", channels=["#ctx-fix"])
    with store._write() as now:
        store_wake.enable(store._db, session.name, session.handle, "11111111-2222-3333-4444-555555555555", now)
        store._db.execute("UPDATE wake_targets SET state='verified', approved_by='ctx-lead' WHERE agent='window'")
    store.resume(session, "codex")
    assert store._db.execute("SELECT state FROM wake_targets WHERE agent='window'").fetchone()[0] == "stale"
