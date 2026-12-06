"""Upgrade a populated v9 store and exercise the old opener's version fence."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import store_migrate, store_schema
from agent_board.errors import SchemaNew
from test_docs_migrate import _assert_history, _layout, seed_v7


def test_populated_v9_upgrade_and_backup_match_fresh_schema(tmp_path, monkeypatch):
    path = tmp_path / "upgrade.sqlite"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as fresh:
        seed_v7(db)
        with monkeypatch.context() as previous:
            previous.setattr(store_migrate, "SCHEMA_VERSION", 9)
            store_migrate.initialize(db, path, 99)
        with db:
            db.execute("INSERT INTO agents(rowid,name,kind,channels,tool_name) VALUES(99,'helper','other','[]','Demo CLI')")
        with closing(sqlite3.connect(":memory:")) as before:
            db.backup(before)
            store_migrate.initialize(db, path, 100)
            assert db.execute("PRAGMA user_version").fetchone() == (10,)
            assert db.execute("SELECT count(*) FROM slot_tickets").fetchone() == (0,)
            store_migrate.initialize(fresh, tmp_path / "fresh.sqlite", 100)
            assert _layout(db) == _layout(fresh)
            backup, = tmp_path.glob("upgrade.sqlite.v9-backup-*")
            with closing(sqlite3.connect(backup)) as old:
                assert old.execute("PRAGMA user_version").fetchone() == (9,)
                assert old.execute("SELECT count(*) FROM docs").fetchone()[0] > 0
                _assert_history(before, old)
                _assert_history(old, db)
                for conn in (old, db):
                    assert conn.execute("SELECT rowid,tool_name FROM agents WHERE name='helper'").fetchone() == (99, "Demo CLI")
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v9_opener_refuses_new_store_without_writing(tmp_path, monkeypatch):
    path = tmp_path / "new.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 9)
        with pytest.raises(SchemaNew):
            store_migrate.initialize(db, path, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (10,)
        assert not list(tmp_path.glob("*-backup-*"))


@pytest.mark.parametrize("action", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE])
def test_interrupted_holder_index_creation_leaves_v9_retriable(tmp_path, action):
    from agent_board.errors import MigrationFailed
    path = tmp_path / "partial.sqlite"
    with closing(sqlite3.connect(path)) as db:
        with db:
            for statement in store_schema.SCHEMA_V9:
                db.execute(statement)
            db.execute("INSERT INTO channels(channel) VALUES ('builder-room')")
            db.execute("PRAGMA user_version=9")
        def interrupt(op, name, *_):
            return action if (op, name) == (sqlite3.SQLITE_CREATE_INDEX, "slot_holder") else sqlite3.SQLITE_OK
        db.set_authorizer(interrupt)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (9,)
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='slot_tickets'").fetchone() is None
        store_migrate.initialize(db, path, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (10,)
        assert db.execute("SELECT channel FROM channels").fetchall() == [("builder-room",)]
