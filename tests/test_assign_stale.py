"""The lead's task assign picks one store action by the task's visible state."""

import shutil
import sqlite3
from contextlib import closing

import pytest

from agent_board import store_tasks
from agent_board.errors import BoardError
from agent_board.store_repo import head
from conftest import BUILDER, COORDINATOR, OWNER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git

from test_reclaim_store import CHANNEL, DAY, OTHER_REVIEWER, recovery as recovery


NEXT = "destination"


def assign(store, task, *, actor=COORDINATOR, builder=None, reviewer=None, team=None, **options):
    return store_tasks.assign(store, actor, task, builder, reviewer, team, None, **options)


def denied(code, call, *args, **kwargs):
    with pytest.raises(BoardError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code
    return caught.value.details


def snapshot(recovery):
    store = recovery.store
    rows = store._db.execute(
        "SELECT id,agent,superseded,lease_until FROM claims WHERE task_id=? ORDER BY id", (int(recovery.task[1:]),),
    ).fetchall()
    return [event.id for event in store.read_thread(OWNER, recovery.task, limit=50)], [tuple(row) for row in rows]


def unchanged(recovery, call, code, why=None, reason=None):
    """Refuse, write nothing, and name the reason."""
    before = snapshot(recovery)
    details = denied(code, call)
    assert snapshot(recovery) == before
    if why is not None:
        assert details.get("why") == why
    if reason is not None:
        assert details.get("reason") == reason
    return details


def stale(recovery):
    """Expire the claim and return the stale event id a lead would cite."""
    recovery.expire()
    assert recovery.store.expire_due() == 1
    return recovery.events("state.stale")[-1].id


def live_claims(recovery):
    return recovery.store._db.execute(
        "SELECT agent FROM claims WHERE task_id=? AND superseded=0", (int(recovery.task[1:]),),
    ).fetchall()


# Ready and active states


def test_ready_new_builder_is_assigned_and_pickup_rearmed(recovery):
    store = recovery.store
    task = store.create_task(COORDINATOR, CHANNEL, "Second task", builder=BUILDER, reviewer=REVIEWER).task_id
    event = assign(store, task, builder=REPLACEMENT)
    assert (event.type, event.data["builder"]) == ("task.assign", REPLACEMENT)
    assert "recovery" not in event.data
    assert event in store.inbox(REPLACEMENT)
    assert store.pickup(REPLACEMENT, event.id).cause == event.id


def test_ready_same_builder_refuses_as_noop_and_writes_nothing(recovery):
    store = recovery.store
    task = store.create_task(COORDINATOR, CHANNEL, "Second task", builder=BUILDER, reviewer=REVIEWER).task_id
    events = [event.id for event in store.read_thread(OWNER, task)]
    assert denied("invalid_input", assign, store, task, builder=BUILDER)["why"] == "noop_assign"
    assert denied("invalid_input", assign, store, task, reviewer=REVIEWER)["why"] == "noop_assign"
    assert denied("invalid_input", assign, store, task, builder=BUILDER, reviewer=REVIEWER)["why"] == "noop_assign"
    assert [event.id for event in store.read_thread(OWNER, task)] == events


def test_ready_team_equal_to_current_refuses_as_noop(recovery):
    store = recovery.store
    task = store.create_task(COORDINATOR, CHANNEL, "Second task", builder=BUILDER, reviewer=REVIEWER).task_id
    team = store.handoff(OWNER, task).team
    events = [event.id for event in store.read_thread(OWNER, task)]
    assert denied("invalid_input", assign, store, task, team=team)["why"] == "noop_assign"
    assert [event.id for event in store.read_thread(OWNER, task)] == events


@pytest.mark.parametrize("builder", [BUILDER, REPLACEMENT])
def test_live_claim_refuses_any_builder_as_active(recovery, builder):
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, builder=builder),
              "invalid_transition", why="builder_active")


@pytest.mark.parametrize("builder", [BUILDER, REPLACEMENT])
def test_review_pauses_the_builder(recovery, builder):
    store = recovery.store
    store.review_request(BUILDER, recovery.task, recovery.claim.id, head(recovery.checkout))
    unchanged(recovery, lambda: assign(store, recovery.task, builder=builder),
              "invalid_transition", why="builder_paused")


def test_closed_task_refuses(recovery):
    store = recovery.store
    store.task_cancel(COORDINATOR, recovery.task, "Superseded")
    unchanged(recovery, lambda: assign(store, recovery.task, builder=REPLACEMENT), "invalid_transition")


# Stale forms


def test_stale_same_builder_is_a_recovery_reset(recovery):
    cause = stale(recovery)
    event = assign(recovery.store, recovery.task, builder=BUILDER, cause=cause)
    assert event.type == "task.assign" and event.cause == cause
    assert event.data["recovery"] == "reset"
    assert (event.data["builder"], event.data["team"]) == (BUILDER, recovery.handoff().team)
    handoff = recovery.handoff()
    assert (handoff.state, handoff.claim_id, handoff.builder) == ("stale", recovery.claim.id, BUILDER)
    assert recovery.events("claim.lost") == [] and recovery.events("task.move") == []
    # A retry with the same cause returns the saved result and writes nothing.
    assert assign(recovery.store, recovery.task, builder=BUILDER, cause=cause) == event
    assert len(recovery.events("task.assign")) == 1
    claim, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == claim.id


def test_stale_reset_after_three_reclaims_and_a_day_lets_the_holder_reclaim(recovery):
    claim, proof = recovery.claim, recovery.proof
    for _ in range(3):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)
    recovery.expire(claim, delay=2 * DAY)
    refused = denied("not_allowed", recovery.reclaim, claim=claim, proof=proof)
    assert refused["reason"] == "stale_too_old"
    cause = recovery.events("state.stale")[-1].id
    assign(recovery.store, recovery.task, builder=BUILDER, cause=cause)
    fresh, _ = recovery.reclaim(claim=claim, proof=proof)
    assert recovery.handoff().claim_id == fresh.id
    assert recovery.handoff().state == "building"


def test_stale_other_builder_hands_over_within_the_team(recovery):
    store = recovery.store
    cause = stale(recovery)
    team = recovery.handoff().team
    moved = assign(store, recovery.task, builder=REPLACEMENT, cause=cause)
    assert moved.type == "task.move" and moved.cause == cause
    assert (moved.data["team"], moved.data["old_team"]) == (team, team)
    assert (moved.data["builder"], moved.data["old_builder"]) == (REPLACEMENT, BUILDER)
    assert (moved.data["retired_claim"], moved.data["head"]) == (recovery.claim.id, head(recovery.checkout))
    lost, = recovery.events("claim.lost")
    assert lost.data["claim_id"] == recovery.claim.id
    handoff = recovery.handoff()
    assert (handoff.state, handoff.builder, handoff.team, handoff.claim_id) == ("ready", REPLACEMENT, team, None)
    assert moved in store.inbox(REPLACEMENT)
    # The old holder cannot recover the retired claim.
    denied("claim_changed", recovery.reclaim)
    assert assign(store, recovery.task, builder=REPLACEMENT, cause=cause) == moved


def test_handover_claim_must_contain_the_old_head(recovery, tmp_path):
    store = recovery.store
    older = add_worktree(recovery.checkout, tmp_path / "older")
    init_committed_git(recovery.checkout)
    cause = stale(recovery)
    moved = assign(store, recovery.task, builder=REPLACEMENT, cause=cause)
    assert moved.data["head"] == head(recovery.checkout) != head(older)
    denied("claim_changed", store.claim, REPLACEMENT, recovery.task, worktree=older)
    denied("not_allowed", store.claim, REPLACEMENT, recovery.task, worktree=recovery.checkout)
    descendant = add_worktree(recovery.checkout, tmp_path / "descendant")
    claim = store.claim(REPLACEMENT, recovery.task, worktree=descendant, cause=moved.id)
    assert recovery.handoff().claim_id == claim.id
    assert [row["agent"] for row in live_claims(recovery)] == [REPLACEMENT]
    # The old holder is refused once the new builder holds the task.
    denied("claim_changed", recovery.reclaim)
    assert recovery.handoff().claim_id == claim.id


def test_stale_same_builder_restart_moves_within_the_team(recovery, tmp_path):
    store = recovery.store
    cause = stale(recovery)
    team = recovery.handoff().team
    moved = assign(store, recovery.task, builder=BUILDER, restart=True, cause=cause)
    assert moved.type == "task.move"
    assert (moved.data["team"], moved.data["builder"], moved.data["retired_claim"]) == (team, BUILDER, recovery.claim.id)
    assert recovery.handoff().state == "ready"
    # The restarted builder needs a fresh checkout that starts from the old head.
    denied("not_allowed", store.claim, BUILDER, recovery.task, worktree=recovery.checkout)
    fresh = add_worktree(recovery.checkout, tmp_path / "fresh")
    claim = store.claim(BUILDER, recovery.task, worktree=fresh, cause=moved.id)
    assert claim.agent == BUILDER and recovery.handoff().claim_base == moved.data["head"]


def test_stale_team_moves_to_another_team(recovery):
    store = recovery.store
    store.team_create(COORDINATOR, CHANNEL, NEXT)
    cause = stale(recovery)
    moved = assign(store, recovery.task, team=NEXT, cause=cause)
    assert moved.type == "task.move" and moved.data["team"] == NEXT
    assert moved.data["retired_claim"] == recovery.claim.id
    assert recovery.handoff().team == NEXT and recovery.handoff().state == "ready"


def test_stale_unreadable_checkout_refuses_and_writes_nothing(recovery):
    cause = stale(recovery)
    shutil.rmtree(recovery.checkout)
    for options in ({"builder": REPLACEMENT}, {"builder": BUILDER, "restart": True}):
        unchanged(recovery, lambda options=options: assign(recovery.store, recovery.task, cause=cause, **options),
                  "claim_changed", why="source_unreadable")
    assert recovery.handoff().claim_id == recovery.claim.id


@pytest.mark.parametrize("options", [{"builder": BUILDER}, {"builder": REPLACEMENT}, {"team": NEXT}])
def test_stale_forms_need_a_cause(recovery, options):
    recovery.store.team_create(COORDINATOR, CHANNEL, NEXT)
    stale(recovery)
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, **options),
              "invalid_input", why="cause_required")


@pytest.mark.parametrize("options", [{"builder": BUILDER}, {"builder": REPLACEMENT}])
def test_team_coordinator_cannot_route_a_stale_task(recovery, options):
    store = recovery.store
    team = recovery.handoff().team
    holder, generation = store._db.execute(
        "SELECT coordinator,generation FROM teams WHERE channel=? AND name=?", (CHANNEL, team),
    ).fetchone()
    store.team_take(REPLACEMENT, CHANNEL, team, replace=True, expect=f"{holder}:{generation}")
    cause = stale(recovery)
    unchanged(recovery, lambda: assign(store, recovery.task, actor=REPLACEMENT, cause=cause, **options),
              "not_allowed", reason="not_lead")


def test_stale_reviewer_change_keeps_the_claim(recovery):
    store = recovery.store
    store.join(OTHER_REVIEWER, "claude", channels=[CHANNEL], team=recovery.handoff().team)
    stale(recovery)
    event = assign(store, recovery.task, reviewer=OTHER_REVIEWER)
    assert event.type == "task.assign" and "recovery" not in event.data
    assert recovery.handoff().claim_id == recovery.claim.id


# Pinned flag combinations


@pytest.mark.parametrize("is_stale", [False, True])
def test_restart_with_another_builder_refuses(recovery, is_stale):
    cause = stale(recovery) if is_stale else recovery.events("task.create")[0].id
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, builder=REPLACEMENT, restart=True, cause=cause),
              "invalid_input", why="restart_same_builder")


@pytest.mark.parametrize("is_stale", [False, True])
def test_restart_with_team_refuses(recovery, is_stale):
    recovery.store.team_create(COORDINATOR, CHANNEL, NEXT)
    cause = stale(recovery) if is_stale else recovery.events("task.create")[0].id
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, builder=BUILDER, team=NEXT, restart=True,
                                       cause=cause),
              "invalid_input", why="restart_with_team")


@pytest.mark.parametrize("is_stale", [False, True])
def test_restart_without_builder_refuses(recovery, is_stale):
    cause = stale(recovery) if is_stale else recovery.events("task.create")[0].id
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, reviewer=REVIEWER, restart=True, cause=cause),
              "invalid_input", why="restart_needs_builder")


def test_restart_on_a_task_that_is_not_stale_refuses(recovery):
    cause = recovery.events("task.create")[0].id
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, builder=BUILDER, restart=True, cause=cause),
              "invalid_transition", why="restart_not_stale")


def test_restart_on_a_ready_task_refuses(recovery):
    store = recovery.store
    task = store.create_task(COORDINATOR, CHANNEL, "Second task", builder=BUILDER, reviewer=REVIEWER).task_id
    cause = store.read_thread(OWNER, task)[0].id
    assert denied("invalid_transition", assign, store, task, builder=BUILDER, restart=True,
                  cause=cause)["why"] == "restart_not_stale"


def test_stale_team_equal_to_current_refuses(recovery):
    cause = stale(recovery)
    team = recovery.handoff().team
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, team=team, cause=cause),
              "invalid_input", why="same_team")
    unchanged(recovery, lambda: assign(recovery.store, recovery.task, team=team, builder=REPLACEMENT, cause=cause),
              "invalid_input", why="same_team")


# Compare-and-set


def test_expected_state_and_claim_fence_the_assign(recovery):
    store = recovery.store
    cause = stale(recovery)
    unchanged(recovery, lambda: assign(store, recovery.task, builder=BUILDER, cause=cause, expected_state="building"),
              "claim_changed")
    unchanged(recovery, lambda: assign(store, recovery.task, builder=BUILDER, cause=cause, expected_state="stale",
                                       expected_claim="c-999"),
              "claim_changed")
    event = assign(store, recovery.task, builder=BUILDER, cause=cause, expected_state="stale",
                   expected_claim=recovery.claim.id)
    assert event.data["recovery"] == "reset"


def test_expected_state_reads_an_expired_lease_as_stale(recovery):
    recovery.expire()
    cause = recovery.events("task.create")[0].id
    # No sweep has run; the write itself sees the lease expired.
    event = assign(recovery.store, recovery.task, builder=BUILDER, cause=cause, expected_state="stale",
                   expected_claim=recovery.claim.id)
    assert event.data["recovery"] == "reset"


def test_expected_claim_fences_a_ready_assign(recovery):
    store = recovery.store
    task = store.create_task(COORDINATOR, CHANNEL, "Second task", builder=BUILDER, reviewer=REVIEWER).task_id
    denied("claim_changed", assign, store, task, builder=REPLACEMENT, expected_state="ready",
           expected_claim=recovery.claim.id)
    denied("claim_changed", assign, store, task, builder=REPLACEMENT, expected_state="building")
    assert assign(store, task, builder=REPLACEMENT, expected_state="ready").data["builder"] == REPLACEMENT


def test_lead_handover_then_new_claim_then_old_holder_reclaim(recovery):
    store = recovery.store
    cause = stale(recovery)
    moved = assign(store, recovery.task, builder=REPLACEMENT, cause=cause)
    claim = store.claim(REPLACEMENT, recovery.task, worktree=recovery.replacement, cause=moved.id)
    denied("claim_changed", recovery.reclaim)
    assert recovery.handoff().claim_id == claim.id
    with closing(sqlite3.connect(recovery.database)) as db:
        assert db.execute("SELECT count(*) FROM claims WHERE superseded=0").fetchone()[0] == 1
