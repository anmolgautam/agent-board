"""Backlog stays visible without creating a claim, file reservation or assignment wake."""

import pytest

from agent_board.errors import FilesOverlap, InvalidTransition, NotAllowed
from conftest import BUILDER, COORDINATOR, REVIEWER

CHANNEL = "#ctx-fix"


def test_backlog_creation_is_visible_but_has_no_action(board):
    store = board.store
    created = store.create_task(
        COORDINATOR, CHANNEL, f"Parked work for @{BUILDER}", builder=BUILDER, initial_state="backlog",
    )
    assert created.state == "backlog"
    assert created.recipients == ()
    assert store.handoff(BUILDER, created.task_id).next_to_act is None
    assert store.task_next(BUILDER, channel=CHANNEL) == []
    with pytest.raises(InvalidTransition):
        store.claim(BUILDER, created.task_id, worktree=board.worktree)
    assert store.open_pickups(BUILDER, CHANNEL) == []
    assert store.inbox(BUILDER, task_id=created.task_id) == []
    with pytest.raises(InvalidTransition):
        store.ask(BUILDER, created.task_id, f"@{REVIEWER}", "May we discuss this now?")
    post = store.post(BUILDER, created.task_id, f"Notes for @{REVIEWER}")
    assert post.recipients == ()
    board.clock.advance(7200)
    assert store.pickup_due().processed == 0


def test_park_retires_pending_assignment_and_promote_arms_one_current_pickup(board):
    store = board.store
    task = board.create()
    created, = store.read_thread(COORDINATOR, task)
    assert [row.request for row in store.open_pickups(BUILDER, CHANNEL)] == [created.id]

    parked = store.task_set_state(COORDINATOR, task, "backlog", cause=created.id)
    assert parked.type == "task.parked"
    assert parked.state == "backlog"
    assert parked.recipients == ()
    assert store.open_pickups(BUILDER, CHANNEL) == []
    assert store.inbox(BUILDER, task_id=task) == []
    assert store.task_next(BUILDER, channel=CHANNEL) == []

    promoted = store.task_set_state(COORDINATOR, task, "ready", cause=parked.id)
    assert (promoted.type, promoted.state) == ("task.promoted", "ready")
    assert store.task_set_state(COORDINATOR, task, "ready", cause=parked.id) == promoted
    assert [row.request for row in store.open_pickups(BUILDER, CHANNEL)] == [promoted.id]
    assert [item.id for item in store.task_next(BUILDER, channel=CHANNEL)] == [task]
    assert store.pickup(BUILDER, promoted.id).type == "pickup"


def test_only_channel_lead_can_park_or_promote(board):
    store = board.store
    task = board.create()
    created, = store.read_thread(COORDINATOR, task)
    with pytest.raises(NotAllowed):
        store.task_set_state(BUILDER, task, "backlog", cause=created.id)
    parked = store.task_set_state(COORDINATOR, task, "backlog", cause=created.id)
    with pytest.raises(NotAllowed):
        store.task_set_state(BUILDER, task, "ready", cause=parked.id)
    assert store.handoff(BUILDER, task).state == "backlog"


def test_parking_requires_unclaimed_ready_and_no_open_question(board):
    store = board.store
    active, _ = board.start()
    with pytest.raises(InvalidTransition):
        store.task_set_state(COORDINATOR, active, "backlog")
    ready = board.create()
    question = store.ask(BUILDER, ready, f"@{REVIEWER}", "Confirm the acceptance test?")
    with pytest.raises(InvalidTransition):
        store.task_set_state(COORDINATOR, ready, "backlog", cause=question.id)
    assert store.handoff(COORDINATOR, ready).state == "ready"


def test_backlog_does_not_reserve_files_and_promotion_checks_overlap(board):
    store = board.store
    owned = ["src/example.py"]
    parked = store.create_task(
        COORDINATOR, CHANNEL, "Deferred change", builder=BUILDER, initial_state="backlog", owned_files=owned,
    )
    ready = store.create_task(COORDINATOR, CHANNEL, "Ready replacement", builder=BUILDER, owned_files=owned)
    store.claim(BUILDER, ready.task_id, worktree=board.worktree)
    with pytest.raises(FilesOverlap):
        store.task_set_state(COORDINATOR, parked.task_id, "ready", cause=parked.id)
    assert store.handoff(COORDINATOR, parked.task_id).state == "backlog"


def test_planned_builder_can_move_teams(board):
    store = board.store
    planned = store.create_task(
        COORDINATOR, CHANNEL, "Plan work for the old team", builder=BUILDER, initial_state="backlog",
    )
    store.team_create(COORDINATOR, CHANNEL, "destination")
    ready = store.create_task(COORDINATOR, CHANNEL, "Work for the destination team", team="destination")
    store.task_assign(COORDINATOR, ready.task_id, builder=BUILDER)
    assert store.handoff(BUILDER, ready.task_id).builder == BUILDER
    assert store.handoff(COORDINATOR, planned.task_id).state == "backlog"


def test_planned_builder_can_archive(board):
    from agent_board import store_archive

    store = board.store
    helper = "codex-builder-parked"
    store.join(helper, "codex", channels=[CHANNEL], team="claude")
    with store._write():
        store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (BUILDER, helper))
    store.create_task(COORDINATOR, CHANNEL, "Deferred helper work", builder=helper, initial_state="backlog")
    board.clock.advance(7 * 3600)
    store_archive.check_may_archive(store._db, "owner", helper)
    roster = store.who(COORDINATOR, CHANNEL, include_archived=True)
    assert next(agent for agent in roster.agents if agent.name == helper).archived


def test_planned_builder_is_available_on_the_idle_roster(board):
    import json

    from agent_board import store_roster

    store = board.store
    helper = "codex-builder-available"
    store.join(helper, "codex", channels=[CHANNEL], team="claude")
    store.create_task(COORDINATOR, CHANNEL, "Deferred helper work", builder=helper, initial_state="backlog")
    ready = store_roster.read(store._db, COORDINATOR, json.dumps([CHANNEL]), now=board.clock.now())
    assert helper in ready.builders
