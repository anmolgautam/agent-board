"""Durable wake budgets and delivery reservation recovery contracts."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_board import store_wake_dispatch as dispatch
from conftest import RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY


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
    recovery.tick(first_at + POLICY.minute_window - POLICY.tick - recovery.clock.now())
    assert len(recovery.notices) == POLICY.minute_budget
    recovery.tick(2 * POLICY.tick)
    assert recovery.notices[-1][1].event_id == int(next_question.id[2:])
    assert len(recovery.notices) == POLICY.minute_budget + 1


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: interrupted delivery has no retry bound or charged reminder")
def test_third_transport_retry_becomes_a_separately_charged_reminder(recovery: RecoveryBoard) -> None:
    original, = recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    first_notice = recovery.notice_id(recovery.notices[0][1])
    started = recovery.clock.now()
    for observed, deadline in enumerate(POLICY.retry_delays, start=1):
        recovery.tick(started + deadline - POLICY.tick - recovery.clock.now())
        assert len(recovery.notices) == observed
        recovery.tick(2 * POLICY.tick)
        assert len(recovery.notices) == observed + 1, "An unresolved notice requires a bounded re-offer"

    notice_ids = [recovery.notice_id(job) for _, job, _ in recovery.notices]
    same_notice = 1 + POLICY.transport_retries
    assert notice_ids[:same_notice] == [first_notice] * same_notice, "The first two re-sends use the same notice"
    assert len(notice_ids) == same_notice + 1 and notice_ids[-1] != first_notice, "The third retry needs a new notice"

    assert recovery.page().ids == (original.id,)
    recovery.resolve(original)
    # Channel writes can each start a turn, including the newly identified reminder.
    for _ in range(POLICY.hourly_budget - len(notice_ids)):
        question, = recovery.questions(1)
        recovery.tick(POLICY.spacing("hour"))
        assert question.id in recovery.page().ids
        recovery.resolve(question)
    assert len(recovery.notices) == POLICY.hourly_budget
    recovery.questions(1)
    recovery.tick(POLICY.spacing("hour"))
    assert len(recovery.notices) == POLICY.hourly_budget, "The third retry must consume the reminder's budget slot"


@pytest.mark.parametrize("window", ["hour", "day"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no durable hourly or daily send budget")
def test_budget_survives_progress_restart_and_rebinding(
    recovery: RecoveryBoard, window: str,
) -> None:
    cap = POLICY.hourly_budget if window == "hour" else POLICY.daily_budget
    spacing = POLICY.spacing(window)
    for _ in range(cap):
        question, = recovery.questions(1)
        recovery.tick(spacing)
        assert recovery.page().ids == (question.id,)
        recovery.resolve(question)
    assert len(recovery.notices) == cap

    overage = []
    states = []
    for change in (lambda: None, recovery.restart, lambda: recovery.bind(2)):
        change()
        newer, = recovery.questions(1)
        before = len(recovery.notices)
        recovery.tick(spacing)
        overage.append(len(recovery.notices) - before)
        states.append(recovery.delivery_state())
        assert newer.id in recovery.page().ids
        recovery.resolve(newer)
    assert overage == [0, 0, 0], "Progress, restart and rebinding must preserve the charged budget"
    assert states == ["budget_held"] * 3


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: two binding generations can spend the same final budget slot")
def test_last_hourly_slot_counts_an_emission_in_flight_across_rebinding(recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.hourly_budget - 1):
        question, = recovery.questions(1)
        recovery.tick(POLICY.spacing("hour"))
        assert recovery.page().ids == (question.id,)
        recovery.resolve(question)
    assert len(recovery.notices) == POLICY.hourly_budget - 1

    outside_transaction, release = Event(), Event()
    first_key = recovery.key

    def pause_first_emission(job: dispatch.Dispatch) -> None:
        if job.binding.key == first_key:
            outside_transaction.set()
            assert release.wait(timeout=5)

    recovery.on_send = pause_first_emission
    recovery.questions(1)
    recovery.clock.advance(POLICY.spacing("hour"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(recovery.deliver, first_key)
        try:
            assert outside_transaction.wait(timeout=5), "The first contender must reach the fake host"
            recovery.bind(2)
            recovery.questions(1)
            recovery.tick(dispatch.COALESCE_SECONDS)
        finally:
            release.set()
        sending.result(timeout=5)
    assert len(recovery.notices) == POLICY.hourly_budget, "The separately eligible generation overspent the last slot"


@pytest.mark.parametrize("recovery", ["codex_queue"], indirect=True)
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: the second Codex submission is never sent or charged")
def test_second_unreceived_codex_submission_charges_an_independent_slot(recovery: RecoveryBoard) -> None:
    recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    assert recovery.charged() == 1
    recovery.tick(POLICY.codex_retry_delays[0] - POLICY.tick)
    assert len(recovery.notices) == 1
    recovery.tick(2 * POLICY.tick)
    assert recovery.charged() == 2, "Two independent Codex submissions must consume two budget slots"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: an unstarted reservation is recovered as possibly emitted")
def test_helper_lost_before_emission_can_be_replaced_after_restart(recovery: RecoveryBoard) -> None:
    question, = recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    winners = recovery.reserve_concurrently()
    assert len(winners) == 1, "Two simultaneous requests must have one winner"
    original, = winners
    assert recovery.charged() == 0, "A grant request without emission does not spend budget"

    recovery.clock.advance(POLICY.grant_lifetime - POLICY.tick)
    assert recovery.reserve() is None, "The first grant still holds before its expiry"
    recovery.clock.advance(2 * POLICY.tick)
    recovery.restart()
    winners = recovery.reserve_concurrently()
    assert len(winners) == 1, "A pre-emission crash must leave one fresh grant for the same owed notice"
    replacement, = winners
    assert replacement.event_id == original.event_id == int(question.id[2:])
    assert not recovery.may_emit(original)
    assert recovery.may_emit(replacement)
    assert recovery.charged() == 0


@pytest.mark.parametrize("received_before_retry", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no bounded reconciliation for an interrupted emission")
def test_helper_lost_after_possible_emission_reconciles_before_regrant(
    recovery: RecoveryBoard, received_before_retry: bool,
) -> None:
    question, = recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = recovery.reserve()
    assert original is not None
    assert recovery.mark_emitting(original)
    recovery.clock.advance(POLICY.grant_lifetime + POLICY.tick)
    recovery.restart()
    assert recovery.delivery_state() == "uncertain"
    assert recovery.charged() == 1, "A possible emission consumes a slot even before a receipt"
    assert recovery.reserve() is None, "The recovering board must not immediately offer a second emission"
    until_retry = POLICY.retry_delays[0] - POLICY.grant_lifetime - 2 * POLICY.tick
    recovery.tick(until_retry)
    assert recovery.notices == []
    if received_before_retry:
        assert recovery.page().ids == (question.id,)
        recovery.tick(POLICY.grant_lifetime + 2 * POLICY.tick)
        assert recovery.notices == [], "A delivered notice with a receipt must not be retransmitted"
        assert recovery.receipt_mark() == int(question.id[2:])
        # The duty is still open. Only a later reminder gets a fresh notice.
        recovery.tick(POLICY.retry_delays[0] + POLICY.max_read_delay)
        assert len(recovery.notices) == 1
        assert recovery.notice_id(recovery.notices[0][1]) != recovery.notice_id(original)
    else:
        recovery.tick(POLICY.grant_lifetime + 2 * POLICY.tick)
        assert [job.event_id for _, job, _ in recovery.notices] == [original.event_id], (
            "A possible emission without a receipt may be retried only after the wait and reconciliation"
        )


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: final eligibility checks the binding lease, not its holder")
def test_late_helper_cannot_emit_under_a_replacement_reservation(recovery: RecoveryBoard) -> None:
    recovery.questions(1)
    recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = recovery.reserve()
    assert original is not None

    # A definite failure before emission makes the same work eligible again.
    assert recovery.finish(original, "failed")
    assert recovery.charged() == 0
    recovery.clock.advance(POLICY.grant_lifetime + POLICY.tick)
    assert not recovery.may_emit(original)
    replacement = recovery.reserve()
    assert replacement is not None and replacement.event_id == original.event_id
    assert recovery.may_emit(replacement)
    assert not recovery.may_emit(original), "An expired holder cannot borrow the new holder's lease"
