"""Upgrade a populated v9 store and exercise the old opener's version fence."""

from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from agent_board import store_migrate, store_schema
from agent_board.errors import SchemaNew
from test_docs_migrate import _assert_history, _layout, seed_v7


# The shared migration fixtures predate type annotations.
seed: Callable[[sqlite3.Connection], None] = seed_v7
layout: Callable[[sqlite3.Connection], object] = _layout
check_history: Callable[[sqlite3.Connection, sqlite3.Connection], None] = _assert_history


def test_populated_v9_upgrade_and_backup_match_fresh_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "upgrade.sqlite"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(tmp_path / "fresh.sqlite")) as fresh:
        seed(db)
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
            assert layout(db) == layout(fresh)
            backup, = tmp_path.glob("upgrade.sqlite.v9-backup-*")
            with closing(sqlite3.connect(backup)) as old:
                assert old.execute("PRAGMA user_version").fetchone() == (9,)
                assert old.execute("SELECT count(*) FROM docs").fetchone()[0] > 0
                check_history(before, old)
                check_history(old, db)
                for conn in (old, db):
                    assert conn.execute("SELECT rowid,tool_name FROM agents WHERE name='helper'").fetchone() == (99, "Demo CLI")
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v9_opener_refuses_new_store_without_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "new.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 9)
        with pytest.raises(SchemaNew):
            store_migrate.initialize(db, path, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (10,)
        assert not list(tmp_path.glob("*-backup-*"))


@pytest.mark.parametrize("action", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE])
def test_interrupted_holder_index_creation_leaves_v9_retriable(tmp_path: Path, action: int) -> None:
    from agent_board.errors import MigrationFailed
    path = tmp_path / "partial.sqlite"
    with closing(sqlite3.connect(path)) as db:
        with db:
            for statement in store_schema.SCHEMA_V9:
                db.execute(statement)
            db.execute("INSERT INTO channels(channel) VALUES ('builder-room')")
            db.execute("PRAGMA user_version=9")
        def interrupt(op: int, name: str | None, *_: object) -> int:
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


def test_earlier_lane_v10_preserves_holder_and_bounds_existing_waiter(tmp_path: Path) -> None:
    from agent_board.clock import FakeClock
    from agent_board.store import Store
    from agent_board import store_slots
    path = tmp_path / "earlier.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        for statement in (*store_schema.SCHEMA_V9, *store_schema.V10_SLOTS[:4]):
            db.execute(statement)
        db.execute("PRAGMA user_version=10")
        db.execute("INSERT INTO channels(channel) VALUES ('c')")
        db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'c','room','leads')")
        for name, held in (("a", 1), ("b", 0)):
            db.execute("""INSERT INTO agents(name,kind,channels) VALUES (?,'codex','["c"]')""", (name,))
            db.execute("INSERT INTO slot_tickets(name,agent,room,ttl,held,expires_at) VALUES ('suite',?,1,30,?,700)", (name, held))
    with closing(Store(path, clock=FakeClock(100))) as reopened:
        holder, waiter = store_slots.who(reopened, "a").slots
        assert holder.expires_at == 700 and 100 < waiter.expires_at <= 117
    backup, = tmp_path.glob("earlier.sqlite.v10-backup-*")
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute("SELECT expires_at FROM slot_tickets WHERE held=0").fetchone() == (700,)
        assert old.execute("SELECT 1 FROM sqlite_schema WHERE name='slot_requests'").fetchone() is None
