"""Tests for a bounded worker using only synthetic callbacks."""

import logging
import threading
from threading import Event, get_ident

from agent_board.pickup_worker import PickupWorker
from waits import MUST_HAPPEN


def test_one_worker_handles_at_most_eight_waiting_jobs_and_reports_overflow():
    entered = Event()
    release = Event()
    drained = Event()
    seen = []
    overflows = []
    cancelled = []

    def dispatch(job):
        seen.append((job, get_ident()))
        if job == 0:
            entered.set()
            assert release.wait(MUST_HAPPEN)
        if job == 8:
            drained.set()

    worker = PickupWorker(dispatch, cancelled.append, overflows.append)
    try:
        worker.start()
        worker.start()
        assert worker.submit(0)
        assert entered.wait(MUST_HAPPEN)
        assert all(worker.submit(job) for job in range(1, 9))
        assert not worker.submit(9)
        assert overflows == [9]
        assert [job for job, _ in seen] == [0]
        release.set()
        assert drained.wait(MUST_HAPPEN)
        assert [job for job, _ in seen] == list(range(9))
        assert len({thread for _, thread in seen}) == 1
        assert not cancelled
    finally:
        release.set()
        assert worker.stop()


def test_stop_bounds_join_and_cancels_pending_jobs_without_dispatch(monkeypatch):
    entered = Event()
    release = Event()
    dispatched = []
    cancelled = []
    overflows = []
    joins = []

    def record_join(*, timeout):
        joins.append(timeout)

    def dispatch(job):
        dispatched.append(job)
        entered.set()
        assert release.wait(MUST_HAPPEN)

    worker = PickupWorker(dispatch, cancelled.append, overflows.append)
    try:
        worker.start()
        assert worker.submit("active")
        assert entered.wait(MUST_HAPPEN)
        assert worker.submit("first pending")
        assert worker.submit("second pending")
        with monkeypatch.context() as patch:
            patch.setattr(worker._thread, "join", record_join)
            assert not worker.stop()
        assert joins == [2]
        assert cancelled == ["first pending", "second pending"]
        assert not worker.submit("after stop")
        release.set()
        assert worker.stop()
        assert worker.stop()
        assert worker.start() is False
        assert not worker.submit("cannot restart")
        assert dispatched == ["active"]
        assert cancelled == ["first pending", "second pending", "after stop", "cannot restart"]
        assert not overflows
    finally:
        release.set()
        assert worker.stop()


def test_unstarted_closed_worker_cancels_submissions_without_starting():
    dispatched = []
    cancelled = []
    overflows = []
    worker = PickupWorker(dispatched.append, cancelled.append, overflows.append)
    assert not worker.submit("before start")
    assert worker.stop()
    assert worker.start() is False
    assert not worker.submit("after close")
    assert cancelled == ["before start", "after close"]
    assert not dispatched and not overflows


def test_dispatch_error_is_logged_without_detail_and_never_retried(caplog):
    complete = Event()
    attempted = []
    cancelled = []

    def dispatch(job):
        attempted.append(job)
        if job == "first":
            raise RuntimeError("synthetic proof text")
        complete.set()

    worker = PickupWorker(dispatch, cancelled.append, cancelled.append)
    with caplog.at_level(logging.WARNING):
        try:
            worker.start()
            assert worker.submit("first")
            assert worker.submit("second")
            assert complete.wait(MUST_HAPPEN)
        finally:
            assert worker.stop()
    assert attempted == ["first", "second"]
    assert not cancelled
    assert caplog.messages == ["pickup_dispatch_callback_failed"]
    assert "synthetic proof text" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_worker_closes_intake_if_a_base_exception_ends_its_thread(monkeypatch):
    class AbortWorker(BaseException):
        pass

    aborted = Event()
    entered = Event()
    release = Event()
    cancelled = []

    def dispatch(_job):
        entered.set()
        assert release.wait(MUST_HAPPEN)
        raise AbortWorker()

    def thread_failed(args):
        if args.exc_type is AbortWorker:
            aborted.set()

    monkeypatch.setattr(threading, "excepthook", thread_failed)
    worker = PickupWorker(dispatch, cancelled.append, cancelled.append)
    try:
        worker.start()
        assert worker.submit("active")
        assert entered.wait(MUST_HAPPEN)
        assert worker.submit("pending")
        release.set()
        assert aborted.wait(MUST_HAPPEN)
        assert not worker.submit("after exit")
        assert worker.stop()
        assert cancelled == ["after exit", "pending"]
    finally:
        release.set()
        assert worker.stop()


def test_cancel_and_overflow_failures_log_only_their_own_codes(caplog):
    entered = Event()
    release = Event()

    def dispatch(_job):
        entered.set()
        assert release.wait(MUST_HAPPEN)

    def fail(_job):
        raise RuntimeError("synthetic callback detail")

    worker = PickupWorker(dispatch, fail, fail)
    with caplog.at_level(logging.WARNING):
        assert not worker.submit("unstarted")
        try:
            worker.start()
            assert worker.submit("active")
            assert entered.wait(MUST_HAPPEN)
            assert all(worker.submit(job) for job in range(8))
            assert not worker.submit("overflow")
        finally:
            release.set()
            assert worker.stop()
    assert caplog.messages[:2] == ["pickup_cancel_callback_failed", "pickup_overflow_callback_failed"]
    assert "synthetic callback detail" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_stop_from_dispatch_does_not_join_the_current_thread():
    complete = Event()
    result = []

    def dispatch(_job):
        result.append(worker.stop())
        complete.set()

    worker = PickupWorker(dispatch, result.append, result.append)
    try:
        worker.start()
        assert worker.submit("active")
        assert complete.wait(MUST_HAPPEN)
    finally:
        assert worker.stop()
    assert result == [False]
