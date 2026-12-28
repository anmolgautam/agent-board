"""Check the terminal binding migration on isolated fresh and populated stores."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import store_directed_index, store_migrate, store_schema
from agent_board.errors import MigrationFailed
from agent_board.store import Store
from test_store_wake import _attempt, _pickup


def history(db):
    targets = "rowid, agent, method, thread_uuid, state, session_handle, approved_by, nonce_hash, nonce_until, set_at"
    return [
        db.execute(f"SELECT {columns} FROM {name} ORDER BY rowid").fetchall()
        for name, columns in (("wake_targets", targets), ("pickups", "rowid, *"), ("wake_attempts", "rowid, *"))
    ]


def archived_board(path, monkeypatch):
    with monkeypatch.context() as archived:
        archived.setattr(store_migrate, "SCHEMA_VERSION", 11)
        archived.setattr(store_migrate, "SCHEMA", (*store_schema.SCHEMA_V10, *store_directed_index.DDL))
        with closing(Store(path)) as store:
            rex = store.join("rex", "codex", channels=["board"])
            store.join("ada", "claude", channels=["board"])
            store.join("peer", "claude", channels=["board"])
            store.join("quiet", "claude", channels=["board"])
            with store._write():
                store._db.execute(
                    """INSERT INTO wake_targets(rowid, agent, method, thread_uuid, state, session_handle,
                           approved_by, nonce_hash, nonce_until, set_at)
                       VALUES (81,'rex','codex_queue',?,'approved',?,'ada','fixture-digest',120,100)""",
                    ("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", rex.handle),
                )
                store._db.execute("INSERT INTO wake_targets(agent,method,state,set_at) VALUES ('peer','parent','off',100)")
                store._db.execute("INSERT INTO wake_targets(agent,method,state,set_at) VALUES ('quiet','none','off',101)")
            _, pickup = _pickup(store)
            _attempt(store, pickup, "W", "rex", 100)
            _attempt(store, None, "H", "rex", 100)


def test_upgrade_keeps_wake_history_and_matches_fresh_schema(tmp_path, monkeypatch):
    path = tmp_path / "upgrade.sqlite"
    fresh_path = tmp_path / "fresh.sqlite"
    archived_board(path, monkeypatch)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh_path)) as fresh:
        before = history(db)
        assert all(before)
        store_migrate.initialize(db, path, 200)
        store_migrate.initialize(fresh, fresh_path, 200)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert history(db) == before
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        schema = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
        assert db.execute(schema).fetchall() == fresh.execute(schema).fetchall()
        backup, = tmp_path.glob("upgrade.sqlite.v11-backup-*")
        with closing(sqlite3.connect(backup)) as original:
            assert original.execute("PRAGMA user_version").fetchone() == (11,)
            assert history(original) == before
        store_migrate.initialize(db, path, 201)
        assert history(db) == before
        with db:
            db.execute("""INSERT INTO wake_targets(agent,method,thread_uuid,state,approved_by,set_at)
                          VALUES ('ada','claude_channel','bbbbbbbb-cccc-4ddd-8eee-ffffffffffff','pending',NULL,202)""")
    with closing(sqlite3.connect(path)) as reopened:
        store_migrate.initialize(reopened, path, 203)
        assert reopened.execute("SELECT method,state,thread_uuid FROM wake_targets WHERE agent='ada'").fetchone() == (
            "claude_channel", "pending", "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff",
        )
        assert reopened.execute("SELECT method,state,thread_uuid FROM wake_targets WHERE agent='quiet'").fetchone() == (
            "none", "off", None,
        )


def test_binding_field_rule_is_enforced_on_fresh_store(tmp_path):
    with closing(Store(tmp_path / "fresh.sqlite")) as store:
        store.join("peer", "claude", channels=["board"])
        with store._write():
            db = store._db
            insert = "INSERT INTO wake_targets(agent,method,thread_uuid,state,set_at) VALUES ('peer',?,?,'pending',100)"
            for method in ("codex_queue", "claude_channel", "parent", "none"):
                bound = method in ("codex_queue", "claude_channel")
                with pytest.raises(sqlite3.IntegrityError):
                    db.execute(insert, (method, None if bound else "binding"))
                db.execute(insert, (method, "binding" if bound else None))
                db.execute("DELETE FROM wake_targets")
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(insert, ("unknown", None))


def test_failed_table_replacement_keeps_v11_retriable(tmp_path, monkeypatch):
    path = tmp_path / "partial.sqlite"
    archived_board(path, monkeypatch)
    with closing(sqlite3.connect(path)) as db:
        before = history(db)

        def interrupt(op, name, *_):
            if (op, name) == (sqlite3.SQLITE_CREATE_TABLE, "wake_targets"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(interrupt)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 200)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (11,)
        assert history(db) == before
        store_migrate.initialize(db, path, 201)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert history(db) == before
