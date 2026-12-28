"""Deterministic reminder scheduling and post-commit callbacks."""

import sqlite3
from threading import Event, Thread

import pytest

from agent_board.errors import Busy
from agent_board.pickup_scheduler import PickupScheduler
from agent_board.store_pickup_due import DueBatch
from conftest import BUILDER, REVIEWER
from waits import MUST_HAPPEN

EMPTY = DueBatch(0, 0, ())


def _scheduler(due, activity, **kwargs):
    def submit(job):
        activity.append(("submit", job))
        return True

    return PickupScheduler(due, lambda: activity.append("notify"), submit,
                           lambda job: activity.append(("cancel", job)), **kwargs)


def test_idle_and_backlog_delays_and_post_commit_jobs():
    activity = []
    batches = iter((EMPTY, DueBatch(20, 0, ("one",)), DueBatch(19, 3, ("two", "three"))))
    scheduler = _scheduler(lambda: next(batches), activity)
    assert scheduler.tick() == 30
    assert not activity
    assert scheduler.tick() == 0.5
    assert scheduler.tick() == 30
    assert activity == [("submit", "one"), "notify", ("submit", "two"), ("submit", "three")]


@pytest.mark.parametrize("error,code", [
    (Busy(), "pickup_tick_failed code=busy"),
    (sqlite3.OperationalError("private detail"), "pickup_tick_failed code=storage_error"),
    (RuntimeError("private detail"), "pickup_tick_crashed"),
])
def test_tick_failure_is_contained_bounded_and_resets(error, code, caplog):
    outcomes = iter([False] * 6 + [True, False])

    def due():
        if not next(outcomes):
            raise error
        return EMPTY

    scheduler = _scheduler(due, [])
    assert [scheduler.tick() for _ in range(8)] == [30, 60, 120, 240, 300, 300, 30, 30]
    assert code in caplog.text and "private detail" not in caplog.text


def test_notification_and_job_failures_do_not_drop_later_jobs(caplog):
    submitted = []

    def notify():
        raise RuntimeError("private detail")

    def submit(job):
        submitted.append(job)
        if job == "one":
            raise RuntimeError("private detail")
        return True

    scheduler = PickupScheduler(lambda: DueBatch(2, 1, ("one", "two")), notify, submit, lambda _: None)
    assert scheduler.tick() == 30
    assert submitted == ["one", "two"]
    assert "pickup_notify_failed" in caplog.text and "pickup_submit_failed" in caplog.text
    assert "private detail" not in caplog.text


def test_real_tick_notifies_after_commit_and_outside_store_lock(board):
    store = board.store
    task, _ = board.start()
    store.ask(BUILDER, task, f"@{REVIEWER}", "Example?")
    seen = []

    def notify():
        def read():
            with store._lock:
                with sqlite3.connect(board.path) as db:
                    seen.append(db.execute("SELECT COUNT(*) FROM pickup_nudges").fetchone()[0])

        reader = Thread(target=read)
        reader.start()
        reader.join(5)
        seen.append(reader.is_alive())

    scheduler = PickupScheduler(store.pickup_due, notify, lambda _: True, lambda _: None)
    assert scheduler.tick() == 30
    board.clock.advance(600)
    assert not seen
    scheduler.tick()
    scheduler.tick()
    assert seen == [1, False]


def test_background_wait_and_shutdown_interruptible_without_sleep():
    entered = Event()
    delays = []

    def wait(stop, delay):
        delays.append(delay)
        entered.set()
        return stop.wait(5)

    scheduler = _scheduler(lambda: EMPTY, [], wait=wait)
    assert scheduler.start()
    assert entered.wait(MUST_HAPPEN)
    assert not scheduler.start()
    assert scheduler.stop()
    assert scheduler.stop()
    assert delays == [30] and not scheduler.start()


def test_stop_during_tick_cancels_committed_jobs_and_skips_notification():
    entered, release = Event(), Event()
    activity = []

    def due():
        entered.set()
        if not release.wait(MUST_HAPPEN):
            raise RuntimeError
        return DueBatch(1, 1, ("one", "two"))

    scheduler = _scheduler(due, activity)
    assert scheduler.start() and entered.wait(MUST_HAPPEN)
    assert scheduler.tick() == 30
    assert not scheduler.stop(timeout=0)
    release.set()
    assert scheduler.stop()
    assert activity == [("cancel", "one"), ("cancel", "two")]
    assert scheduler.tick() == 30 and not scheduler.start()


def test_stopped_before_start_never_calls_store():
    visited = []
    scheduler = _scheduler(lambda: visited.append(1) or EMPTY, [])
    assert scheduler.stop()
    assert not scheduler.start()
    assert scheduler.tick() == 30 and not visited


def test_real_idle_tick_writes_nothing(board):
    store = board.store
    before = store._db.total_changes
    activity = []
    assert _scheduler(store.pickup_due, activity).tick() == 30
    assert store._db.total_changes == before and not activity


def test_failed_tick_does_not_end_background_loop():
    delays = []
    finished = Event()
    outcomes = iter([False, False, True])

    def due():
        if not next(outcomes):
            raise Busy()
        return DueBatch(20, 0, ())

    def wait(stop, delay):
        delays.append(delay)
        if len(delays) == 3:
            finished.set()
            return stop.wait(10)
        return False

    scheduler = _scheduler(due, [], wait=wait)
    assert scheduler.start()
    assert finished.wait(MUST_HAPPEN)
    assert scheduler.stop()
    assert delays == [30, 60, 0.5]


def test_worker_refusal_is_handled_once():
    activity = []

    def submit(job):
        activity.append(("overflow", job))
        return False

    scheduler = PickupScheduler(lambda: DueBatch(1, 0, ("one",)), lambda: None, submit,
                                lambda job: activity.append(("cancel", job)))
    scheduler.tick()
    assert activity == [("overflow", "one")]


def test_stop_from_notification_cancels_remaining_jobs_despite_callback_failure(caplog):
    finished = Event()
    stopped = []
    cancelled = []

    def notify():
        stopped.append(scheduler.stop())

    def cancel(job):
        cancelled.append(job)
        if job == "one":
            raise ValueError("private detail")
        finished.set()

    scheduler = PickupScheduler(lambda: DueBatch(2, 1, ("one", "two")), notify, lambda _: True, cancel)
    assert scheduler.start() and finished.wait(MUST_HAPPEN)
    assert scheduler.stop()
    assert cancelled == ["one", "two"] and stopped == [False]
    assert "pickup_cancel_failed" in caplog.text and "private detail" not in caplog.text


@pytest.mark.parametrize("signal", [KeyboardInterrupt, SystemExit])
def test_process_signals_propagate_and_release_tick_lock(signal):
    calls = []

    def due():
        calls.append(1)
        if len(calls) == 1:
            raise signal
        return EMPTY

    scheduler = _scheduler(due, [])
    with pytest.raises(signal):
        scheduler.tick()
    scheduler.tick()
    assert len(calls) == 2


def test_background_exit_logs_only_a_stable_code(caplog):
    def due():
        raise SystemExit("private detail")

    scheduler = _scheduler(due, [])
    with pytest.raises(SystemExit):
        scheduler._loop()
    assert "pickup_scheduler_exited" in caplog.text and "private detail" not in caplog.text


def test_stop_clamps_time_budget_for_join_and_manual_tick(monkeypatch):
    from agent_board import pickup_scheduler

    elapsed = iter([10, 10, 10.5])
    monkeypatch.setattr(pickup_scheduler, "monotonic", lambda: next(elapsed))
    waits = []

    class Background:
        def join(self, timeout):
            waits.append(timeout)

        def is_alive(self):
            return False

    class Manual:
        def acquire(self, *, timeout):
            waits.append(timeout)
            return False

    scheduler = _scheduler(lambda: EMPTY, [])
    scheduler._thread = Background()
    scheduler._running = Manual()
    assert not scheduler.stop(timeout=120)
    assert waits == [2, 1.5]


def test_stop_includes_manual_tick_in_drain_result():
    entered, release = Event(), Event()

    def due():
        entered.set()
        if not release.wait(MUST_HAPPEN):
            raise RuntimeError
        return EMPTY

    scheduler = _scheduler(due, [])
    manual = Thread(target=scheduler.tick)
    manual.start()
    try:
        assert entered.wait(MUST_HAPPEN)
        assert not scheduler.stop(timeout=0)
    finally:
        release.set()
        manual.join(5)
    assert not manual.is_alive()
    assert scheduler.stop()


def test_backlog_delay_uses_store_batch_limit(monkeypatch):
    from agent_board import store_pickup_due

    monkeypatch.setattr(store_pickup_due, "_BATCH_LIMIT", 7)
    scheduler = _scheduler(lambda: DueBatch(7, 0, ()), [])
    assert scheduler.tick() == 0.5
