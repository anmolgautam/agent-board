"""Exercise the pickup tick with a fake clock and synthetic SQLite obligations."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

import pytest

from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER

CHANNEL = "#ctx-fix"


def _advance(board, elapsed):
    board.clock.advance(elapsed)


def _tick(store, **options):
    return store.pickup_due(**options)


def _request(board, *, target=OBSERVER, wake_after=None):
    task = board.create()
    store = board.store
    assignment, = store.read_thread(BUILDER, task, snapshot=True)
    store.pickup(BUILDER, assignment.id)
    event = store.ask(BUILDER, task, f"@{target}", "Synthetic question")
    db = store._db
    now = board.clock.now()
    wake = now + wake_after if wake_after is not None else None
    request_id = int(event.id[2:])
    db.execute(
        """
        INSERT INTO pickups(request_id, thread_id, kind, key, target, armed_at, next_due, wake_due)
        VALUES (?, ?, 'question', ?, ?, ?, ?, ?)
        ON CONFLICT(request_id, slot) WHERE closed_at IS NULL
        DO UPDATE SET next_due=excluded.next_due, wake_due=excluded.wake_due
        """,
        (request_id, int(task[1:]), event.data["question_id"], target, now, now + (wake_after or 600), wake),
    )
    pickup_id = db.execute("SELECT id FROM pickups WHERE request_id=?", (request_id,)).fetchone()[0]
    return task, event, pickup_id


def _nudges(store, task):
    return [event for event in store.read_thread(OWNER, task) if event.type == "pickup.nudge"]


def test_ladder_keeps_order_and_dedupes_between_store_instances(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, "review-team")
    store.join("team-coord", "claude", channels=[CHANNEL], team="review-team")
    store.join("team-member", "codex", channels=[CHANNEL], team="review-team")
    task, request, pickup_id = _request(board, target="team-member")

    _advance(board, 599)
    before = store._db.total_changes
    assert _tick(store).processed == 0 and store._db.total_changes == before
    _advance(board, 1)
    with closing(Store(board.path, clock=board.clock)) as other:
        ready = Barrier(2, timeout=5)

        def concurrent_tick(connection):
            ready.wait()
            return _tick(connection).nudges

        with ThreadPoolExecutor(max_workers=2) as workers:
            assert sorted(workers.map(concurrent_tick, (store, other))) == [0, 1]
        assert _tick(other).processed == 0
        _advance(board, 1200)
        assert _tick(other).nudges == 1
        _advance(board, 1800)
        assert _tick(store).nudges == 1
        assert _tick(other).processed == 0

    events = _nudges(store, task)
    assert [event.cause for event in events] == [request.id] * 3
    assert [event.data["stage"] for event in events] == [1, 2, 3]
    assert [set(event.recipients) for event in events] == [
        {"team-coord", "team-member"}, {COORDINATOR, "team-member"}, {COORDINATOR},
    ]
    assert all(event.author is None and not event.data["late"] for event in events)
    assert store._db.execute("SELECT stage,next_due FROM pickups WHERE id=?", (pickup_id,)).fetchone()[:] == (3, None)


def test_catch_up_combines_recipients_and_writes_one_late_stage(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, "review-team")
    store.join("team-coord", "claude", channels=[CHANNEL], team="review-team")
    store.join("team-member", "codex", channels=[CHANNEL], team="review-team")
    task, request, pickup_id = _request(board, target="team-member", wake_after=120)
    reservations = []

    def reserve(*args):
        reservations.append(args)

    _advance(board, 7200)
    assert _tick(store, reserve=reserve).nudges == 1
    nudge, = _nudges(store, task)
    assert nudge.cause == request.id
    assert nudge.data == {
        "request": request.id, "kind": "question", "target": "team-member",
        "stage": 3, "waited_s": 7200, "late": True,
    }
    assert set(nudge.recipients) == {"team-coord", COORDINATOR, "team-member"}
    assert reservations == []
    assert store._db.execute(
        "SELECT stage,state FROM wake_attempts WHERE pickup_id=?", (pickup_id,),
    ).fetchone()[:] == ("W", "skipped_late")


def test_due_tick_reserves_in_transaction_and_uses_stage_one_retry(board):
    store = board.store
    task, _, pickup_id = _request(board, target=BUILDER, wake_after=120)
    calls = []

    def reserve(db, pickup, stage, agent, now):
        assert db.in_transaction
        calls.append((pickup, stage, agent, now))
        return ("reserved", stage)

    _advance(board, 120)
    first = _tick(store, reserve=reserve)
    assert (first.processed, first.nudges, first.jobs) == (1, 0, (("reserved", "W"),))
    assert not _nudges(store, task)
    assert _tick(store, reserve=reserve).processed == 0

    _advance(board, 480)
    retry = _tick(store, reserve=reserve)
    assert (retry.processed, retry.nudges, retry.jobs) == (1, 1, (("reserved", "1"),))
    assert calls == [(pickup_id, "W", BUILDER, 220), (pickup_id, "1", BUILDER, 700)]


def test_retry_deadline_survives_an_initial_wake_without_a_reservation(board):
    store = board.store
    _, _, pickup_id = _request(board, target=BUILDER, wake_after=120)
    stages = []

    def reserve(db, pickup, stage, agent, now):
        stages.append(stage)

    _advance(board, 120)
    assert _tick(store, reserve=reserve).jobs == ()
    assert store._db.execute("SELECT next_due,wake_due FROM pickups WHERE id=?", (pickup_id,)).fetchone()[:] == (700, 700)
    _advance(board, 480)
    assert _tick(store, reserve=reserve).nudges == 1
    assert stages == ["W", "1"]
    assert store._db.execute("SELECT wake_due FROM pickups WHERE id=?", (pickup_id,)).fetchone()[0] is None


def test_superseding_review_keeps_retry_deadline_and_original_attempt(board):
    store = board.store
    task = store.create_task(COORDINATOR, CHANNEL, "Synthetic review", builder=OBSERVER, reviewer=BUILDER, team="claude").task_id
    claim = store.claim(OBSERVER, task, worktree=board.worktree)
    original = store.review_request(OBSERVER, task, claim.id, "abcdef0" + "0" * 33)

    def reserve(db, pickup_id, stage, agent, now):
        db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,'reserved')",
            (pickup_id, stage, agent, now),
        )
        return stage

    _advance(board, 120)
    assert _tick(store, reserve=reserve).jobs == ("W",)
    _advance(board, 1)
    successor = store.review_request(OBSERVER, task, claim.id, "fedcba0" + "0" * 33)
    _advance(board, 478)
    assert _tick(store, reserve=reserve).processed == 0
    _advance(board, 1)
    assert _tick(store, reserve=reserve).jobs == ("1",)
    assert [tuple(row) for row in store._db.execute(
        "SELECT p.request_id,w.stage,w.at FROM wake_attempts w JOIN pickups p ON p.id=w.pickup_id ORDER BY w.id",
    )] == [(int(original.id[2:]), "W", 220), (int(successor.id[2:]), "1", 700)]


def test_row_rollback_preserves_later_nudge_and_backs_off_due_row(board, monkeypatch):
    store = board.store
    failed_task, _, failed_id = _request(board)
    good_task, _, _ = _request(board)
    original = store._write_event

    def fail_once(thread, *args, **kwargs):
        written = original(thread, *args, **kwargs)
        if thread == int(failed_task[1:]):
            raise sqlite3.OperationalError("synthetic row fault")
        return written

    monkeypatch.setattr(store, "_write_event", fail_once)
    _advance(board, 600)
    batch = _tick(store)
    assert (batch.processed, batch.nudges) == (2, 1)
    assert not _nudges(store, failed_task)
    assert len(_nudges(store, good_task)) == 1
    row = store._db.execute("SELECT stage,next_due FROM pickups WHERE id=?", (failed_id,)).fetchone()
    assert row[:] == (0, board.clock.now() + 300)


def test_reserve_callback_failure_rolls_back_only_its_attempt_and_retries(board, caplog):
    store = board.store
    failed_task, _, failed_id = _request(board, target=BUILDER, wake_after=120)
    good_task, _, good_id = _request(board, target=BUILDER, wake_after=120)
    fault_text = "Synthetic callback details"
    failing = True

    def reserve(db, pickup_id, stage, agent, now):
        db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,'reserved')",
            (pickup_id, stage, agent, now),
        )
        if pickup_id == failed_id and failing:
            raise RuntimeError(fault_text)
        return pickup_id

    _advance(board, 600)
    batch = _tick(store, reserve=reserve)
    assert (batch.processed, batch.nudges, batch.jobs) == (2, 2, (good_id,))
    assert [event.data["stage"] for event in _nudges(store, failed_task)] == [1]
    assert len(_nudges(store, good_task)) == 1
    assert [row[0] for row in store._db.execute("SELECT pickup_id FROM wake_attempts")] == [good_id]
    assert "wake_reserve_failed" in caplog.text and fault_text not in caplog.text

    failing = False
    _advance(board, 299)
    assert _tick(store, reserve=reserve).processed == 0
    _advance(board, 1)
    retried = _tick(store, reserve=reserve)
    assert (retried.processed, retried.nudges, retried.jobs) == (1, 0, (failed_id,))
    assert [event.data["stage"] for event in _nudges(store, failed_task)] == [1]


def test_tick_excludes_paused_rows_and_drains_oldest_first(board):
    store = board.store
    _, _, paused = _request(board)
    _, _, next_id = _request(board)
    _, _, later_id = _request(board)
    store._db.execute("UPDATE pickups SET paused_at=100 WHERE id=?", (paused,))
    _advance(board, 600)
    assert _tick(store, limit=1).processed == 1
    assert [row[0] for row in store._db.execute("SELECT pickup_id FROM pickup_nudges ORDER BY event_id")] == [next_id]
    assert _tick(store, limit=1).processed == 1
    assert [row[0] for row in store._db.execute("SELECT pickup_id FROM pickup_nudges ORDER BY event_id")] == [next_id, later_id]


def test_resumed_row_waited_time_excludes_pause_and_backfill_has_no_wake(board):
    store = board.store
    task, _, pickup_id = _request(board)
    store._db.execute("UPDATE pickups SET paused_s=300,next_due=1000 WHERE id=?", (pickup_id,))
    calls = []

    def reserve(*args):
        calls.append(args)

    _advance(board, 899)
    assert _tick(store, reserve=reserve).processed == 0
    _advance(board, 1)
    assert _tick(store, reserve=reserve).nudges == 1
    event, = _nudges(store, task)
    assert event.data["waited_s"] == 600
    assert calls == []
    assert store._db.execute("SELECT count(*) FROM wake_attempts").fetchone()[0] == 0


def test_tick_skips_a_former_members_target_and_routes_to_lead(board):
    store = board.store
    task, _, _ = _request(board)
    store._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, OBSERVER))
    _advance(board, 600)
    assert _tick(store).nudges == 1
    event, = _nudges(store, task)
    assert event.data["target"] is None
    assert event.recipients == (COORDINATOR,)


def test_tick_keeps_parent_label_when_parent_is_a_direct_recipient(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, "helper-team")
    parent = store.join("helper-parent", "claude", channels=[CHANNEL], team="helper-team")
    child = store.join("helper-child", "claude", parent=parent)
    task, _, _ = _request(board, target=child.name)
    _advance(board, 600)

    assert _tick(store).nudges == 1
    event, = _nudges(store, task)
    assert len(event.recipients) == 2 and set(event.recipients) == {parent.name, child.name}
    assert [tuple(row) for row in store._db.execute(
        "SELECT parent,for_agent FROM parent_copies WHERE event_id=?", (int(event.id[2:]),),
    )] == [(parent.name, child.name)]


def test_tick_drains_a_thousand_due_rows_in_twenty_row_batches(board):
    store = board.store
    db = store._db
    with store._write():
        db.execute(
            """
            WITH RECURSIVE ids(n) AS (SELECT 1000 UNION ALL SELECT n+1 FROM ids WHERE n<1049)
            INSERT INTO threads(id,channel,kind) SELECT n,?,'task' FROM ids
            """, (CHANNEL,),
        )
        db.execute(
            "INSERT INTO tasks(id,channel,state,owned_files) SELECT id,channel,'ready','[]' FROM threads WHERE id>=1000",
        )
        db.execute(
            """
            WITH RECURSIVE ids(n) AS (SELECT 1000 UNION ALL SELECT n+1 FROM ids WHERE n<1999)
            INSERT INTO events(id,thread_id,type,author,state,created_at,data)
            SELECT n,1000+(n-1000)/20,'question.ask',?,'ready',100,'{}' FROM ids
            """, (BUILDER,),
        )
        db.execute(
            """
            INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,route,route_name)
            SELECT id,thread_id,author,?,'Synthetic question',id,'agent',? FROM events WHERE id>=1000
            """, (OBSERVER, OBSERVER),
        )
        db.execute(
            """
            INSERT INTO pickups(id,request_id,thread_id,kind,key,target,armed_at,next_due)
            SELECT id,ask_event_id,thread_id,'question','Q-'||id,route_name,100,700 FROM questions WHERE id>=1000
            """,
        )
    _advance(board, 600)
    for _ in range(50):
        batch = _tick(store, limit=50)
        assert (batch.processed, batch.nudges) == (20, 20)
    assert _tick(store).processed == 0
    assert [row[0] for row in db.execute("SELECT pickup_id FROM pickup_nudges ORDER BY event_id")] == list(range(1000, 2000))

@pytest.mark.parametrize("state", ["done", "cancelled"])
@pytest.mark.parametrize("elapsed", [120, 600], ids=["wake-due", "nudge-due"])
def test_due_tick_closes_stray_closed_task_row_without_nudge_or_wake(board, state, elapsed):
    store = board.store
    task, _, pickup = _request(board, wake_after=120)
    with store._write():
        store._db.execute("UPDATE tasks SET state=? WHERE id=?", (state, int(task[1:])))
    reservations = []
    _advance(board, elapsed)
    result = _tick(store, reserve=lambda *args: reservations.append(args))
    assert (result.processed, result.nudges, result.jobs) == (1, 0, ())
    assert reservations == []
    assert _nudges(store, task) == []
    row = store._db.execute(
        "SELECT closed_at,closed_reason,next_due,wake_due FROM pickups WHERE id=?", (pickup,),
    ).fetchone()
    assert tuple(row) == (board.clock.now(), "done", None, None)
    assert _tick(store).processed == 0
