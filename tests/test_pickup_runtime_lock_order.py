"""The wake scan checks listeners without holding the Store lock.

Global order: the board wait condition, then the Store lock, then the channel
registry. A scan that takes the wait condition while holding the Store lock can
deadlock against a parked wait, so the deadlock scenario runs in a spawned child.
"""

from collections.abc import Callable
from multiprocessing.connection import Connection
import os
from pathlib import Path
from threading import Event, Thread

import pytest

from _sqlite_procs import spawn_worker
from _wake_recovery import RecoveryBoard, wake_recovery as wake_recovery
from agent_board import store_actions
from agent_board import store_wake_budget
from agent_board import store_wake_dispatch as dispatch
from agent_board.auth import RequestAuth
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime, _Doorbells
from agent_board.server import _AsgiServer
from agent_board.store import Store

_LOCK_PROBE_SECONDS = 0.5
_BARRIER_SECONDS = 5.0
_JOIN_SECONDS = 3.0


def _due_reminder(board: RecoveryBoard) -> None:
    """Leave one due reminder for the bound window, as a long listen after a read does."""
    board.read_initial(3)
    board.clock.advance(120)


def _store_lock_free(store: Store) -> bool:
    """Report whether another thread can take the Store lock right now."""
    result: list[bool] = []

    def probe() -> None:
        acquired = store._lock.acquire(timeout=_LOCK_PROBE_SECONDS)
        if acquired:
            store._lock.release()
        result.append(acquired)

    helper = Thread(target=probe)
    helper.start()
    helper.join(_JOIN_SECONDS)
    return result == [True]


def _rewire(board: RecoveryBoard, listener: Callable[[str, str], bool]) -> _Doorbells:
    def send(job: dispatch.Dispatch, count: int, timeout: float) -> dispatch.Outcome:
        board.notices.append((board.clock.now(), job, count))
        return board.send_outcome

    board.doorbells = _Doorbells(board.store, store_actions.wake_duty_ids, store_actions.wake_duty_count,
                                 listener, lambda *_: True, send)
    return board.doorbells


def test_scan_checks_the_listener_without_holding_the_store_lock(wake_recovery: RecoveryBoard) -> None:
    _due_reminder(wake_recovery)
    lock_free: list[bool] = []

    def listener(agent: str, handle: str) -> bool:
        lock_free.append(_store_lock_free(wake_recovery.store))
        return False

    doorbells = _rewire(wake_recovery, listener)
    assert doorbells._scan() == [wake_recovery.key]
    assert lock_free == [True]


def test_scan_skips_a_listening_window_and_offers_it_once_it_stops(wake_recovery: RecoveryBoard) -> None:
    _due_reminder(wake_recovery)
    listening = [True]
    doorbells = _rewire(wake_recovery, lambda *_: listening[0])
    assert doorbells._scan() == []
    listening[0] = False
    assert doorbells._scan() == [wake_recovery.key]


def test_window_that_starts_listening_after_the_scan_gets_no_notice(wake_recovery: RecoveryBoard) -> None:
    _due_reminder(wake_recovery)
    listening = [False]
    doorbells = _rewire(wake_recovery, lambda *_: listening[0])
    sent = len(wake_recovery.notices)
    assert doorbells._scan() == [wake_recovery.key]
    listening[0] = True  # The listener appears between the scan's check and delivery.
    assert doorbells.deliver(wake_recovery.key) is False
    assert len(wake_recovery.notices) == sent


def test_scan_keeps_the_send_budget(wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    _due_reminder(wake_recovery)
    doorbells = _rewire(wake_recovery, lambda *_: False)
    monkeypatch.setattr(store_wake_budget, "available_at", lambda _db, _agent, now: now + 60)
    assert doorbells._scan() == []


def test_scan_keeps_the_ready_capacity(wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    _due_reminder(wake_recovery)
    forward = dispatch.BindingKey("forward-window", 1)
    doorbells = _rewire(wake_recovery, lambda *_: False)
    monkeypatch.setattr(dispatch, "READY_CAPACITY", 1)
    monkeypatch.setattr(dispatch, "due", lambda _db, _now: [forward])
    assert doorbells._scan() == [forward]


def _scan_against_parked_wait(pipe: Connection, folder: str) -> None:
    """Run a scan while a parked wait holds the board condition; report whether both finish."""
    root = Path(folder)
    os.environ["BOARD_HOME"] = str(root / "home")
    os.environ["BOARD_STATE"] = str(root / "state")
    board = RecoveryBoard(root / "board.db", "claude_channel")
    _due_reminder(board)
    auth = RequestAuth(board.store, board.store.bootstrap_owner())
    with _AsgiServer("127.0.0.1", 0, board.store, auth, clock=board.clock) as service:
        runtime = PickupRuntime(board.store, Paths(), service.notify_waiters, version_probe=lambda *_: "supported")
        runtime.configure_host_wake(service)
        host_doorbells = runtime._doorbells
        if host_doorbells is None:
            raise RuntimeError("host wake was not configured")
        real_live = host_doorbells._listener_live
        scan_in_listener = Event()
        waiter_holds_condition = Event()
        hooked: list[bool] = []

        def hooked_live(agent: str, handle: str) -> bool:
            hooked.append(True)
            scan_in_listener.set()
            waiter_holds_condition.wait(_BARRIER_SECONDS)
            return real_live(agent, handle)

        def disconnected() -> bool:
            # Runs with the board wait condition held, just before the wait takes the Store lock.
            waiter_holds_condition.set()
            scan_in_listener.wait(_BARRIER_SECONDS)
            return False

        def send(job: dispatch.Dispatch, count: int, timeout: float) -> dispatch.Outcome:
            return "sent"

        runtime.configure_wake(store_actions.wake_duty_ids, store_actions.wake_duty_count, hooked_live, send)
        doorbells = runtime._doorbells
        if doorbells is None:
            raise RuntimeError("wake was not configured")
        waiter = Thread(target=lambda: service.wait(board.window, 2.0, disconnected=disconnected), daemon=True)
        scanner = Thread(target=doorbells._scan, daemon=True)
        waiter.start()
        waiter_holds_condition.wait(_BARRIER_SECONDS)
        scanner.start()
        scanner.join(_JOIN_SECONDS)
        waiter.join(_JOIN_SECONDS)
        verdict = {"hooked": bool(hooked), "scan_alive": scanner.is_alive(), "wait_alive": waiter.is_alive()}
        if verdict["scan_alive"] or verdict["wait_alive"]:
            # Deadlocked threads hold both locks; teardown would hang, so leave at once.
            pipe.send(verdict)
            pipe.close()
            os._exit(0)
    board.store.close()
    pipe.send(verdict)
    pipe.close()


def test_scan_and_parked_wait_do_not_deadlock(tmp_path: Path) -> None:
    with spawn_worker(_scan_against_parked_wait, str(tmp_path)) as child:
        verdict = child.receive()
        child.wait()
    assert verdict == {"hooked": True, "scan_alive": False, "wait_alive": False}
