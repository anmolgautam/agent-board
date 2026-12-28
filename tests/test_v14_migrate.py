"""The v13 to v14 upgrade: event provenance columns, connections and operation keys."""

from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

from agent_board import store_migrate, store_schema
from agent_board.clock import FakeClock
from agent_board.errors import MigrationFailed
from agent_board.store import Store
from agent_board.store_records import read_provenance

_V13 = (*store_schema.SCHEMA_V12, *store_schema.ATTACHMENT_TABLES)


def v13(path: Path) -> None:
    """Create a populated v13 board with an authored and an authorless event."""
    with closing(sqlite3.connect(path)) as db, patch.object(store_migrate, "SCHEMA_VERSION", 13), \
            patch.object(store_migrate, "SCHEMA", _V13):
        store_migrate.initialize(db, path, 100)
        assert db.execute("PRAGMA user_version").fetchone() == (13,)
        with db:
            db.execute("INSERT INTO agents(name,kind,channels) VALUES ('codex-1','codex','[\"general\"]')")
            db.execute("INSERT INTO channels(channel) VALUES ('general')")
            db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
            db.execute("INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (1,'post','codex-1','',100,'{}')")
            db.execute("INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (1,'pickup',NULL,'',101,'{}')")


def test_archived_v13_matches_fresh_keeps_history_and_reads_old_rows_as_unknown(tmp_path: Path) -> None:
    path, fresh = tmp_path / "archive.sqlite", tmp_path / "fresh.sqlite"
    v13(path)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh)) as new:
        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(new, fresh, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        schema = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
        assert db.execute(schema).fetchall() == new.execute(schema).fetchall()
        assert db.execute("SELECT count(*) FROM events").fetchone() == (2,)
        assert db.execute("SELECT via, connection FROM events ORDER BY id").fetchall() == [("unknown", None), ("unknown", None)]
        for table in ("connections", "op_keys"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.row_factory = sqlite3.Row
        assert {key: (value.via, value.connection) for key, value in read_provenance(db, [1, 2]).items()} == {
            "e-1": ("unknown", None), "e-2": ("unknown", None),
        }
        store_migrate.initialize(db, path, 102)
    backup, = tmp_path.glob("archive.sqlite.v13-backup-*")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (13,)
        assert db.execute("SELECT count(*) FROM events").fetchone() == (2,)
        assert "via" not in {row[1] for row in db.execute("PRAGMA table_info(events)")}


@pytest.mark.parametrize("denied", [
    (sqlite3.SQLITE_CREATE_TABLE, "op_keys"),
    (sqlite3.SQLITE_CREATE_TABLE, "connections"),
    (sqlite3.SQLITE_ALTER_TABLE, "events"),
])
def test_failed_v14_migration_preserves_v13_and_can_retry(tmp_path: Path, denied: tuple[int, str]) -> None:
    path = tmp_path / "retry.sqlite"
    v13(path)
    with closing(sqlite3.connect(path)) as db:
        def deny(action: int, name: str | None, other: str | None, *_: object) -> int:
            target = other if action == sqlite3.SQLITE_ALTER_TABLE else name
            if (action, target) == denied:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 102)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (13,)
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name IN ('op_keys','connections')").fetchone() is None
        assert "via" not in {row[1] for row in db.execute("PRAGMA table_info(events)")}
        store_migrate.initialize(db, path, 103)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)


def test_migrated_store_writes_new_events_with_provenance(tmp_path: Path) -> None:
    path = tmp_path / "live.sqlite"
    v13(path)
    with closing(Store(path, clock=FakeClock(200))) as store:
        assert store._db.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
        assert [(row.via, row.connection) for row in read_provenance(store._db, [1, 2]).values()] == [
            ("unknown", None), ("unknown", None),
        ]
