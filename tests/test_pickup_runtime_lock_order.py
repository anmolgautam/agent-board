"""The wake scan checks listeners without holding the Store lock.

Global order: the board wait condition, then the Store lock, then the channel
registry. A scan that takes the wait condition while holding the Store lock can
deadlock against a parked wait, so the deadlock scenario runs in a spawned child.
"""

from collections.abc import Callable
from contextlib import closing
from multiprocessing.connection import Connection
import os
from pathlib import Path
from threading import Event, Thread
from typing import Protocol

import pytest

from _sqlite_procs import spawn_worker
from _wake_recovery import RecoveryBoard, wake_recovery as wake_recovery
from agent_board import server_presence, store_actions, store_wake
from agent_board import store_wake_budget
from agent_board import store_wake_dispatch as dispatch
from agent_board.auth import RequestAuth
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime, _Doorbells
from agent_board.server import BoardService, _AsgiServer
from agent_board.store import Store
from agent_board.store_presence import PresenceActivity

_LOCK_PROBE_SECONDS = 0.5
_BARRIER_SECONDS = 5.0
_JOIN_SECONDS = 3.0


def _due_reminder(board: RecoveryBoard) -> None:
    """Leave one due reminder for the bound window, as a long listen after a read does."""
    board.read_initial(3)
    board.clock.advance(120)


class _Lock(Protocol):
    def acquire(self, blocking: bool = ..., timeout: float = ...) -> bool: ...

    def release(self) -> None: ...


def _lock_free(lock: _Lock) -> bool:
    """Report whether another thread can take the lock right now; never blocks for long."""
    result: list[bool] = []

    def probe() -> None:
        acquired = lock.acquire(timeout=_LOCK_PROBE_SECONDS)
        if acquired:
            lock.release()
        result.append(acquired)

    helper = Thread(target=probe)
    helper.start()
    helper.join(_JOIN_SECONDS)
    return result == [True]


def _store_lock_free(store: Store) -> bool:
    """Report whether another thread can take the Store lock right now."""
    return _lock_free(store._lock)


def _rewire(
    board: RecoveryBoard, listener: Callable[[str, str], bool], *,
    connected: Callable[[str, str, str], bool] = lambda *_: True, on_send: Callable[[], None] = lambda: None,
) -> _Doorbells:
    def send(job: dispatch.Dispatch, count: int, timeout: float) -> dispatch.Outcome:
        on_send()
        board.notices.append((board.clock.now(), job, count))
        return board.send_outcome

    board.doorbells = _Doorbells(board.store, store_actions.wake_duty_ids, store_actions.wake_duty_count,
                                 listener, connected, send)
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


def test_deliver_checks_the_listener_and_sends_without_holding_the_store_lock(wake_recovery: RecoveryBoard) -> None:
    _due_reminder(wake_recovery)
    listener_free: list[bool] = []
    send_free: list[bool] = []

    def listener(agent: str, handle: str) -> bool:
        listener_free.append(_store_lock_free(wake_recovery.store))
        return False

    doorbells = _rewire(wake_recovery, listener, on_send=lambda: send_free.append(_store_lock_free(wake_recovery.store)))
    assert doorbells._scan() == [wake_recovery.key]
    listener_free.clear()
    assert doorbells.deliver(wake_recovery.key) is True
    assert listener_free == [True, True]  # before the reservation write and again before the send
    assert send_free == [True]


def test_seen_checks_the_channel_registry_without_holding_the_store_lock(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.send_outcome = "deferred"
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    connected_free: list[bool] = []

    def connected(agent: str, handle: str, thread: str) -> bool:
        connected_free.append(_store_lock_free(wake_recovery.store))
        return True

    doorbells = _rewire(wake_recovery, lambda *_: False, connected=connected)
    doorbells.seen(wake_recovery.window)
    assert connected_free == [True]


def _changes_in_gap(change: Callable[[], None]) -> Callable[[str, str], bool]:
    """A quiet listener whose first call changes state between the scan's two reads."""
    pending = [change]

    def listener(agent: str, handle: str) -> bool:
        while pending:
            pending.pop()()
        return False

    return listener


def test_scan_does_not_offer_a_binding_that_expired_after_the_listener_check(wake_recovery: RecoveryBoard) -> None:
    _due_reminder(wake_recovery)
    doorbells = _rewire(wake_recovery, _changes_in_gap(lambda: wake_recovery.clock.advance(store_wake.BINDING_LEASE_SECONDS)))
    assert doorbells._scan() == []


def test_scan_does_not_offer_when_the_budget_closes_after_the_listener_check(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _due_reminder(wake_recovery)
    spent: list[bool] = []
    open_at = store_wake_budget.available_at
    monkeypatch.setattr(store_wake_budget, "available_at", lambda db, agent, now: now + 60 if spent else open_at(db, agent, now))
    doorbells = _rewire(wake_recovery, _changes_in_gap(lambda: spent.append(True)))
    assert doorbells._scan() == []


def test_wait_page_presence_snapshot_runs_under_the_wait_condition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Callers that pass a presence snapshot into a Store transaction must already hold the wait condition."""
    clock = FakeClock(100)
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        lead = store.join("presence-lead", "claude", channels=["general"])
        store.join("presence-builder", "codex", channels=["general"])
        store.lead_take(lead.name, "general")
        auth = RequestAuth(store, store.bootstrap_owner())
        with _AsgiServer("127.0.0.1", 0, store, auth, clock=clock) as service:
            observed: list[tuple[bool, bool]] = []
            snapshot = server_presence.snapshot_activity

            def checked(board: BoardService) -> PresenceActivity:
                # Probed from a helper thread: a lock held by this thread reads as taken.
                observed.append((not _store_lock_free(store), not _lock_free(board._changed)))
                return snapshot(board)

            monkeypatch.setattr(server_presence, "snapshot_activity", checked)
            service.wait(lead, 0.0, mode="needs_me", show_once=True)
    assert observed
    assert all(condition_held for store_held, condition_held in observed if store_held)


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
        outcomes: dict[str, str] = {}

        def outcome(name: str, call: Callable[[], object]) -> Callable[[], None]:
            def run() -> None:
                try:
                    outcomes[name] = type(call()).__name__
                except Exception as error:  # reported to the parent as a failed verdict
                    outcomes[name] = f"raised {type(error).__name__}"
            return run

        waiter = Thread(target=outcome("wait", lambda: service.wait(board.window, 2.0, disconnected=disconnected)), daemon=True)
        scanner = Thread(target=outcome("scan", doorbells._scan), daemon=True)
        waiter.start()
        waiter_holds_condition.wait(_BARRIER_SECONDS)
        scanner.start()
        scanner.join(_JOIN_SECONDS)
        waiter.join(_JOIN_SECONDS)
        verdict = {"hooked": bool(hooked), "scan_alive": scanner.is_alive(), "wait_alive": waiter.is_alive(), **outcomes}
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
    assert verdict == {"hooked": True, "scan_alive": False, "wait_alive": False, "scan": "list", "wait": "dict"}
