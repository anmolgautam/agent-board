"""Channel-scoped pickup projections and parent inbox labels."""

from dataclasses import asdict

import pytest

from agent_board.board_policy import BoardPolicy
from agent_board.store_identity import ensure_channel
from agent_board.store_pickup_read import copy_to_parent, open_pickups, target_for
from conftest import BUILDER, COORDINATOR, REVIEWER, legacy_channels
from helpers_server import CHANNEL


def _event(db, thread, event_type="review.request"):
    return db.execute(
        "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,?,'ready',100,'{}')",
        (thread, event_type),
    ).lastrowid


def _obligation(db, thread, request, kind="review", *, target=REVIEWER, armed_at=100, slot=0):
    return db.execute(
        """
        INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at,slot)
        VALUES (?,?,?,'fixture-key',?,?,?)
        """,
        (request, thread, kind, target, armed_at, slot),
    ).lastrowid


def _task_after_assignment_pickup(board):
    task = board.create()
    assignment, = board.store.read_thread(BUILDER, task, snapshot=True)
    board.store.pickup(BUILDER, assignment.id)
    return int(task[1:])


def test_open_projection_is_bounded_read_only_and_matches_current_channel_roles(board):
    task_id = _task_after_assignment_pickup(board)
    store = board.store
    db = store._db
    with store._write():
        ensure_channel(db, "other")
        foreign_thread = db.execute("SELECT id FROM threads WHERE channel='other'").fetchone()[0]
        foreign = _event(db, foreign_thread, "question.ask")
        _obligation(db, foreign_thread, foreign, "question", armed_at=0)
        first = _event(db, task_id)
        review = _obligation(db, task_id, first, target=BUILDER)
        db.execute("UPDATE tasks SET state='blocked_owner' WHERE id=?", (task_id,))
        db.execute("UPDATE pickups SET paused_at=101 WHERE id=?", (review,))
        second = _event(db, task_id, "question.ask")
        question = _obligation(db, task_id, second, "question", target=BUILDER)
        db.execute(
            """INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,route)
               VALUES (1,?,?,'lead','hidden-fixture-text',?,'lead')""",
            (task_id, BUILDER, second),
        )
        db.execute("UPDATE pickups SET key='Q-1' WHERE id=?", (question,))
        extra = _event(db, task_id)
        _obligation(db, task_id, extra)
        db.execute("UPDATE pickups SET closed_at=102,closed_reason='done' WHERE request_id=?", (extra,))

    assert target_for(db, review) == REVIEWER
    assert target_for(db, question) == COORDINATOR
    assert target_for(db, 999999) is None

    changes = db.total_changes
    statements = []
    db.set_trace_callback(statements.append)
    try:
        projected = open_pickups(db, CHANNEL, 50)
    finally:
        db.set_trace_callback(None)
    assert len(statements) == 1 and db.total_changes == changes
    assert [asdict(row) for row in projected] == [
        {"request": f"e-{first}", "kind": "review", "subject": f"T{task_id}", "target": REVIEWER,
         "stage": 0, "armed_at": 100, "paused": True, "slot": 0},
        {"request": f"e-{second}", "kind": "question", "subject": f"T{task_id}", "target": COORDINATOR,
         "stage": 0, "armed_at": 100, "paused": False, "slot": 0},
    ]
    assert open_pickups(db, CHANNEL, 0) == projected[:1]
    with store._write():
        db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, REVIEWER))
    assert target_for(db, review) is None


def test_open_projection_clamps_to_fifty_and_orders_ties_by_request_and_slot(board):
    task_id = _task_after_assignment_pickup(board)
    db = board.store._db
    with board.store._write():
        first = _event(db, task_id)
        _obligation(db, task_id, first, target=BUILDER, slot=1)
        _obligation(db, task_id, first)
        for _ in range(50):
            _obligation(db, task_id, _event(db, task_id))
    result = open_pickups(db, CHANNEL, 99)
    assert len(result) == 50
    assert [(row.request, row.slot, row.target) for row in result[:2]] == [
        (f"e-{first}", 0, REVIEWER),
        (f"e-{first}", 1, BUILDER),
    ]


@pytest.mark.parametrize(
    ("kind", "method", "default", "copies"),
    [
        ("claude", None, True, True),
        ("claude", None, False, False),
        ("claude", "none", True, False),
        ("codex", None, True, False),
        ("codex", "parent", False, True),
    ],
)
def test_parent_copy_obeys_opt_in_default_and_preserves_direct_inbox(board, kind, method, default, copies):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", kind, parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    with store._write():
        event = _event(db, task_id)
        db.execute("INSERT INTO inbox(agent,event_id,acked_at) VALUES (?,?,105)", (parent.name, event))
        db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (helper.name, event))
        if method is not None:
            db.execute(
                "INSERT INTO wake_targets(agent,method,state,set_at) VALUES (?,?,'off',100)",
                (helper.name, method),
            )
        policy = BoardPolicy(parent_copy_default=default)
        for _ in range(2):
            assert copy_to_parent(db, CHANNEL, event, helper.name, policy) == (parent.name if copies else None)
    assert db.execute("SELECT acked_at FROM inbox WHERE agent=? AND event_id=?", (parent.name, event)).fetchone()[0] == 105
    assert [tuple(row) for row in db.execute("SELECT parent,event_id,for_agent FROM parent_copies")] == (
        [(parent.name, event, helper.name)] if copies else []
    )


@pytest.mark.parametrize("remove", ["parent", "helper", "neither"])
def test_parent_copy_requires_both_members_of_actual_event_channel(board, remove):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", "claude", parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    with store._write():
        event = _event(db, task_id, "pickup.nudge")
        db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (helper.name, event))
        if remove != "neither":
            db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, remove))
        channel = "forged-channel" if remove == "neither" else CHANNEL
        assert copy_to_parent(db, channel, event, helper.name, BoardPolicy()) is None
    assert not db.execute("SELECT 1 FROM parent_copies").fetchall()
    assert not db.execute("SELECT 1 FROM inbox WHERE agent=? AND event_id=?", (parent.name, event)).fetchall()


def test_projection_refuses_cross_thread_request_id(board):
    local_thread = _task_after_assignment_pickup(board)
    db = board.store._db
    with board.store._write():
        ensure_channel(db, "other")
        foreign_thread = db.execute("SELECT id FROM threads WHERE channel='other'").fetchone()[0]
        foreign_request = _event(db, foreign_thread)
        forged = _obligation(db, local_thread, foreign_request)
    assert not open_pickups(db, CHANNEL, 50)
    assert target_for(db, forged) is None


def test_parent_copy_requires_the_helpers_own_original_delivery(board):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", "claude", parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    with store._write():
        event = _event(db, task_id)
        assert copy_to_parent(db, CHANNEL, event, helper.name, BoardPolicy()) is None
    assert not db.execute("SELECT 1 FROM parent_copies").fetchall()


def test_answer_reconcile_can_resolve_target_after_pointer_is_written(board):
    thread = int(board.create()[1:])
    db = board.store._db
    with board.store._write():
        request = _event(db, thread, "question.ask")
        answer = _event(db, thread, "question.answer")
        pickup = _obligation(db, thread, request, "question")
        db.execute("UPDATE pickups SET key='Q-9' WHERE id=?", (pickup,))
        db.execute(
            """INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,answer_event_id,route)
               VALUES (9,?,?,'lead','synthetic',?,?,'lead')""",
            (thread, BUILDER, request, answer),
        )
        assert target_for(db, pickup) is None
        assert target_for(db, pickup, include_answered=True) == COORDINATOR
        db.execute("UPDATE pickups SET key='Q-09' WHERE id=?", (pickup,))
        assert target_for(db, pickup, include_answered=True) is None


def test_parent_copy_accepts_the_helpers_reassigned_request_delivery(board):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", "claude", parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    with store._write():
        event = _event(db, task_id)
        db.execute("INSERT INTO inbox(agent,event_id,handover) VALUES (?,?,1)", (helper.name, event))
        assert copy_to_parent(db, CHANNEL, event, helper.name, BoardPolicy()) == parent.name
    assert [tuple(row) for row in db.execute("SELECT parent,event_id,for_agent FROM parent_copies")] == [
        (parent.name, event, helper.name),
    ]


def test_parent_copy_never_delivers_an_event_back_to_its_author(board):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", "claude", parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    with store._write():
        event = _event(db, task_id, "question.ask")
        db.execute("UPDATE events SET author=? WHERE id=?", (parent.name, event))
        db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (helper.name, event))
        assert copy_to_parent(db, CHANNEL, event, helper.name, BoardPolicy()) is None
    assert not db.execute("SELECT 1 FROM parent_copies").fetchall()
    assert not db.execute("SELECT 1 FROM inbox WHERE agent=? AND event_id=?", (parent.name, event)).fetchall()


@pytest.mark.parametrize("moved_name", ["parent", "helper"])
def test_parent_copy_disallows_membership_only_in_another_channel(board, moved_name):
    store = board.store
    parent = store.join("parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("helper", "claude", parent=parent)
    task_id = int(board.create()[1:])
    db = store._db
    legacy_channels(store, moved_name, ["other"])
    with store._write():
        event = _event(db, task_id, "pickup.nudge")
        db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (helper.name, event))
        db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, moved_name))
        assert db.execute("SELECT 1 FROM team_members WHERE channel='other' AND agent=?", (moved_name,)).fetchone()
        assert copy_to_parent(db, CHANNEL, event, helper.name, BoardPolicy()) is None
    assert not db.execute("SELECT 1 FROM parent_copies").fetchall()
    assert not db.execute("SELECT 1 FROM inbox WHERE agent=? AND event_id=?", (parent.name, event)).fetchall()
