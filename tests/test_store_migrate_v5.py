"""Exercise W2 schema initialization and upgrades using isolated board files."""

from contextlib import closing
import sqlite3
import subprocess
import sys

import pytest

from agent_board import store_commit, store_migrate
from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import Store
from agent_board.store_schema import SCHEMA_VERSION

from test_store_migrate import inspect_backup, rows, seed_v4, snapshot
from test_store_migrate import legacy as legacy


def _assert_v5(db):
    assert rows(db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
    assert rows(db, "PRAGMA integrity_check") == [("ok",)]
    assert rows(db, "PRAGMA foreign_key_check") == []
    expected = {"pickups", "pickup_nudges", "parent_copies", "wake_targets", "wake_attempts"}
    assert expected <= {name for (name,) in rows(db, "SELECT name FROM sqlite_schema WHERE type='table'")}


def test_fresh_database_starts_at_v5(tmp_path):
    with closing(Store(tmp_path / "board.db")) as store:
        _assert_v5(store._db)
        assert rows(store._db, "SELECT * FROM pickups") == []


def test_v3_upgrades_directly_with_one_source_backup(legacy):
    path, writer = legacy
    original = snapshot(writer)
    with closing(Store(path, clock=FakeClock(701))) as store:
        _assert_v5(store._db)
        assert rows(store._db, "SELECT request_id,kind,slot,key,target FROM pickups ORDER BY request_id") == [
            (6, "question", 0, "Q-2", "chief"),
            (21, "review", 0, "abcdef0", "reviewer"),
        ]
    (backup,) = path.parent.glob(path.name + ".*-backup-*")
    assert ".v3-backup-" in backup.name
    inspect_backup(backup, original)
    data_version = rows(writer, "PRAGMA data_version")
    with closing(Store(path)) as store:
        _assert_v5(store._db)
    assert rows(writer, "PRAGMA data_version") == data_version
    assert list(path.parent.glob(path.name + ".*-backup-*")) == [backup]


@pytest.fixture
def v4_board(tmp_path, monkeypatch):
    """Seed synthetic pre-upgrade data through the existing Store methods."""
    path = tmp_path / "v4.db"
    with seed_v4(path, monkeypatch, clock=FakeClock(100)) as store, monkeypatch.context() as historical:
        # These short IDs are data written before the full-ID requirement.
        historical.setattr(store_commit, "normalize_commit", str.lower)
        store.join("lead-agent", "claude")
        store.join("builder", "codex")
        store.join("reviewer", "claude")
        store.coordinator_take("lead-agent", "general")
        tasks = [
            store.create_task(
                "lead-agent", "general", f"Fixture task {i}", builder="builder", reviewer="reviewer", team="codex",
            )
            for i in range(25)
        ]
        review_task, blocked_task, passed_task, *_ = [event.task_id for event in tasks]
        (tmp_path / "review").mkdir()
        claim = store.claim("builder", review_task, worktree=tmp_path / "review")
        review = store.review_request("builder", review_task, claim.id, "aaaaaaa")
        question = store.ask("builder", review_task, "@lead", "A current question")
        closed = store.ask("builder", review_task, "@reviewer", "An answered question")
        store.answer("reviewer", closed.data["question_id"], "Answered")
        (tmp_path / "blocked").mkdir()
        (tmp_path / "passed").mkdir()
        blocked_claim = store.claim("builder", blocked_task, worktree=tmp_path / "blocked")
        paused_review = store.review_request("builder", blocked_task, blocked_claim.id, "ccccccc")
        paused = store.ask("builder", blocked_task, "@reviewer", "Waiting on the owner")
        store.decision_ask(
            "lead-agent", blocked_task, "Proceed?", "Yes", ["Yes", "No"],
            cause=paused.id, claim_id=blocked_claim.id,
        )
        passed_claim = store.claim("builder", passed_task, worktree=tmp_path / "passed")
        passed = store.review_request("builder", passed_task, passed_claim.id, "bbbbbbb")
        store.verdict("reviewer", passed_task, "bbbbbbb", "pass", "Okay", cause=passed.id)
        store._db.execute("UPDATE sqlite_sequence SET seq=seq+50 WHERE name='events'")
        store._db.execute("CREATE INDEX inbox_acked ON inbox(agent, event_id) WHERE acked_at IS NOT NULL")

    open_ids = [int(event.id.removeprefix("e-")) for event in (review, question, paused_review, paused)]
    return path, open_ids


def _history_marker(db):
    return (
        rows(db, "SELECT count(*) FROM tasks"),
        rows(db, "SELECT max(id),count(*) FROM events"),
        rows(db, "SELECT seq FROM sqlite_sequence WHERE name='events'"),
        rows(db, "SELECT agent,event_id,acked_at,handover FROM inbox ORDER BY agent,event_id"),
    )


def test_v4_backfills_open_obligations_and_retains_history(v4_board):
    path, (review, question, paused_review, paused) = v4_board
    with closing(sqlite3.connect(path)) as source:
        history = _history_marker(source)
        assert history[0] == [(25,)]
        assert any(acked_at is None for _, _, acked_at, _ in history[-1])
    with closing(Store(path, clock=FakeClock(1000))) as store:
        db = store._db
        assert rows(db, """SELECT request_id,kind,slot,target,armed_at,stage,next_due,wake_due,paused_at
                          FROM pickups ORDER BY request_id""") == [
            (review, "review", 0, "reviewer", 1000, 0, 1600, None, None),
            (question, "question", 0, "lead-agent", 1000, 0, 1600, None, None),
            (paused_review, "review", 0, "reviewer", 1000, 0, None, None, 1000),
            (paused, "question", 0, "reviewer", 1000, 0, None, None, 1000),
        ]
        _assert_v5(db)
        assert rows(db, "SELECT name FROM sqlite_schema WHERE name='inbox_acked'") == [("inbox_acked",)]
        assert rows(db, "SELECT * FROM wake_attempts") == []
        assert rows(db, "SELECT * FROM pickup_nudges") == []
        assert _history_marker(db) == history

        copy = """INSERT INTO pickups(request_id,thread_id,kind,key,armed_at,closed_at,closed_reason)
                  SELECT request_id,thread_id,kind,key,armed_at,?,? FROM pickups WHERE request_id=? AND closed_at IS NULL"""
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(copy, (None, None, review))
        db.execute(copy, (1000, "superseded", review))

    (backup,) = path.parent.glob(path.name + ".*-backup-*")
    assert ".v4-backup-" in backup.name
    with closing(sqlite3.connect(backup.as_uri() + "?immutable=1", uri=True)) as saved:
        assert rows(saved, "PRAGMA user_version") == [(4,)]
        assert rows(saved, "PRAGMA integrity_check") == [("ok",)]
        assert _history_marker(saved) == history
    with closing(sqlite3.connect(path)) as observer:
        revision = rows(observer, "PRAGMA data_version")
        with closing(Store(path, clock=FakeClock(2000))) as store:
            _assert_v5(store._db)
            assert rows(store._db, "SELECT count(*) FROM pickups") == [(5,)]
        assert rows(observer, "PRAGMA data_version") == revision
    assert list(path.parent.glob(path.name + ".*-backup-*")) == [backup]


def _assert_original_and_backup(path, version, original):
    (backup,) = path.parent.glob(path.name + ".*-backup-*")
    assert f".v{version}-backup-" in backup.name
    for source in (path, backup):
        uri = source.as_uri() + ("?immutable=1" if source == backup else "")
        with closing(sqlite3.connect(uri, uri=True)) as db:
            assert rows(db, "PRAGMA user_version") == [(version,)]
            assert rows(db, "PRAGMA integrity_check") == [("ok",)]
            assert list(db.iterdump()) == original


@pytest.mark.parametrize(
    "fixture,version,fault",
    [
        ("legacy", 3, 3),
        ("legacy", 3, "repair"),
        ("legacy", 3, 4),
        ("v4_board", 4, "repair"),
        ("v4_board", 4, 4),
    ],
)
def test_failure_after_each_migration_step_rolls_back(request, monkeypatch, fixture, version, fault):
    path, _ = request.getfixturevalue(fixture)
    if version == 4:
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("DROP TABLE board_control")
        assert not path.with_name(path.name + "-wal").exists()
    original_file = path.read_bytes() if version == 4 else None
    with closing(sqlite3.connect(path)) as db:
        original = list(db.iterdump())

    def fail_after(step):
        def injected(*args):
            step(*args)
            raise sqlite3.OperationalError("injected failure after applying a migration step")

        return injected

    if fault == "repair":
        monkeypatch.setattr(store_migrate, "_repair_v4", fail_after(store_migrate._repair_v4))
    else:
        monkeypatch.setitem(store_migrate._STEPS, fault, fail_after(store_migrate._STEPS[fault]))

    with pytest.raises(BoardError, match="migration_failed"):
        Store(path, clock=FakeClock(1000))
    _assert_original_and_backup(path, version, original)
    if original_file is not None:
        assert path.read_bytes() == original_file


def test_missing_v4_column_fails_layout_audit(v4_board):
    path, _ = v4_board
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("ALTER TABLE tasks DROP COLUMN task_group")
        original = list(db.iterdump())
    with pytest.raises(BoardError, match="migration_failed"):
        Store(path, clock=FakeClock(1000))
    _assert_original_and_backup(path, 4, original)


def test_restart_after_process_exits_inside_v5_step(v4_board):
    path, _ = v4_board
    with closing(sqlite3.connect(path)) as db:
        original = list(db.iterdump())
    child = """
import os
import sys
from agent_board import store_migrate
from agent_board.clock import FakeClock
from agent_board.store import Store

apply_v5 = store_migrate._STEPS[4]

def interrupt_after_v5(db, now):
    apply_v5(db, now)
    os._exit(73)

store_migrate._STEPS[4] = interrupt_after_v5
Store(sys.argv[1], clock=FakeClock(1000))
"""
    interrupted = subprocess.run([sys.executable, "-c", child, str(path)], timeout=10)
    assert interrupted.returncode == 73
    _assert_original_and_backup(path, 4, original)
    with closing(Store(path, clock=FakeClock(2000))) as store:
        _assert_v5(store._db)
        assert rows(store._db, "SELECT DISTINCT armed_at FROM pickups") == [(2000,)]


@pytest.mark.parametrize("state", ["done", "cancelled"])
def test_v5_backfill_skips_unanswered_question_on_closed_task(v4_board, state):
    path, (_, question, paused_review, paused_question) = v4_board
    with closing(sqlite3.connect(path)) as source, source:
        source.execute(
            "UPDATE tasks SET state=? WHERE id=(SELECT thread_id FROM questions WHERE ask_event_id=?)",
            (state, question),
        )

    with closing(Store(path, clock=FakeClock(1000))) as store:
        assert rows(store._db, "SELECT request_id FROM pickups ORDER BY request_id") == [
            (paused_review,), (paused_question,),
        ]
        persisted = store._db.execute(
            "SELECT answer_event_id FROM questions WHERE ask_event_id=?", (question,),
        ).fetchone()
        assert tuple(persisted) == (None,)
