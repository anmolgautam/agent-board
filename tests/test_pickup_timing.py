"""Exercise the pickup timing ladder with caller-supplied clocks and policy."""

import pytest

from agent_board.board_policy import BoardPolicy
from agent_board.pickup_timing import PickupTiming, TimingDecision, evaluate_timing


@pytest.mark.parametrize(("now", "due_stages", "next_due"), [
    (1599, (), 1600),
    (1600, (1,), 2800),
    (2800, (1, 2), 4600),
    (4600, (1, 2, 3), None),
])
def test_exact_stage_boundaries_and_catch_up(now, due_stages, next_due):
    assert evaluate_timing(PickupTiming(armed_at=1000), now=now, policy=BoardPolicy()) == TimingDecision(
        due_stages=due_stages, next_due=next_due,
    )


def test_overdue_unemitted_single_stage_is_not_a_multi_stage_jump():
    decision = evaluate_timing(PickupTiming(armed_at=1000, stage=2), now=8200, policy=BoardPolicy())
    assert decision.stage == 3
    assert decision.late is False
    assert decision.next_due is None


@pytest.mark.parametrize("state", [
    PickupTiming(armed_at=1000, paused_at=1400),
    PickupTiming(armed_at=1000, closed_at=1400),
    PickupTiming(armed_at=1000, stage=3),
])
def test_inactive_rows_have_no_deadline(state):
    assert evaluate_timing(state, now=9000, policy=BoardPolicy()) == TimingDecision()


def test_resume_shifts_deadlines_by_accumulated_pause_time():
    state = PickupTiming(armed_at=1000, stage=1, paused_s=80)
    assert evaluate_timing(state, now=2879, policy=BoardPolicy()) == TimingDecision(next_due=2880)
    assert evaluate_timing(state, now=2880, policy=BoardPolicy()) == TimingDecision(
        due_stages=(2,), next_due=4680,
    )


def test_clock_rollback_does_not_replay_completed_stage():
    state = PickupTiming(armed_at=1000, stage=1)
    assert evaluate_timing(state, now=800, policy=BoardPolicy()) == TimingDecision(next_due=2800)


def test_uses_caller_policy_for_all_escalation_milestones():
    policy = BoardPolicy(escalation_seconds=(70, 90, 170), wake_after_seconds=20)
    decision = evaluate_timing(PickupTiming(armed_at=1000), now=1090, policy=policy)
    assert decision.due_stages == (1, 2)
    assert decision.stage == 2
    assert decision.late is True
    assert decision.next_due == 1170


def test_wake_only_deadline_runs_before_stage_one():
    policy = BoardPolicy(escalation_seconds=(70, 90, 170), wake_after_seconds=20)
    state = PickupTiming(armed_at=1000, wake_due=1020, retry_pending=True)
    assert evaluate_timing(state, now=1019, policy=policy) == TimingDecision(next_due=1020)
    assert evaluate_timing(state, now=1020, policy=policy) == TimingDecision(wake="initial", next_due=1070)


@pytest.mark.parametrize("wake_due", [None, 1120])
def test_stage_one_allows_only_one_retry_even_if_initial_is_overdue(wake_due):
    state = PickupTiming(armed_at=1000, wake_due=wake_due, retry_pending=True)
    assert evaluate_timing(state, now=1600, policy=BoardPolicy()) == TimingDecision(
        due_stages=(1,), wake="retry", next_due=2800,
    )


def test_catch_up_past_stage_one_suppresses_pending_wakes():
    state = PickupTiming(armed_at=1000, wake_due=1120, retry_pending=True)
    assert evaluate_timing(state, now=8200, policy=BoardPolicy()) == TimingDecision(
        due_stages=(1, 2, 3), wake="skipped_late",
    )


def test_no_retry_permission_means_no_wake_at_stage_one():
    state = PickupTiming(armed_at=1000, wake_due=1120)
    assert evaluate_timing(state, now=1600, policy=BoardPolicy()) == TimingDecision(
        due_stages=(1,), next_due=2800,
    )


def test_backfilled_row_honors_grace_under_shorter_policy_and_never_wakes():
    policy = BoardPolicy(escalation_seconds=(70, 90, 170), wake_after_seconds=20)
    state = PickupTiming(armed_at=1000, first_due_floor=1600)
    assert evaluate_timing(state, now=1599, policy=policy) == TimingDecision(next_due=1600)
    assert evaluate_timing(state, now=1600, policy=policy) == TimingDecision(due_stages=(1, 2, 3))


def test_paused_and_resumed_rows_use_caller_maintained_absolute_wake_deadline():
    paused = PickupTiming(armed_at=1000, paused_at=1030, wake_due=1120, retry_pending=True)
    assert evaluate_timing(paused, now=1250, policy=BoardPolicy()) == TimingDecision()
    resumed = PickupTiming(armed_at=1000, paused_s=100, wake_due=1220, retry_pending=True)
    assert evaluate_timing(resumed, now=1220, policy=BoardPolicy()) == TimingDecision(
        wake="initial", next_due=1700,
    )
