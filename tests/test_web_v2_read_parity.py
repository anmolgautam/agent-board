"""Read-only web projections share the legacy Store's snapshot semantics."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import store as storage
from agent_board import store_presence, store_sidebar, store_threads
from agent_board.errors import NotFound

from conftest import BUILDER, OWNER

CHANNEL = "#ctx-fix"

# Captured from legacy Store reads at 0a75c1b using _seed_snapshots.
_LEGACY_SNAPSHOT = {
    "handoffs": [
        ("T2", "#ctx-fix", "blocked_owner", "codex-builder-1", "claude-reviewer", "ctx-lead",
         ("per tool or overall?",)),
        ("T3", "#ctx-fix", "stale", "codex-builder-1", "claude-reviewer", None, ()),
    ],
    "threads": [
        [
            ("e-1", "task.create", "T2", 100.0),
            ("e-2", "claim", "T2", 100.0),
            ("e-3", "post", "T2", 100.0),
            ("e-4", "decision.ask", "T2", 100.0),
        ],
        [("e-5", "task.create", "T3", 100.0), ("e-6", "claim", "T3", 100.0)],
        [("e-7", "question.ask", "R1", 100.0)],
    ],
    "tasks": {
        "#ctx-fix": [("T3", "Clear old tool results", "stale"), ("T2", "Clear old tool results", "blocked_owner")],
    },
    "pending": {
        "#ctx-fix": ("ctx-lead", [
            (7, "R1", "question.ask", "Status for this board?"),
            (4, "T2", "decision.ask", "per tool or overall?"),
        ]),
    },
    "rooms": {"#ctx-fix": "R1"},
    "presence": {
        "#ctx-fix": ("ctx-lead", [
            ("claude-reviewer", "quiet", []),
            ("codex-builder-1", "quiet", [("T2", "blocked_owner"), ("T3", "stale")]),
            ("codex-builder-2", "quiet", []),
            ("ctx-lead", "quiet", []),
            ("observer", "quiet", []),
        ]),
    },
}


def _seed_snapshots(board):
    task, claim = board.start()
    board.question(task, claim)
    stale, _ = board.start()
    room = board.store.sidebar_rooms([CHANNEL])[CHANNEL]
    board.store.ask(BUILDER, room, "@lead", "Status for this board?")
    board.store.join("other-lead", "claude", channels=["other"])
    board.store.coordinator_take("other-lead", "other")
    hidden_room = board.store.sidebar_rooms(["other"])["other"]
    hidden = board.store.create_task("other-lead", "other", "Hidden task").task_id
    board.clock.advance(601)
    now = board.clock.now()
    return task, stale, room, hidden, hidden_room, now



def _snapshot_fields(handoffs, threads, tasks, pending, rooms, presence):
    """Keep the fields affected by lookup, ordering, visible state and scope."""
    return {
        "handoffs": [
            (item.task_id, item.channel, item.state, item.builder, item.reviewer, item.next_to_act,
             tuple(d.question for d in item.open_decisions))
            for item in handoffs
        ],
        "threads": [
            [(event.id, event.type, event.subject, event.created_at) for event in events]
            for events in threads
        ],
        "tasks": {
            channel: [(item.id, item.title, item.state) for item in rows]
            for channel, rows in tasks.items()
        },
        "pending": {
            channel: (holder, [(item.event_number, item.subject, item.kind, item.question) for item in rows])
            for channel, (holder, rows) in pending.items()
        },
        "rooms": rooms,
        "presence": {
            channel: (page.lead.holder, [
                (agent.name, agent.status, [(claim.task, claim.state) for claim in agent.claims])
                for agent in page.agents
            ])
            for channel, page in presence.items()
        },
    }


def test_snapshot_parity_with_aged_claim_and_scoped_sidebars(board):
    task, stale, room, hidden, hidden_room, now = _seed_snapshots(board)
    scope = store_threads.Boards(frozenset({CHANNEL}))
    with closing(storage.open_read_connection(board.path)) as db, db:
        db.execute("BEGIN")
        baseline = db.execute("SELECT max(id) FROM events").fetchone()[0]
        assert db.execute("SELECT state FROM tasks WHERE id=?", (int(task[1:]),)).fetchone()[0] == "blocked_owner"
        channels = [CHANNEL, "other"]
        captured = _snapshot_fields(
            [store_threads.handoff(db, scope, subject, now=now) for subject in (task, stale)],
            [store_threads.thread(db, scope, subject) for subject in (task, stale, room)],
            store_sidebar.sidebar_tasks(db, scope, channels, now=now),
            store_sidebar.sidebar_pending(db, scope, channels),
            store_sidebar.sidebar_rooms(db, scope, channels),
            store_presence.presence(db, scope, channels, now=now),
        )
        assert captured == _LEGACY_SNAPSHOT
        for subject in (hidden, "T9999"):
            with pytest.raises(NotFound, match="Unknown task"):
                store_threads.handoff(db, scope, subject, now=now)
            with pytest.raises(NotFound, match="Unknown task"):
                store_threads.thread(db, scope, subject)
        for subject in (hidden_room, "R9999"):
            with pytest.raises(NotFound, match="Unknown room"):
                store_threads.thread(db, scope, subject)
        assert db.execute("SELECT max(id) FROM events").fetchone()[0] == baseline


def test_reader_disallows_writes_even_if_query_only_is_disabled(board):
    task, _ = board.start()
    board.clock.advance(601)
    now = board.clock.now()
    with closing(storage.open_read_connection(board.path)) as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        total_changes = db.total_changes
        assert store_threads.handoff(db, store_threads.AllBoards(), task, now=now).state == "stale"
        assert board.store.handoff(OWNER, task, snapshot=True).state == "stale"
        assert db.total_changes == total_changes
        assert db.execute("SELECT state FROM tasks WHERE id=?", (int(task[1:]),)).fetchone()[0] == "building"
        assert db.execute("SELECT COUNT(*) FROM events WHERE type='state.stale'").fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("UPDATE tasks SET state='stale'")
        db.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("UPDATE tasks SET state='stale'")


def test_thread_page_uses_the_exclusive_index_range_and_bounded_statements(board):
    task = board.create()
    first = board.store.post(BUILDER, task, "First")
    board.store.post(BUILDER, task, "Second")
    with closing(storage.open_read_connection(board.path)) as db:
        statements = []
        db.set_trace_callback(statements.append)
        page = store_threads.thread(db, store_threads.AllBoards(), task, before=first.id, limit=1)
        db.set_trace_callback(None)
        assert [event.type for event in page] == ["task.create"]
        assert len(statements) <= 4
        query = next(sql for sql in statements if "SELECT id FROM events WHERE thread_id" in sql)
        plan = " ".join(row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + query))
        assert "SEARCH events USING COVERING INDEX events_by_thread (thread_id=? AND" in plan


def test_sidebar_presence_and_handoff_query_budgets(board):
    task, _ = board.start()
    now = board.clock.now()
    scope = store_threads.Boards(frozenset({CHANNEL}))
    with closing(storage.open_read_connection(board.path)) as db, db:
        db.execute("BEGIN")
        statements = []
        db.set_trace_callback(statements.append)
        store_threads.handoff(db, scope, task, now=now)
        assert len(statements) <= 9
        release = next(query for query in statements if "type='claim.released'" in query)
        statements.clear()
        store_sidebar.sidebar_tasks(db, scope, [CHANNEL], now=now)
        store_sidebar.sidebar_pending(db, scope, [CHANNEL])
        store_sidebar.sidebar_rooms(db, scope, [CHANNEL])
        assert len(statements) == 3
        sidebar = statements[0]
        statements.clear()
        store_presence.presence(db, scope, [CHANNEL], now=now)
        assert len(statements) == 5
        claims = next(query for query in statements if "claims_by_agent" in query)
        db.set_trace_callback(None)
        for query, index in ((release, "events_by_thread"), (sidebar, "tasks_by_channel"), (claims, "claims_by_agent")):
            plan = " ".join(row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + query))
            assert index in plan


def test_pending_items_are_newest_first_across_kinds(board):
    task, claim = board.start()
    older = board.question(task, claim)
    room = board.store.sidebar_rooms([CHANNEL])[CHANNEL]
    newer = board.store.ask(BUILDER, room, "@lead", "What changed?")
    with closing(storage.open_read_connection(board.path)) as db, db:
        db.execute("BEGIN")
        _, pending = store_sidebar.sidebar_pending(db, store_threads.AllBoards(), [CHANNEL])[CHANNEL]
        assert [f"e-{item.event_number}" for item in pending] == [newer.id, older.id]
