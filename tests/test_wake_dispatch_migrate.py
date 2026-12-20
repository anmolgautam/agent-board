"""Wake dispatch storage on new boards and archives that have only legacy wake targets."""

from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

from agent_board import store_migrate, store_schema
from agent_board.errors import MigrationFailed


_V14 = (*store_schema.SCHEMA_V13, *store_schema.PROVENANCE_COLUMNS, *store_schema.V14_TABLES)
_LEGACY_COLUMNS = "agent,method,thread_uuid,state,session_handle,approved_by,nonce_hash,nonce_until,set_at"
_LEGACY_STATES = ("pending", "approved", "verified", "stale", "off", "failed")
_WAKE_TABLES = ("wake_dispatch", "wake_dispatch_attempts", "wake_dispatch_pauses")


def _seed(db: sqlite3.Connection) -> None:
    with db:
        db.execute("INSERT INTO channels(channel) VALUES ('general')")
        db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
        for index, state in enumerate(_LEGACY_STATES, 1):
            agent = f"codex-{state}"
            db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[\"general\"]')", (agent,))
            db.execute(
                "INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at) "
                "VALUES (?,'codex_queue',?,?,?,?)",
                (agent, f"test-thread-{index}", state, f"test-window-{index}", index),
            )
        db.execute("INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H','codex-verified',80,'sent')")
        db.executemany(
            "INSERT INTO events(id,thread_id,type,author,state,created_at,data,via) "
            "VALUES (?,1,'post','codex-verified','',90,'{}','mcp')",
            [(1,), (2,), (3,)],
        )


def _archive(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, patch.object(store_migrate, "SCHEMA_VERSION", 14), \
            patch.object(store_migrate, "SCHEMA", _V14):
        store_migrate.initialize(db, path, 100)
        _seed(db)


def test_v15_preserves_legacy_wake_targets_and_history(tmp_path: Path) -> None:
    path, fresh = tmp_path / "archive.sqlite", tmp_path / "fresh.sqlite"
    _archive(path)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh)) as new:
        legacy = db.execute(f"SELECT {_LEGACY_COLUMNS} FROM wake_targets ORDER BY agent").fetchall()
        attempts = db.execute("SELECT * FROM wake_attempts").fetchall()
        history = db.execute("SELECT id,via,connection FROM events ORDER BY id").fetchall()

        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(new, fresh, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (15,)
        schema = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
        assert db.execute(schema).fetchall() == new.execute(schema).fetchall()
        assert db.execute(f"SELECT {_LEGACY_COLUMNS} FROM wake_targets ORDER BY agent").fetchall() == legacy
        assert db.execute("SELECT generation,channel,repo_id,expires_at FROM wake_targets").fetchall() == [
            (0, None, None, None),
        ] * len(_LEGACY_STATES)
        assert db.execute("SELECT * FROM wake_attempts").fetchall() == attempts
        assert db.execute("SELECT id,via,connection FROM events ORDER BY id").fetchall() == history
        for table in _WAKE_TABLES:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        store_migrate.initialize(db, path, 102)

    backup, = tmp_path.glob("archive.sqlite.v14-backup-*")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (14,)
        assert db.execute(f"SELECT {_LEGACY_COLUMNS} FROM wake_targets ORDER BY agent").fetchall() == legacy
        assert db.execute("SELECT * FROM wake_attempts").fetchall() == attempts
        assert db.execute("SELECT id,via,connection FROM events ORDER BY id").fetchall() == history
        assert "generation" not in {row[1] for row in db.execute("PRAGMA table_info(wake_targets)")}


def test_fresh_dispatch_tracks_marks_per_generation_and_scopes_pauses(tmp_path: Path) -> None:
    path = tmp_path / "fresh.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        _seed(db)
        with db:
            db.execute("UPDATE wake_targets SET generation=2,channel='general',repo_id='repo-opaque',expires_at=200 "
                       "WHERE agent='codex-verified'")
            dispatch = (
                "INSERT INTO wake_dispatch(agent,generation,newest_event_id,notified_event_id,received_event_id,state,retry_at) "
                "VALUES ('codex-verified',?,?,?,?,?,?)"
            )
            db.execute(dispatch, (1, 2, 2, None, "revoked", None))
            # A foreground listener can receive work that was never sent to the host adapter.
            db.execute(dispatch, (2, 3, 1, 2, "queued", 102))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(dispatch, (2, 3, None, None, "queued", 103))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(dispatch, (3, 2, 3, None, "queued", 104))
            db.execute("INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state) "
                       "VALUES ('codex-verified',2,1,99,'sent')")
            pause = (
                "INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,"
                "send_count,last_sender,last_state_event_id,paused_at) VALUES (1,?,?,95,10,?,1,100)"
            )
            db.execute(pause, ("codex-approved", "codex-verified", "codex-approved"))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(pause, ("codex-verified", "codex-approved", "codex-verified"))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(pause, ("codex-off", "codex-verified", "codex-stale"))
        indexes = {row[1] for row in db.execute("PRAGMA index_list(wake_dispatch)")}
        assert "wake_dispatch_due" in indexes
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("action,target,result", [
    (sqlite3.SQLITE_CREATE_TABLE, "wake_dispatch_pauses", sqlite3.SQLITE_DENY),
    (sqlite3.SQLITE_CREATE_INDEX, "wake_dispatch_due", sqlite3.SQLITE_IGNORE),
])
def test_failed_v15_migration_rolls_back_all_wake_ddl_and_can_retry(
    tmp_path: Path, action: int, target: str, result: int,
) -> None:
    path = tmp_path / "retry.sqlite"
    _archive(path)
    with closing(sqlite3.connect(path)) as db:
        def deny(operation: int, name: str | None, *_: object) -> int:
            return result if (operation, name) == (action, target) else sqlite3.SQLITE_OK

        db.set_authorizer(deny)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 101)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (14,)
        assert db.execute("SELECT name FROM sqlite_schema WHERE name LIKE 'wake_dispatch%'").fetchall() == []
        assert "generation" not in {row[1] for row in db.execute("PRAGMA table_info(wake_targets)")}
        assert db.execute("SELECT count(*) FROM wake_targets").fetchone() == (len(_LEGACY_STATES),)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        store_migrate.initialize(db, path, 102)
        assert db.execute("PRAGMA user_version").fetchone() == (15,)
