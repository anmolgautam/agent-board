"""Durable wake budgets and delivery reservation recovery contracts."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_board import store_wake_dispatch as dispatch
from _wake_recovery import RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY, WAKE_RECOVERY_TIMING as TIMING, wake_recovery as wake_recovery


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: replacing a binding resets the minute cap")
def test_minute_budget_is_per_agent_across_a_new_binding(wake_recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.minute_budget):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(dispatch.COALESCE_SECONDS)
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.minute_budget

    wake_recovery.bind(2)
    next_question, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert len(wake_recovery.notices) == POLICY.minute_budget, "A fresh binding must inherit the same agent's rolling cap"

    first_at = wake_recovery.notices[0][0]
    wake_recovery.tick(first_at + POLICY.minute_window - TIMING.tick - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == POLICY.minute_budget
    wake_recovery.tick(2 * TIMING.tick)
    assert wake_recovery.notices[-1][1].event_id == int(next_question.id[2:])
    assert len(wake_recovery.notices) == POLICY.minute_budget + 1


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: interrupted delivery has no retry bound or charged reminder")
def test_third_transport_retry_becomes_a_separately_charged_reminder(wake_recovery: RecoveryBoard) -> None:
    original, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    first_notice = wake_recovery.notice_id(wake_recovery.notices[0][1])
    started = wake_recovery.clock.now()
    for observed, deadline in enumerate(POLICY.retry_delays, start=1):
        wake_recovery.tick(started + deadline - TIMING.tick - wake_recovery.clock.now())
        assert len(wake_recovery.notices) == observed
        wake_recovery.tick(2 * TIMING.tick)
        assert len(wake_recovery.notices) == observed + 1, "An unresolved notice requires a bounded re-offer"

    notice_ids = [wake_recovery.notice_id(job) for _, job, _ in wake_recovery.notices]
    same_notice = 1 + POLICY.transport_retries
    assert notice_ids[:same_notice] == [first_notice] * same_notice, "The first two re-sends use the same notice"
    assert len(notice_ids) == same_notice + 1 and notice_ids[-1] != first_notice, "The third retry needs a new notice"

    assert wake_recovery.page().ids == (original.id,)
    wake_recovery.resolve(original)
    # Channel writes can each start a turn, including the newly identified reminder.
    for _ in range(POLICY.hourly_budget - len(notice_ids)):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(TIMING.spacing("hour"))
        assert question.id in wake_recovery.page().ids
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.hourly_budget
    wake_recovery.questions(1)
    wake_recovery.tick(TIMING.spacing("hour"))
    assert len(wake_recovery.notices) == POLICY.hourly_budget, "The third retry must consume the reminder's budget slot"


@pytest.mark.parametrize("window", ["hour", "day"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no durable hourly or daily send budget")
def test_budget_survives_progress_restart_and_rebinding(
    wake_recovery: RecoveryBoard, window: str,
) -> None:
    cap = POLICY.hourly_budget if window == "hour" else POLICY.daily_budget
    spacing = TIMING.spacing(window)
    for _ in range(cap):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(spacing)
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == cap

    overage = []
    budget_holds = []
    for change in (lambda: None, wake_recovery.restart, lambda: wake_recovery.bind(2)):
        change()
        newer, = wake_recovery.questions(1)
        before = len(wake_recovery.notices)
        wake_recovery.tick(spacing)
        overage.append(len(wake_recovery.notices) - before)
        budget_holds.append(wake_recovery.budget_held())
        assert newer.id in wake_recovery.page().ids
        wake_recovery.resolve(newer)
    assert overage == [0, 0, 0], "Progress, restart and rebinding must preserve the charged budget"
    assert budget_holds == [True] * 3


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: two binding generations can spend the same final budget slot")
def test_last_hourly_slot_counts_an_emission_in_flight_across_rebinding(wake_recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.hourly_budget - 1):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(TIMING.spacing("hour"))
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.hourly_budget - 1

    outside_transaction, release = Event(), Event()
    first_key = wake_recovery.key

    def pause_first_emission(job: dispatch.Dispatch) -> None:
        if job.binding.key == first_key:
            outside_transaction.set()
            assert release.wait(timeout=5)

    wake_recovery.on_send = pause_first_emission
    wake_recovery.questions(1)
    wake_recovery.clock.advance(TIMING.spacing("hour"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(wake_recovery.deliver, first_key)
        try:
            assert outside_transaction.wait(timeout=5), "The first contender must reach the fake host"
            wake_recovery.bind(2)
            wake_recovery.questions(1)
            wake_recovery.tick(dispatch.COALESCE_SECONDS)
        finally:
            release.set()
        sending.result(timeout=5)
    assert len(wake_recovery.notices) == POLICY.hourly_budget, "The separately eligible generation overspent the last slot"


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: the second Codex submission is never sent or charged")
def test_second_unreceived_codex_submission_charges_an_independent_slot(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert wake_recovery.charged() == 1
    wake_recovery.tick(POLICY.codex_retry_delays[0] - TIMING.tick)
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(2 * TIMING.tick)
    assert wake_recovery.charged() == 2, "Two independent Codex submissions must consume two budget slots"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: an unstarted reservation is recovered as possibly emitted")
def test_helper_lost_before_emission_can_be_replaced_after_restart(wake_recovery: RecoveryBoard) -> None:
    question, = wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    winners = wake_recovery.reserve_concurrently()
    assert len(winners) == 1, "Two simultaneous requests must have one winner"
    original, = winners
    assert wake_recovery.charged() == 0, "A grant request without emission does not spend budget"

    wake_recovery.clock.advance(POLICY.grant_lifetime - TIMING.tick)
    assert wake_recovery.reserve() is None, "The first grant still holds before its expiry"
    wake_recovery.clock.advance(2 * TIMING.tick)
    wake_recovery.restart()
    winners = wake_recovery.reserve_concurrently()
    assert len(winners) == 1, "A pre-emission crash must leave one fresh grant for the same owed notice"
    replacement, = winners
    assert replacement.event_id == original.event_id == int(question.id[2:])
    assert not wake_recovery.may_emit(original)
    assert wake_recovery.may_emit(replacement)
    assert wake_recovery.charged() == 0


@pytest.mark.parametrize("received_before_retry", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no bounded reconciliation for an interrupted emission")
def test_helper_lost_after_possible_emission_reconciles_before_regrant(
    wake_recovery: RecoveryBoard, received_before_retry: bool,
) -> None:
    question, = wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = wake_recovery.reserve()
    assert original is not None
    assert wake_recovery.mark_emitting(original)
    wake_recovery.clock.advance(POLICY.grant_lifetime + TIMING.tick)
    wake_recovery.restart()
    assert wake_recovery.delivery_state() == "uncertain"
    assert wake_recovery.charged() == 1, "A possible emission consumes a slot even before a receipt"
    assert wake_recovery.reserve() is None, "The recovering board must not immediately offer a second emission"
    until_retry = POLICY.retry_delays[0] - POLICY.grant_lifetime - 2 * TIMING.tick
    wake_recovery.tick(until_retry)
    assert wake_recovery.notices == []
    if received_before_retry:
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.tick(POLICY.grant_lifetime + 2 * TIMING.tick)
        assert wake_recovery.notices == [], "A delivered notice with a receipt must not be retransmitted"
        assert wake_recovery.receipt_mark() == int(question.id[2:])
        # The duty is still open. Only a later reminder gets a fresh notice.
        wake_recovery.tick(POLICY.retry_delays[0] + POLICY.max_read_delay)
        assert len(wake_recovery.notices) == 1
        assert wake_recovery.notice_id(wake_recovery.notices[0][1]) != wake_recovery.notice_id(original)
    else:
        wake_recovery.tick(POLICY.grant_lifetime + 2 * TIMING.tick)
        assert [job.event_id for _, job, _ in wake_recovery.notices] == [original.event_id], (
            "A possible emission without a receipt may be retried only after the wait and reconciliation"
        )


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: final eligibility checks the binding lease, not its holder")
def test_late_helper_cannot_emit_under_a_replacement_reservation(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = wake_recovery.reserve()
    assert original is not None

    # A definite failure before emission makes the same work eligible again.
    assert wake_recovery.finish(original, "failed")
    assert wake_recovery.charged() == 0
    wake_recovery.clock.advance(POLICY.grant_lifetime + TIMING.tick)
    assert not wake_recovery.may_emit(original)
    replacement = wake_recovery.reserve()
    assert replacement is not None and replacement.event_id == original.event_id
    assert wake_recovery.may_emit(replacement)
    assert not wake_recovery.may_emit(original), "An expired holder cannot borrow the new holder's lease"
