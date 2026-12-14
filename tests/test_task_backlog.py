"""Backlog stays visible without creating a claim, file reservation or assignment wake."""

import pytest

from agent_board import store_roster, store_transfer

from agent_board.errors import FilesOverlap, InvalidTransition, NotAllowed, NotInTeam
from conftest import BUILDER, COORDINATOR, REPLACEMENT, REVIEWER, init_committed_git
from helpers_server import http_board  # noqa: F401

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
    post = store.post(BUILDER, created.task_id, "Notes for later")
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
    ready = store.create_task(COORDINATOR, CHANNEL, "Ready replacement", builder=BUILDER, owned_files=owned)
    store.claim(BUILDER, ready.task_id, worktree=board.worktree)
    parked = store.create_task(
        COORDINATOR, CHANNEL, "Deferred change", builder=BUILDER, initial_state="backlog", owned_files=owned,
    )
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

    store = board.store
    helper = "codex-builder-available"
    store.join(helper, "codex", channels=[CHANNEL], team="claude")
    store.create_task(COORDINATOR, CHANNEL, "Deferred helper work", builder=helper, initial_state="backlog")
    ready = store_roster.read(store._db, COORDINATOR, json.dumps([CHANNEL]), now=board.clock.now())
    assert helper in ready.builders


def test_replace_a_planned_builder_who_moved_teams_then_promote(board):
    store = board.store
    parked = store.create_task(COORDINATOR, CHANNEL, "Planned work", builder=BUILDER, initial_state="backlog")
    store.team_create(COORDINATOR, CHANNEL, "destination")
    destination = store.create_task(COORDINATOR, CHANNEL, "Start on destination", team="destination")
    store.task_assign(COORDINATOR, destination.task_id, builder=BUILDER)

    with pytest.raises(NotInTeam):
        store.task_set_state(COORDINATOR, parked.task_id, "ready", cause=parked.id)
    assigned = store.task_assign(COORDINATOR, parked.task_id, builder=REPLACEMENT, cause=parked.id)
    assert (assigned.state, assigned.recipients) == ("backlog", ())
    assert not any(row.subject == parked.task_id for row in store.open_pickups(REPLACEMENT, CHANNEL))
    assert not any(task.id == parked.task_id for task in store.task_next(REPLACEMENT, channel=CHANNEL))
    promoted = store.task_set_state(COORDINATOR, parked.task_id, "ready", cause=assigned.id)
    assert [row.request for row in store.open_pickups(REPLACEMENT, CHANNEL) if row.subject == parked.task_id] == [promoted.id]


def test_route_a_parked_task_with_a_conflicting_path(board):
    store = board.store
    ready = store.create_task(COORDINATOR, CHANNEL, "Already in motion", builder=BUILDER, owned_files=["same.py"])
    store.claim(BUILDER, ready.task_id, worktree=board.worktree)
    parked = store.create_task(COORDINATOR, CHANNEL, "Later in another team", owned_files=["same.py"], initial_state="backlog")
    store.team_create(COORDINATOR, CHANNEL, "destination")
    routed = store.task_assign(COORDINATOR, parked.task_id, team="destination", builder=REPLACEMENT, cause=parked.id)
    assert (routed.state, routed.data["team"], routed.recipients) == ("backlog", "destination", ())
    assert store.open_pickups(REPLACEMENT, CHANNEL) == []
    with pytest.raises(FilesOverlap):
        store.task_set_state(COORDINATOR, parked.task_id, "ready", cause=routed.id)


def test_move_stays_parked_and_keeps_the_source_claim_for_promotion(board):
    store = board.store
    init_committed_git(board.worktree)
    started, claim = board.start()
    board.clock.advance(601)
    store.expire_due()
    cause = store.read_thread(COORDINATOR, started)[-1].id
    store.team_create(COORDINATOR, CHANNEL, "intermediate")
    store.team_create(COORDINATOR, CHANNEL, "destination")
    store.join("codex-builder-destination", "codex", channels=[CHANNEL], team="destination")
    first_move = store.task_move(COORDINATOR, started, team="intermediate", cause=cause)
    assert first_move.data["head"] is not None
    parked = store.task_set_state(COORDINATOR, started, "backlog", cause=first_move.id)

    moved = store.task_move(COORDINATOR, started, team="destination", cause=parked.id, builder="codex-builder-destination")
    assert (moved.state, moved.recipients) == ("backlog", ())
    assert moved.data["head"] == first_move.data["head"]
    assert moved.data["source_claim"] == claim.id
    assert store.open_pickups("codex-builder-destination", CHANNEL) == []

    promoted = store.task_set_state(COORDINATOR, started, "ready", cause=moved.id)
    assert [row.request for row in store.open_pickups("codex-builder-destination", CHANNEL)] == [promoted.id]
    with store._read():
        pending = store_transfer.pending_move(store, store._task(int(started[1:])))
    assert pending is not None and pending.head == moved.data["head"]


def test_parking_retires_old_deliveries_without_erasing_history(board):
    store = board.store
    task = board.create()
    unrelated = board.create()
    other = store.post(COORDINATOR, unrelated, f"@{BUILDER} keep this notice")
    mention = store.post(COORDINATOR, task, f"@{BUILDER} @{REVIEWER} read before parking")
    ask = store.ask(BUILDER, task, f"@{REVIEWER}", "Is this plan settled?")
    answer = store.answer(REVIEWER, ask.data["question_id"], "Yes.")
    assert {mention.id, answer.id} <= {event.id for event in store.inbox(BUILDER, task_id=task)}
    assert mention.id in {event.id for event in store.inbox(REVIEWER, task_id=task)}

    parked = store.task_set_state(COORDINATOR, task, "backlog", cause=answer.id)
    assert store.inbox(BUILDER, task_id=task) == []
    assert store.inbox(REVIEWER, task_id=task) == []
    assert other.id in {event.id for event in store.inbox(BUILDER, task_id=unrelated)}
    assert {mention.id, answer.id} <= {event.id for event in store.read_thread(BUILDER, task)}
    promoted = store.task_set_state(COORDINATOR, task, "ready", cause=parked.id)
    assert [event.id for event in store.inbox(BUILDER, task_id=task)] == [promoted.id]


def test_wait_hides_legacy_unread_parked_deliveries_as_actions_and_info(board):
    store = board.store
    task = board.create()
    post = store.post(COORDINATOR, task, f"@{BUILDER} parked notice")
    store.task_set_state(COORDINATOR, task, "backlog", cause=post.id)
    with store._write():
        # An earlier board could leave a pre-park mention unread.
        store._db.execute("UPDATE inbox SET acked_at=NULL WHERE agent=? AND event_id=?", (BUILDER, int(post.id[2:])))
    assert post.id in {event.id for event in store.inbox(BUILDER, task_id=task)}
    assert post.id not in {event.id for event in store.pending_actions(BUILDER)}
    assert post.id not in {entry.event.id for entry in store.wait_page(BUILDER)}


def test_parked_plans_leave_idle_roster_receipts_until_promotion(board):
    store = board.store
    first = store.classified_page(COORDINATOR, show_once=True).roster
    assert BUILDER in first.builders
    receipts = store_roster.BuilderReceipts(first.through)
    receipts.record(store, first)

    planned = store.create_task(COORDINATOR, CHANNEL, "Build later", initial_state="backlog", builder=BUILDER)
    still_idle = store.classified_page(COORDINATOR, show_once=True, shown_builders=receipts).roster
    assert BUILDER not in still_idle.builders

    promoted = store.task_set_state(COORDINATOR, planned.task_id, "ready", cause=planned.id)
    store.task_set_state(COORDINATOR, planned.task_id, "backlog", cause=promoted.id)
    idle_again = store.classified_page(COORDINATOR, show_once=True, shown_builders=receipts).roster
    assert BUILDER in idle_again.builders


def test_parked_mentions_reach_only_the_named_agent_in_directed_listen(http_board):
    planned = http_board.ok(
        "POST", "/tasks", as_agent=COORDINATOR,
        body={**http_board.task_body(), "initial_state": "backlog"},
    )
    task = planned["task_id"]
    route = f"/tasks/{task}"
    wait = {"mode": "directed", "timeout": 0}
    quiet = http_board.ok("POST", route + "/post", as_agent=COORDINATOR, body={"text": "For later."})
    assert quiet["recipients"] == []
    assert http_board.ok("POST", "/wait", as_agent=REVIEWER, body=wait).get("timeout")
    sent = http_board.ok(
        "POST", route + "/post", as_agent=COORDINATOR, body={"text": f"@{REVIEWER} check this later. @unknown-person"},
    )
    assert sent["recipients"] == [REVIEWER]
    assert sent["data"]["unmatched_mentions"] == ["unknown-person"]
    notice, = http_board.ok("POST", "/wait", as_agent=REVIEWER, body=wait)["entries"]
    assert (notice["id"], notice["delivery"]) == (sent["id"], "action")
    assert http_board.ok("POST", "/wait", as_agent=BUILDER, body=wait).get("timeout")

    promoted = http_board.ok(
        "POST", route + "/state", as_agent=COORDINATOR, body={"state": "ready", "cause": sent["id"]},
    )
    assignment, = http_board.ok("POST", "/wait", as_agent=BUILDER, body=wait)["entries"]
    assert (assignment["id"], assignment["delivery"]) == (promoted["id"], "action")
