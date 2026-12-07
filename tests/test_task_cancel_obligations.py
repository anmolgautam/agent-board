"""Cancellation retires only the cancelled task's active obligations."""

import json

import pytest

from agent_board.errors import InvalidTransition
from agent_board.store_presence import _claims
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER

CHANNEL = "#ctx-fix"


def _id(event):
    return int(event.id[2:])


def _pickup_id(store, request):
    return store._db.execute("SELECT id FROM pickups WHERE request_id=?", (_id(request),)).fetchone()[0]


def _cancel_obligations(store, task):
    from agent_board.store_task_close import close_obligations

    task_id = int(task[1:])
    with store._write() as now:
        store._db.execute("UPDATE tasks SET state='cancelled', resume_state=NULL WHERE id=?", (task_id,))
        close_obligations(store, task_id, now)


def test_cancel_closes_open_pickups_and_only_the_tasks_reserved_wakes(board):
    store = board.store
    task, claim = board.start()
    old_review = store.review_request(BUILDER, task, claim.id, "abc1234")
    review = store.review_request(BUILDER, task, claim.id, "abc1235")
    question = store.ask(BUILDER, task, "lead", "Archived question?")
    decision = board.question(task, claim)
    room = store.sidebar_rooms([CHANNEL])[CHANNEL]
    other = store.ask(REVIEWER, room, BUILDER, "Unrelated open question?")
    old_id, review_id, question_id, other_id = [
        _pickup_id(store, request) for request in (old_review, review, question, other)
    ]
    with store._write() as now:
        store._db.executemany(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,?)",
            [
                (old_id, "W", REVIEWER, now, "reserved"),
                (review_id, "W", REVIEWER, now, "reserved"),
                (review_id, "1", REVIEWER, now, "dispatching"),
                (question_id, "W", COORDINATOR, now, "sent"),
                (other_id, "W", BUILDER, now, "reserved"),
                (None, "H", BUILDER, now, "reserved"),
            ],
        )
    _cancel_obligations(store, task)

    assert [row.request for row in store.open_pickups(COORDINATOR, CHANNEL)] == [other.id]
    assert store._db.execute(
        "SELECT closed_reason FROM pickups WHERE id=?", (old_id,),
    ).fetchone()[0] == "superseded"
    assert [tuple(row) for row in store._db.execute(
        "SELECT closed_reason,closed_at,next_due,wake_due FROM pickups WHERE id IN (?,?) ORDER BY id",
        (review_id, question_id),
    )] == [("done", board.clock.now(), None, None)] * 2
    assert [row[0] for row in store._db.execute("SELECT state FROM wake_attempts ORDER BY id")] == [
        "cancelled", "cancelled", "dispatching", "sent", "reserved", "reserved",
    ]
    board.clock.advance(600)
    attempted = []

    def reserve(_db, pickup_id, *_):
        attempted.append(pickup_id)

    assert store.pickup_due(reserve=reserve).nudges == 1
    assert attempted == [other_id]
    assert {review.id, question.id, decision.id} <= {event.id for event in store.read_thread(BUILDER, task)}


def test_cancelled_task_keeps_questions_and_decisions_without_active_delivery(board):
    store = board.store
    task, claim = board.start()
    question = store.ask(BUILDER, task, "lead", "Archived question?")
    decision = board.question(task, claim)
    assert [event.id for event in store.owner_decisions("owner")] == [decision.id]
    _cancel_obligations(store, task)

    assert store.owner_decisions("owner") == []
    assert store._db.execute(
        "SELECT answer_event_id FROM questions WHERE ask_event_id=?", (_id(question),),
    ).fetchone()[0] is None
    assert store._db.execute(
        "SELECT answer_event_id FROM decisions WHERE ask_event_id=?", (_id(decision),),
    ).fetchone()[0] is None
    with pytest.raises(InvalidTransition):
        store.ask(BUILDER, task, "lead", "A new question?")
    with pytest.raises(InvalidTransition):
        store.answer(COORDINATOR, question.data["question_id"], "New answer")
    with pytest.raises(InvalidTransition):
        store.decision_ask(COORDINATOR, task, "New decision?", "yes", ["yes", "no"], cause=question.id)
    with pytest.raises(InvalidTransition):
        store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")

    store.coordinator_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    assert {question.id, decision.id}.isdisjoint(event.id for event in store.inbox(OBSERVER))
    assert {question.id, decision.id} <= {event.id for event in store.read_thread(OBSERVER, task)}


def test_cancelled_review_preserves_its_pointer_but_refuses_new_verdict(board):
    store = board.store
    task, claim = board.start()
    review = store.review_request(BUILDER, task, claim.id, "abc1234")
    _cancel_obligations(store, task)

    assert store.handoff(REVIEWER, task).review_request_id == review.id
    assert _claims(store._db, json.dumps([[CHANNEL, BUILDER]]), board.clock.now()) == {}
    with pytest.raises(InvalidTransition):
        store.review_request(BUILDER, task, claim.id, "abc1235")
    with pytest.raises(InvalidTransition):
        store.verdict(REVIEWER, task, "abc1234", "pass", "Reviewed", cause=review.id)
