"""Live role resolution and explicit receipts for assignments and owner answers."""

import pytest

from agent_board.errors import InvalidInput, NotAllowed
from agent_board.store_pickup_read import target_for
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER

CHANNEL = "#ctx-fix"


def _number(event):
    return int(event.id[2:])


def _set_team_coordinator(store, actor):
    holder, generation = store._db.execute(
        "SELECT coordinator,generation FROM teams WHERE channel=? AND name='claude'", (CHANNEL,),
    ).fetchone()
    store.team_take(actor, CHANNEL, "claude", replace=True, expect=f"{holder}:{generation}")


def _obligation(store, request, kind, key):
    # Reuse the armed row, or seed it when a projection fixture has no open obligation.
    request_id = _number(request)
    subject_id = int(request.task_id[1:])
    with store._write() as now:
        store._db.execute(
            """INSERT INTO pickups(request_id,thread_id,kind,key,armed_at)
               VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (request_id, subject_id, kind, key, now),
        )
    return store._db.execute(
        "SELECT id FROM pickups WHERE request_id=? AND closed_at IS NULL", (request_id,),
    ).fetchone()[0]


def test_assignment_projection_tracks_team_handover_and_named_builder(board):
    store = board.store
    _set_team_coordinator(store, OBSERVER)
    request = store.create_task(COORDINATOR, CHANNEL, "Route this", team="claude")
    pickup_id = _obligation(store, request, "assignment", request.task_id)
    assert target_for(store._db, pickup_id) == OBSERVER
    assert store.open_pickups(COORDINATOR, CHANNEL)[0].target == OBSERVER

    _set_team_coordinator(store, REVIEWER)
    assert target_for(store._db, pickup_id) == REVIEWER
    assert store.open_pickups(COORDINATOR, CHANNEL)[0].target == REVIEWER
    with pytest.raises(NotAllowed):
        store.pickup(OBSERVER, request.id)

    bound = store.create_task(COORDINATOR, CHANNEL, "Bound assignment", builder=BUILDER, team="claude")
    bound_pickup = _obligation(store, bound, "assignment", bound.task_id)
    assert target_for(store._db, bound_pickup) == BUILDER


def test_decision_projection_prefers_claim_then_coordinator_then_lead(board):
    store = board.store
    task, claim = board.start()
    _set_team_coordinator(store, OBSERVER)
    ask = board.question(task, claim)
    answer = store.decision_answer(COORDINATOR, ask.data["decision_id"], "overall")
    pickup_id = _obligation(store, answer, "decision", ask.data["decision_id"])
    assert target_for(store._db, pickup_id) == BUILDER
    with store._write():
        store._db.execute("UPDATE claims SET superseded=1 WHERE task_id=?", (int(task[1:]),))
    assert target_for(store._db, pickup_id) == OBSERVER
    with store._write():
        store._db.execute("UPDATE teams SET coordinator=NULL WHERE channel=? AND name='claude'", (CHANNEL,))
    assert target_for(store._db, pickup_id) == COORDINATOR


@pytest.mark.parametrize("kind", ["assignment", "decision"])
def test_explicit_non_review_receipt_is_commitless_scoped_and_idempotent(board, kind):
    store = board.store
    if kind == "assignment":
        request = store.create_task(COORDINATOR, CHANNEL, "Bound assignment", builder=BUILDER)
        key = request.task_id
    else:
        task, claim = board.start()
        ask = board.question(task, claim)
        key = ask.data["decision_id"]
        request = store.decision_answer(COORDINATOR, key, "overall")
    pickup_id = _obligation(store, request, kind, key)
    with store._write() as now:
        nudge = store._write_event(
            int(request.task_id[1:]), "pickup.nudge", None, request.state, now,
            {"request": request.id}, {OBSERVER}, cause=_number(request),
        )
        store._db.execute(
            "INSERT INTO pickup_nudges(pickup_id,stage,event_id) VALUES (?,1,?)", (pickup_id, _number(nudge)),
        )

    with pytest.raises(InvalidInput, match="Only review pickups accept a commit"):
        store.pickup(BUILDER, request.id, commit="abc1234")
    with pytest.raises(NotAllowed):
        store.pickup(REVIEWER, request.id)

    receipt = store.pickup(BUILDER, request.id)
    assert (receipt.type, receipt.cause, receipt.data) == ("pickup", request.id, {"request": request.id})
    assert store.pickup(BUILDER, request.id) == receipt
    assert {row[0] for row in store._db.execute(
        "SELECT agent FROM inbox WHERE event_id=?", (_number(receipt),),
    )} == {COORDINATOR, OBSERVER}
