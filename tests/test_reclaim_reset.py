"""A lead's recovery reset and builder-neutral assignments keep a stale claim recoverable."""

import pytest

from agent_board import store_tasks
from agent_board.errors import BoardError
from agent_board.store_repo import head
from conftest import BUILDER, COORDINATOR, REVIEWER

from test_reclaim_store import CHANNEL, DAY, OTHER_REVIEWER, recovery as recovery


def reset(recovery, **options):
    cause = recovery.events("state.stale")[-1].id
    return store_tasks.assign(recovery.store, COORDINATOR, recovery.task, BUILDER, None, None, None,
                              cause=cause, **options)


def refusal(call, *args, **kwargs):
    with pytest.raises(BoardError) as caught:
        call(*args, **kwargs)
    return caught.value.code, caught.value.details.get("reason")


def reclaim_three_times(recovery):
    claim, proof = recovery.claim, recovery.proof
    for _ in range(3):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)
    return claim, proof


def test_reviewer_change_after_acquisition_keeps_reclaim(recovery):
    store = recovery.store
    store.join(OTHER_REVIEWER, "claude", channels=[CHANNEL], team=recovery.handoff().team)
    recovery.expire()
    store.task_assign(COORDINATOR, recovery.task, reviewer=OTHER_REVIEWER)
    claim, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == claim.id
    assert recovery.handoff().reviewer == OTHER_REVIEWER


def test_reviewer_change_before_expiry_keeps_reclaim(recovery):
    store = recovery.store
    store.join(OTHER_REVIEWER, "claude", channels=[CHANNEL], team=recovery.handoff().team)
    store.task_assign(COORDINATOR, recovery.task, reviewer=OTHER_REVIEWER)
    recovery.expire()
    claim, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == claim.id


def test_assignment_that_changed_the_team_still_blocks_reclaim(recovery):
    store = recovery.store
    recovery.expire()
    store.expire_due()
    # A builder or team change after the claim began means the claim no longer matches its routing.
    with store._write() as now:
        task = store._task(int(recovery.task[1:]))
        store._append(task, "task.assign", COORDINATOR, now, {"builder": BUILDER, "reviewer": None, "team": "other"})
    assert refusal(recovery.reclaim)[0] == "claim_changed"


def test_reset_restores_the_reclaim_count(recovery):
    claim, proof = reclaim_three_times(recovery)
    recovery.expire(claim)
    assert refusal(recovery.reclaim, claim=claim, proof=proof) == ("not_allowed", "reclaim_limit")
    reset(recovery)
    claim, proof = recovery.reclaim(claim=claim, proof=proof)
    # The reset opens a fresh window of three recoveries.
    for _ in range(2):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)
    recovery.expire(claim)
    assert refusal(recovery.reclaim, claim=claim, proof=proof) == ("not_allowed", "reclaim_limit")


def test_reset_restarts_the_stale_age(recovery):
    recovery.expire(delay=DAY)
    assert refusal(recovery.reclaim) == ("not_allowed", "stale_too_old")
    reset(recovery)
    recovery.clock.advance(DAY - 1)
    claim, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == claim.id


def test_reset_age_expires_a_day_after_the_reset(recovery):
    recovery.expire(delay=DAY)
    assert refusal(recovery.reclaim) == ("not_allowed", "stale_too_old")
    reset(recovery)
    recovery.clock.advance(DAY)
    assert refusal(recovery.reclaim) == ("not_allowed", "stale_too_old")


def test_reset_from_an_earlier_stale_period_does_not_extend_a_later_one(recovery):
    recovery.expire()
    assert recovery.store.expire_due() == 1
    reset(recovery)
    claim, proof = recovery.reclaim()
    recovery.expire(claim, delay=DAY)
    assert refusal(recovery.reclaim, claim=claim, proof=proof) == ("not_allowed", "stale_too_old")


def test_review_request_after_a_reset_opens_its_own_cycle(recovery):
    claim, proof = reclaim_three_times(recovery)
    recovery.expire(claim)
    reset(recovery)
    claim, proof = recovery.reclaim(claim=claim, proof=proof)
    store = recovery.store
    request = store.review_request(BUILDER, recovery.task, claim.id, head(recovery.checkout))
    store.verdict(REVIEWER, recovery.task, request.data["commit"], "findings", "Fix this", cause=request.id)
    claim = store.renew(BUILDER, recovery.task, claim.id)
    for _ in range(3):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)
    recovery.expire(claim)
    assert refusal(recovery.reclaim, claim=claim, proof=proof) == ("not_allowed", "reclaim_limit")
