"""Attachment schema invariants for archived and fresh boards."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import pytest

from agent_board import store_migrate, store_schema
from agent_board.store_schema import SCHEMA_VERSION
from agent_board.errors import MigrationFailed


def v12(path):
    archived = tuple(store_schema.WAKE_TARGET_V12 if ddl == store_schema.WAKE_TARGET_V5
                     else ddl for ddl in store_schema.SCHEMA_V11)
    with closing(sqlite3.connect(path)) as db, patch.object(store_migrate, "SCHEMA_VERSION", 12), patch.object(store_migrate, "SCHEMA", archived):
        store_migrate.initialize(db, path, 100)
        assert db.execute("PRAGMA user_version").fetchone() == (12,)


def test_archived_v12_matches_fresh_and_leaves_reopenable_backup(tmp_path):
    path, fresh = tmp_path / "archive.sqlite", tmp_path / "fresh.sqlite"
    v12(path)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh)) as new:
        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(new, fresh, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        schema = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
        assert db.execute(schema).fetchall() == new.execute(schema).fetchall()
        for table in ("attachments", "attachment_board_usage"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        store_migrate.initialize(db, path, 102)
    backup, = tmp_path.glob("archive.sqlite.v12-backup-*")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (12,)
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='attachments'").fetchone() is None


def test_failed_v13_migration_preserves_v12_and_can_retry(tmp_path):
    path = tmp_path / "retry.sqlite"
    v12(path)
    with closing(sqlite3.connect(path)) as db:
        def deny_usage(action, name, *_):
            if (action, name) == (sqlite3.SQLITE_CREATE_TABLE, "attachment_board_usage"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_usage)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 102)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (12,)
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='attachments'").fetchone() is None
        store_migrate.initialize(db, path, 103)
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
