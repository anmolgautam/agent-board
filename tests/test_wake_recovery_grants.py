"""Durable wake budgets and delivery reservation recovery contracts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from agent_board import store_wake_dispatch as dispatch
from agent_board.pickup_runtime import _Doorbells
from agent_board.store import Store
from test_wake_recovery_reminders import POLICY, RecoveryBoard, recovery  # noqa: F401


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: replacing a binding resets the minute cap")
def test_minute_budget_is_per_agent_across_a_new_binding(recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.minute_budget):
        question, = recovery.questions(1)
        recovery.tick(dispatch.COALESCE_SECONDS)
        assert recovery.page().ids == (question.id,)
        recovery.resolve(question)
    assert len(recovery.notices) == POLICY.minute_budget

    recovery.bind(2)
    next_question, = recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    assert len(recovery.notices) == POLICY.minute_budget, "A fresh binding must inherit the same agent's rolling cap"

    first_at = recovery.notices[0][0]
    recovery.tick(first_at + 60 - recovery.clock.now())
    assert recovery.notices[-1][1].event_id == int(next_question.id[2:])
    assert len(recovery.notices) == POLICY.minute_budget + 1


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: interrupted delivery has no retry bound or charged reminder")
def test_third_transport_retry_becomes_a_separately_charged_reminder(recovery: RecoveryBoard) -> None:
    original, = recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    first_notice = recovery.notices[0][1].attempt_id
    elapsed = 0
    for deadline in POLICY.retry_delays:
        recovery.tick(deadline - elapsed)
        elapsed = deadline

    # The current Channel notice takes this identifier from the dispatch job.
    notice_ids = [job.attempt_id for _, job, _ in recovery.notices]
    same_notice = 1 + POLICY.transport_retries
    assert notice_ids[:same_notice] == [first_notice] * same_notice, "The first two re-sends use the same notice"
    assert len(notice_ids) == same_notice + 1 and notice_ids[-1] != first_notice, "The third retry needs a new notice"

    assert recovery.page().ids == (original.id,)
    recovery.resolve(original)
    # Channel writes can each start a turn, including the newly identified reminder.
    for _ in range(POLICY.hourly_budget - len(notice_ids)):
        question, = recovery.questions(1)
        recovery.tick(61)
        assert question.id in recovery.page().ids
        recovery.resolve(question)
    assert len(recovery.notices) == POLICY.hourly_budget
    recovery.questions(1)
    recovery.tick(61)
    assert len(recovery.notices) == POLICY.hourly_budget, "The third retry must consume the reminder's budget slot"


@pytest.mark.parametrize("window", ["hour", "day"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no durable hourly or daily send budget")
def test_budget_last_slot_serializes_and_survives_progress_and_restart(
    recovery: RecoveryBoard, window: str,
) -> None:
    cap = POLICY.hourly_budget if window == "hour" else POLICY.daily_budget
    # Daily test sends fewer than ten times in any hour. Hourly test avoids the minute cap.
    spacing = 61 if window == "hour" else 8 * 60
    for _ in range(cap - 1):
        question, = recovery.questions(1)
        recovery.tick(spacing)
        assert recovery.page().ids == (question.id,)
        recovery.resolve(question)
    assert len(recovery.notices) == cap - 1

    last, = recovery.questions(1)
    recovery.clock.advance(spacing)
    gate = Barrier(2)
    with closing(Store(recovery.path, clock=recovery.clock)) as other, ThreadPoolExecutor(max_workers=2) as pool:
        peer = recovery.wire(other)

        def send(router: _Doorbells) -> bool:
            gate.wait(timeout=3)
            return router.deliver(recovery.key)

        contenders = [pool.submit(send, router) for router in (recovery.doorbells, peer)]
        assert sum(future.result(timeout=5) for future in contenders) == 1
    assert len(recovery.notices) == cap
    assert recovery.page().ids == (last.id,)
    recovery.resolve(last)

    progress_notices = len(recovery.notices)
    newer, = recovery.questions(1)
    recovery.tick(spacing)
    before_restart = len(recovery.notices) - progress_notices
    assert newer.id in recovery.page().ids
    recovery.resolve(newer)

    recovery.restart()
    recovery.questions(1)
    recovery.tick(spacing)
    after_restart = len(recovery.notices) - progress_notices - before_restart
    assert (before_restart, after_restart) == (0, 0), "Progress and restart must preserve the charged send budget"


def _reserve(board: RecoveryBoard) -> dispatch.Dispatch | None:
    with board.store._write() as now:
        return dispatch.begin(board.store._db, board.key, now)


def _may_emit(board: RecoveryBoard, reservation: dispatch.Dispatch) -> bool:
    with board.store._read() as now:
        return dispatch.can_send(board.store._db, reservation, now)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: an unstarted reservation is recovered as possibly emitted")
def test_helper_lost_before_emission_can_be_replaced_after_restart(recovery: RecoveryBoard) -> None:
    question, = recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = _reserve(recovery)
    assert original is not None
    assert _reserve(recovery) is None, "Only one helper may hold a live reservation"

    recovery.clock.advance(POLICY.grant_lifetime)
    recovery.restart()
    replacement = _reserve(recovery)

    assert replacement is not None, "A pre-emission crash must leave the same owed notice eligible for a fresh grant"
    assert replacement.event_id == original.event_id == int(question.id[2:])
    assert not _may_emit(recovery, original)
    assert _may_emit(recovery, replacement)


@pytest.mark.parametrize("received_before_retry", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no bounded reconciliation for an interrupted emission")
def test_helper_lost_after_possible_emission_reconciles_before_regrant(
    recovery: RecoveryBoard, received_before_retry: bool,
) -> None:
    question, = recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = _reserve(recovery)
    assert original is not None
    # This is the existing final check immediately before a host emission.
    assert _may_emit(recovery, original)
    recovery.clock.advance(POLICY.grant_lifetime)
    recovery.restart()
    with recovery.store._read():
        state = recovery.store._db.execute(
            "SELECT state FROM wake_dispatch_attempts WHERE id=?", (original.attempt_id,),
        ).fetchone()[0]
    assert state == "uncertain"
    assert _reserve(recovery) is None, "The recovering board must not immediately offer a second emission"
    until_retry = POLICY.retry_delays[0] - POLICY.grant_lifetime
    if received_before_retry:
        recovery.tick(until_retry - 1)
        assert recovery.notices == []
        assert recovery.page().ids == (question.id,)
        recovery.tick(1)
        assert recovery.notices == [], "A delivered notice with a receipt must not be retransmitted"
        assert recovery.receipt()[0] == int(question.id[2:])
        # The duty is still open. Only a later reminder gets a fresh notice.
        recovery.tick(POLICY.retry_delays[0] + POLICY.max_read_delay)
        assert len(recovery.notices) == 1
        assert recovery.notices[0][1].attempt_id != original.attempt_id
    else:
        recovery.tick(until_retry)
        assert [job.event_id for _, job, _ in recovery.notices] == [original.event_id], (
            "A possible emission without a receipt may be retried only after the wait and reconciliation"
        )


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: final eligibility checks the binding lease, not its holder")
def test_late_helper_cannot_emit_under_a_replacement_reservation(recovery: RecoveryBoard) -> None:
    recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = _reserve(recovery)
    assert original is not None
    recovery.clock.advance(POLICY.grant_lifetime)
    assert not _may_emit(recovery, original)

    # A definite failure before emission makes the same work eligible again.
    with recovery.store._write() as now:
        assert dispatch.finish(recovery.store._db, original, "failed", now)
    recovery.clock.advance(30)
    replacement = _reserve(recovery)
    assert replacement is not None and replacement.event_id == original.event_id
    assert _may_emit(recovery, replacement)
    assert not _may_emit(recovery, original), "An expired holder cannot borrow the new holder's lease"
