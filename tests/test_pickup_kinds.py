"""Decision and assignment obligations through real store operations."""

import pytest

from agent_board.errors import InvalidInput
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from test_pickup_kind_targets import _set_team_coordinator

CHANNEL = "#ctx-fix"


def _id(event):
    return int(event.id[2:])


def _rows(store, kind):
    return [dict(row) for row in store._db.execute("SELECT * FROM pickups WHERE kind=? ORDER BY id", (kind,))]


def _answer(board, task, claim=None):
    store = board.store
    trigger = store.post(BUILDER, task, "Which option?")
    asked = store.decision_ask(COORDINATOR, task, "Pick one", "A", ["A", "B"], cause=trigger.id,
                               claim_id=claim.id if claim else None)
    return store.decision_answer(COORDINATOR, asked.data["decision_id"], "B")


def test_ready_assignment_requires_actual_change_and_semantic_evidence(board):
    store, task = board.store, board.create()
    first, = _rows(store, "assignment")
    assert (first["target"], first["key"], first["closed_at"]) == (BUILDER, task, None)
    store.post(BUILDER, task, "Reading", cause=f'e-{first["request_id"]}')
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    with pytest.raises(InvalidInput) as unchanged:
        store.task_assign(COORDINATOR, task, builder=BUILDER)
    assert unchanged.value.details["why"] == "noop_assign"
    assert _rows(store, "assignment") == [first]
    board.clock.advance(5)
    assigned = store.task_assign(COORDINATOR, task, builder=REPLACEMENT)
    old, new = _rows(store, "assignment")
    assert old["closed_reason"] == "retargeted"
    assert (new["request_id"], new["target"]) == (_id(assigned), REPLACEMENT)
    store.claim(REPLACEMENT, task, worktree=board.replacement)
    receipt = store.read_thread(REPLACEMENT, task)[-1]
    assert _rows(store, "assignment")[-1]["pickup_event_id"] == _id(receipt)


def test_coordinator_delegation_arms_builder_and_retires_team_request(board):
    store = board.store
    task = store.create_task(COORDINATOR, CHANNEL, "Team task", reviewer=REVIEWER).task_id
    row, = _rows(store, "assignment")
    assert row["target"] == COORDINATOR
    assigned = store.task_assign(COORDINATOR, task, builder=BUILDER)
    old, new = _rows(store, "assignment")
    assert old["closed_reason"] == "retargeted"
    assert new["request_id"] == _id(assigned) and new["target"] == BUILDER


def test_reviewer_only_assign_after_pickup_leaves_assignment_closed(board):
    store, task = board.store, board.create()
    first, = _rows(store, "assignment")
    store.pickup(BUILDER, f'e-{first["request_id"]}')
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    row, = _rows(store, "assignment")
    assert row["closed_reason"] == "picked"


def test_claim_of_team_assignment_without_cause_finishes_it(board):
    store = board.store
    task = store.create_task(COORDINATOR, CHANNEL, "Team task", reviewer=REVIEWER).task_id
    store.claim(BUILDER, task, worktree=board.worktree)
    row, = _rows(store, "assignment")
    assert row["closed_reason"] == "picked"


@pytest.mark.parametrize("evidence", ["post", "review.request", "pickup"])
def test_owner_answer_arms_and_only_matching_evidence_satisfies_it(board, evidence):
    store = board.store
    task, claim = board.start()
    answer = _answer(board, task, claim)
    first, = _rows(store, "decision")
    assert (first["request_id"], first["key"], first["target"]) == (_id(answer), answer.data["decision_id"], BUILDER)
    store.decision_answer(COORDINATOR, answer.data["decision_id"], "B")
    store.post(REVIEWER, task, "Not my request", cause=answer.id)
    store.ask(BUILDER, task, f"@{REVIEWER}", "Another topic?", cause=answer.id)
    store.post(BUILDER, task, "Another topic")
    assert _rows(store, "decision") == [first]
    if evidence == "post":
        receipt = store.post(BUILDER, task, "Applying", cause=answer.id)
    elif evidence == "pickup":
        receipt = store.pickup(BUILDER, answer.id)
    else:
        receipt = store.review_request(BUILDER, task, claim.id, "abc1234")
    assert _rows(store, "decision")[0]["pickup_event_id"] == _id(receipt)


def test_second_answer_replaces_outstanding_decision_only(board):
    store = board.store
    task, claim = board.start()
    first = _answer(board, task, claim)
    second = _answer(board, task, claim)
    store.post(BUILDER, task, "Applying first", cause=first.id)
    old, new = _rows(store, "decision")
    assert old["closed_reason"] == "superseded"
    assert new["request_id"] == _id(second) and new["closed_at"] is None


def test_team_change_clears_builder_and_routes_to_new_coordinator(board):
    store, task = board.store, board.create()
    store.team_create(COORDINATOR, CHANNEL, "newteam")
    store.join("new-coord", "codex", channels=[CHANNEL], team="newteam")
    store.team_take("new-coord", CHANNEL, "newteam")
    event = store.task_assign(COORDINATOR, task, team="newteam")
    old, new = _rows(store, "assignment")
    assert old["closed_reason"] == "retargeted"
    assert new["target"] == "new-coord" and new["request_id"] == _id(event)
    assert event.data == {"builder": None, "reviewer": REVIEWER, "team": "newteam"}


@pytest.mark.parametrize("caused", [True, False])
def test_claim_always_satisfies_assignment_but_needs_cause_for_decision(board, caused):
    store, task = board.store, board.create()
    _set_team_coordinator(store, OBSERVER)
    answer = _answer(board, task)
    store.claim(BUILDER, task, worktree=board.worktree, cause=answer.id if caused else None)
    assignment, = _rows(store, "assignment")
    decision, = _rows(store, "decision")
    assert assignment["closed_reason"] == "picked"
    assert decision["target"] == BUILDER
    assert decision["pickup_event_id"] == (assignment["pickup_event_id"] if caused else None)


def test_unclaimed_assignment_and_question_are_independent_obligations(board):
    store, task = board.store, board.create()
    question = store.ask(BUILDER, task, f"@{REVIEWER}", "Any examples?")
    pending = store.open_pickups(BUILDER, CHANNEL)
    assert [(r.kind, r.target) for r in pending] == [("assignment", BUILDER), ("question", REVIEWER)]
    store.answer(REVIEWER, question.data["question_id"], "See fixture")
    remaining = store.open_pickups(BUILDER, CHANNEL)
    assert remaining == pending[:1]


def test_assignment_in_building_task_does_not_arm_new_obligation(board):
    store = board.store
    task, _ = board.start()
    first, = _rows(store, "assignment")
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    assert _rows(store, "assignment") == [first]


def test_decision_fallback_delivers_to_team_coordinator_once(board):
    store, task = board.store, board.create()
    _set_team_coordinator(store, OBSERVER)

    answer = _answer(board, task)

    decision, = _rows(store, "decision")
    assert (decision["target"], decision["closed_at"]) == (OBSERVER, None)
    assert answer.id in {item.id for item in store.inbox(OBSERVER)}
    store.ack(OBSERVER, [answer.id])
    assert store.decision_answer(COORDINATOR, answer.data["decision_id"], "B").id == answer.id
    store.post(BUILDER, task, "Unrelated note")
    assert answer.id not in {item.id for item in store.inbox(OBSERVER)}


def test_decision_self_relay_is_picked_up_at_arm_time(board):
    store, task = board.store, board.create()
    answer = _answer(board, task)

    decision, = _rows(store, "decision")
    assert (decision["target"], decision["closed_reason"], decision["pickup_event_id"]) == (
        COORDINATOR, "picked", _id(answer),
    )
    assert decision["closed_at"] == decision["armed_at"] == board.clock.now()
    assert decision["next_due"] is None and decision["wake_due"] is None
    assert answer.id not in {item.id for item in store.inbox(COORDINATOR)}


def test_route_stale_unassigned_team_without_arming_assignment(board):
    store = board.store
    task, claim = board.start()
    first, = _rows(store, "assignment")
    with store._write():
        store._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    board.clock.advance(601)

    assigned = store.task_assign(COORDINATOR, task, team="claude", claim_id=claim.id)

    assert assigned.state == "stale" and assigned.data["team"] == "claude"
    assert _rows(store, "assignment") == [first]


def test_task_done_closes_decision_and_leftover_assignment(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, "abcdef0")
    answer = _answer(board, task, claim)
    passed = store.verdict(REVIEWER, task, "abcdef0", "pass", "Ready", cause=request.id)
    # Model a residual assignment from earlier state alongside the otherwise ordinary decision.
    with store._write():
        store._db.execute(
            "UPDATE pickups SET closed_at=NULL,closed_reason=NULL,pickup_event_id=NULL WHERE kind='assignment'",
        )
    decision, = _rows(store, "decision")
    assert decision["request_id"] == _id(answer) and decision["closed_at"] is None

    store.mark_done(COORDINATOR, task, merged="abcdef1", cause=passed.id)

    for kind in ("assignment", "decision"):
        row, = _rows(store, kind)
        assert (row["closed_reason"], row["closed_at"], row["pickup_event_id"]) == (
            "done", board.clock.now(), None,
        )


@pytest.mark.parametrize("kind", ["assignment", "decision"])
@pytest.mark.parametrize("parent_name", ["helper-parent", COORDINATOR])
def test_new_pickup_kinds_copy_to_parent_except_event_author(board, kind, parent_name):
    store = board.store
    parent = store.join("helper-parent", "claude", channels=[CHANNEL], team="claude")
    store.join("helper", "claude", parent=parent)
    if parent_name == COORDINATOR:
        with store._write():
            store._db.execute("UPDATE agents SET joined_by=? WHERE name='helper'", (parent_name,))
    event = store.create_task(COORDINATOR, CHANNEL, "Helper task", builder="helper", reviewer=BUILDER)
    if kind == "decision":
        claim = store.claim("helper", event.task_id, worktree=board.worktree)
        event = _answer(board, event.task_id, claim)

    copies = [tuple(row) for row in store._db.execute(
        "SELECT parent,for_agent FROM parent_copies WHERE event_id=?", (_id(event),),
    )]
    expected = parent_name != COORDINATOR
    assert copies == ([(parent_name, "helper")] if expected else [])
    assert (event.id in {item.id for item in store.inbox(parent_name)}) == expected


def test_assignment_marker_rejects_unexpected_written_event_and_rolls_back(board, monkeypatch):
    store, task = board.store, board.create()
    original = store._append
    assignment, = _rows(store, "assignment")

    def append_with_extra_event(task_row, kind, actor, now, data, **kwargs):
        event = original(task_row, kind, actor, now, data, **kwargs)
        if kind == "task.assign":
            original(task_row, "post", actor, now, {"text": "Additional event"})
        return event

    monkeypatch.setattr(store, "_append", append_with_extra_event)
    with pytest.raises(RuntimeError, match="assignment event"):
        store.task_assign(COORDINATOR, task, builder=REPLACEMENT)

    assert store.handoff(COORDINATOR, task).builder == BUILDER
    assert _rows(store, "assignment") == [assignment]
