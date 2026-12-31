"""Recovery state on fresh and upgraded SQLite boards."""

from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

from agent_board import store_migrate, store_schema, store_wake_recovery
from agent_board.errors import MigrationFailed
from test_wake_dispatch_migrate import _activate, _seed


_V15 = (*store_schema.SCHEMA_V14, *store_schema.CHANNEL_V15_COLUMNS,
        *store_schema.WAKE_TARGET_V15_COLUMNS, *store_schema.V15_TABLES)
_LAYOUT = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"


def _archive(db: sqlite3.Connection, path: Path) -> None:
    with patch.object(store_migrate, "SCHEMA_VERSION", 15), patch.object(store_migrate, "SCHEMA", _V15):
        store_migrate.initialize(db, path, 100)
    _seed(db)
    with db:
        assert _activate(db) == 1
        db.execute("""INSERT INTO wake_dispatch(agent,generation,newest_event_id,received_event_id,state)
                      VALUES ('codex-verified',1,3,2,'sent')""")
        db.executemany("""INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state)
                          VALUES ('codex-verified',1,3,?,?)""",
                       [(90, 'sent'), (91, 'failed'), (92, 'uncertain'), (93, 'dispatching')])


def _rows(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def test_upgrade_keeps_history_budget_and_matches_fresh_schema(tmp_path: Path) -> None:
    path = tmp_path / "v15.sqlite"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as fresh:
        _archive(db, path)
        before = _rows(db)
        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(fresh, tmp_path / "fresh.sqlite", 101)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert db.execute(_LAYOUT).fetchall() == fresh.execute(_LAYOUT).fetchall()
        assert store_migrate._counts(db, 16)["wake_read_drains"] == 0
        after = _rows(db)
        for table, rows in before.items():
            extra = {"wake_dispatch_attempts": (None, None), "wake_dispatch": (None,), "agents": (None,)}.get(table, ())
            expected = [(*row, *extra) for row in rows]
            assert after[table] == expected
        # Handshake, confirmed, uncertain and in-flight emissions survive the upgrade.
        assert db.execute("SELECT at FROM wake_budget_charges ORDER BY at").fetchall() == [(80,), (90,), (92,), (93,)]
        for table in ("wake_reminders", "wake_older_pass", "wake_grants", "wake_read_drains"):
            assert after[table] == []
        store_migrate.initialize(db, path, 102)
        assert _rows(db) == after
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("action,name", [
    (sqlite3.SQLITE_CREATE_TABLE, "wake_grants"),
    (sqlite3.SQLITE_CREATE_INDEX, "wake_reminders_due"),
    (sqlite3.SQLITE_CREATE_TABLE, "wake_read_drains"),
])
def test_failed_upgrade_leaves_v15_readable_and_retryable(tmp_path: Path, action: int, name: str) -> None:
    path = tmp_path / "retry.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        rows, schema = _rows(db), db.execute(_LAYOUT).fetchall()
        db.set_authorizer(lambda op, arg, *_: sqlite3.SQLITE_IGNORE if (op, arg) == (action, name) else sqlite3.SQLITE_OK)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (15,)
        assert db.execute(_LAYOUT).fetchall() == schema
        assert _rows(db) == rows
        store_migrate.initialize(db, path, 102)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)


@pytest.mark.parametrize("query,index", [
    ("SELECT id FROM wake_reminders WHERE state='queued' AND due_at<=102 ORDER BY due_at,id LIMIT 64", "wake_reminders_due"),
    ("SELECT at FROM wake_budget_charges WHERE agent='a' AND at>0 ORDER BY at LIMIT 50", "wake_budget_by_agent"),
    ("SELECT id FROM wake_grants WHERE expires_at<=102 ORDER BY expires_at,id LIMIT 64", "wake_grants_expiry"),
])
def test_recovery_queries_use_bounded_index_ranges(tmp_path: Path, query: str, index: str) -> None:
    with closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as db:
        store_migrate.initialize(db, tmp_path / "fresh.sqlite", 100)
        plan = " ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {query}"))
        assert "SEARCH" in plan and index in plan and "TEMP B-TREE" not in plan


def test_grants_are_exclusive_to_binding_and_attempt_and_expire_in_twenty_seconds(tmp_path: Path) -> None:
    path = tmp_path / "grants.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        store_migrate.initialize(db, path, 101)
        insert = """INSERT INTO wake_grants(agent,generation,attempt_id,granted_at,expires_at)
                    VALUES ('codex-verified',?,?,100,?)"""
        db.execute(insert, (1, 1, 120))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, (1, 2, 120))
        db.execute("DELETE FROM wake_grants")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, (2, 1, 120))
        for expiry in (100, 121, "later"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(insert, (1, 1, expiry))


def test_prune_binding_and_scan_live_notices_use_history_independent_indexes(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        lines = [r[3] for r in db.execute(
            "EXPLAIN QUERY PLAN DELETE FROM wake_dispatch WHERE agent='window' AND generation=1"
        )]
        assert any("SEARCH wake_read_drains" in line and "INDEX" in line for line in lines)
        assert any("SEARCH wake_reminders" in line and "wake_reminders_binding" in line for line in lines)
        lines = [r[3] for r in db.execute(
            "EXPLAIN QUERY PLAN " + store_wake_recovery.DUE_QUERY, (102,64)
        )]
        assert any("wake_reminders_active_due" in line for line in lines)
        assert all("TEMP B-TREE" not in line for line in lines)


def test_reminders_record_the_exact_send_and_preserve_pass_invariants(tmp_path: Path) -> None:
    path = tmp_path / "notices.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        store_migrate.initialize(db, path, 101)
        notice = """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state)
                    VALUES ('codex-verified',1,3,1,100,220,?,'queued')"""
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(notice, (4,))
        db.execute(notice, (1,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(notice, (1,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO wake_older_pass VALUES ('codex-verified',1,3,2)")
        db.execute("INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES ('codex-verified',1,1,1)")
        db.execute("UPDATE wake_reminders SET state='sent',sent_at=102,transport_retries=2 WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE wake_reminders SET transport_retries=3 WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES ('codex-verified',2,1,2)")
        assert db.execute("""SELECT r.id,r.sent_at,r.transport_retries,a.event_id FROM wake_reminder_sends s
                             JOIN wake_reminders r ON r.id=s.reminder_id
                             JOIN wake_dispatch_attempts a ON a.id=s.attempt_id""").fetchall() == [(1, 102, 2, 3)]


def test_backfilled_emission_can_be_reconciled_only_once(tmp_path: Path) -> None:
    path = tmp_path / "charge.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        store_migrate.initialize(db, path, 101)
        for column, source in (("dispatch_attempt_id", 4), ("legacy_attempt_id", 1)):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f"INSERT INTO wake_budget_charges(agent,at,{column}) VALUES ('codex-verified',103,?)", (source,))
        db.execute("DELETE FROM wake_dispatch WHERE agent='codex-verified'")
        assert db.execute("SELECT at FROM wake_budget_charges ORDER BY at").fetchall() == [(80,), (90,), (92,), (93,)]


def test_reminder_constraints_and_immediate_rebind_cancellation(tmp_path: Path) -> None:
    path = tmp_path / "rebind.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        store_migrate.initialize(db, path, 101)
        db.execute("""INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state)
                      VALUES ('codex-verified',1,3,1,100,220,0,'queued')""")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE wake_reminders SET state='sent' WHERE id=1")
        db.execute("""INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H','codex-verified',102,'sent')""")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO wake_budget_charges(agent,at,dispatch_attempt_id,legacy_attempt_id)
                          VALUES ('codex-verified',102,2,2)""")
        db.execute("UPDATE wake_targets SET session_handle='rotated' WHERE agent='codex-verified'")
        assert db.execute("SELECT state FROM wake_reminders").fetchone() == ("cancelled",)
        assert _activate(db, "rotated") == 1
        db.execute("""INSERT INTO wake_dispatch(agent,generation,newest_event_id,state)
                      VALUES ('codex-verified',2,3,'idle')""")
        db.execute("""INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state)
                      VALUES ('codex-verified',2,3,1,102,222,0,'queued')""")
        # The reminder belongs to generation 2; only the attempt belongs to generation 1.
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES ('codex-verified',2,2,1)")


def test_charge_requires_matching_source_and_cannot_discard_live_attribution(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _archive(db, path)
        store_migrate.initialize(db, path, 101)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO wake_budget_charges(agent,at) VALUES ('codex-verified',103)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO wake_budget_charges(agent,at,dispatch_attempt_id) VALUES ('codex-off',103,2)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE wake_budget_charges SET legacy_attempt_id=NULL WHERE legacy_attempt_id=1")
        db.execute("DELETE FROM wake_attempts WHERE id=1")
        assert db.execute("SELECT legacy_attempt_id FROM wake_budget_charges WHERE at=80").fetchone() == (None,)


def test_v16_upgrade_preserves_attempts_without_inventing_queue_receipts(tmp_path):
    path = tmp_path / "previous.sqlite"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as fresh:
        _archive(db, path)
        with patch.object(store_migrate, "SCHEMA_VERSION", 16):
            store_migrate.initialize(db, path, 101)
        old = db.execute("SELECT * FROM wake_dispatch_attempts ORDER BY id").fetchall()
        store_migrate.initialize(db, path, 102)
        store_migrate.initialize(fresh, tmp_path / "fresh.sqlite", 102)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert db.execute("SELECT * FROM wake_dispatch_attempts ORDER BY id").fetchall() == [(*row, None, None) for row in old]
        assert db.execute(_LAYOUT).fetchall() == fresh.execute(_LAYOUT).fetchall()


def test_current_v17_store_rejects_missing_native_evidence_column(tmp_path):
    path = tmp_path / "current.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        db.execute("ALTER TABLE wake_dispatch_attempts DROP COLUMN native_item_id")
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)
