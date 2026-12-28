"""Wake dispatch storage on new boards and archives that have only legacy wake targets."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sqlite3
from threading import Barrier
from unittest.mock import patch

import pytest

from agent_board import store_migrate, store_repo, store_schema
from agent_board.errors import MigrationFailed
from agent_board.store import Store
from conftest import init_committed_git
from waits import MUST_HAPPEN


_V14 = (*store_schema.SCHEMA_V13, *store_schema.PROVENANCE_COLUMNS, *store_schema.V14_TABLES)
_LEGACY_COLUMNS = "agent,method,thread_uuid,state,session_handle,approved_by,nonce_hash,nonce_until,set_at"
_LEGACY_STATES = ("pending", "approved", "verified", "stale", "off", "failed")
_WAKE_TABLES = ("wake_dispatch", "wake_dispatch_attempts", "wake_dispatch_pauses")
_REPO_ID = "a" * 32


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


def _activate(db: sqlite3.Connection, window: str = "test-window-3", expires_at: float = 200) -> int:
    return db.execute(
        "UPDATE wake_targets SET generation=generation_floor+1,generation_floor=generation_floor+1,"
        "channel='general',repo_id=?,expires_at=? "
        "WHERE agent='codex-verified' AND generation=0 AND state='verified' AND session_handle=?",
        (_REPO_ID, expires_at, window),
    ).rowcount


def test_v15_preserves_legacy_wake_targets_and_history(tmp_path: Path) -> None:
    path, fresh = tmp_path / "archive.sqlite", tmp_path / "fresh.sqlite"
    _archive(path)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(fresh)) as new:
        legacy = db.execute(f"SELECT {_LEGACY_COLUMNS} FROM wake_targets ORDER BY agent").fetchall()
        attempts = db.execute("SELECT * FROM wake_attempts").fetchall()
        history = db.execute("SELECT id,via,connection FROM events ORDER BY id").fetchall()

        store_migrate.initialize(db, path, 101)
        store_migrate.initialize(new, fresh, 101)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        schema = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
        assert db.execute(schema).fetchall() == new.execute(schema).fetchall()
        assert db.execute(f"SELECT {_LEGACY_COLUMNS} FROM wake_targets ORDER BY agent").fetchall() == legacy
        assert db.execute("SELECT generation,generation_floor,channel,repo_id,expires_at FROM wake_targets").fetchall() == [
            (0, 0, None, None, None),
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
            assert _activate(db) == 1
            db.execute("UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL WHERE agent='codex-verified'")
            assert _activate(db) == 1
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


def test_legacy_window_rebind_invalidates_the_active_generation_and_its_dispatch(tmp_path: Path) -> None:
    path = tmp_path / "rebind.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        _seed(db)
        target = "SELECT generation,generation_floor,channel,repo_id,expires_at FROM wake_targets WHERE agent='codex-verified'"
        with db:
            assert _activate(db) == 1
            db.execute("INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at) "
                       "VALUES ('codex-verified',1,1,'queued',101)")
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE wake_targets SET generation_floor=0 WHERE agent='codex-verified'")
            db.execute("UPDATE wake_targets SET thread_uuid='next-thread',session_handle='next-window',state='pending' "
                       "WHERE agent='codex-verified'")
            assert db.execute(target).fetchone() == (0, 1, None, None, None)
            old_dispatch = "SELECT state,retry_at FROM wake_dispatch WHERE agent='codex-verified' AND generation=1"
            assert db.execute(old_dispatch).fetchone() == ("expired", None)
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE wake_targets SET generation=1,channel='general',repo_id=?,expires_at=200 "
                           "WHERE agent='codex-verified'", (_REPO_ID,))
            assert _activate(db, "next-window") == 0
            db.execute("UPDATE wake_targets SET state='verified' WHERE agent='codex-verified'")
            assert _activate(db) == 0
            assert _activate(db, "next-window", 210) == 1
            assert db.execute(target).fetchone() == (2, 2, 'general', _REPO_ID, 210)
            assert db.execute(old_dispatch).fetchone() == ("expired", None)


def test_concurrent_activation_has_one_winner(tmp_path: Path) -> None:
    path = tmp_path / "activate.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        _seed(db)
    starting = Barrier(2)

    def activate() -> int:
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            starting.wait(timeout=MUST_HAPPEN)
            db.execute("BEGIN IMMEDIATE")
            return _activate(db)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(activate), pool.submit(activate)
        assert sorted([first.result(timeout=10), second.result(timeout=10)]) == [0, 1]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT generation,generation_floor FROM wake_targets WHERE agent='codex-verified'").fetchone() == (1, 1)


@pytest.mark.parametrize("state,generation,expiry,status", [
    ("pending", 0, None, "awaiting_verification"),
    ("approved", 0, None, "awaiting_verification"),
    ("verified", 0, None, "awaiting_verification"),
    ("stale", 0, None, "expired"),
    ("off", 0, None, "revoked"),
    ("failed", 0, None, "failed_setup"),
    ("pending", 2, 101, "awaiting_verification"),
    ("approved", 2, 101, "awaiting_verification"),
    ("verified", 2, None, "awaiting_verification"),
    ("verified", 2, 101, "ready"),
    ("verified", 2, 100, "expired"),
    ("verified", 2, 99, "expired"),
    ("stale", 2, 101, "expired"),
    ("off", 2, 101, "revoked"),
    ("failed", 2, 101, "failed_setup"),
])
def test_legacy_and_verified_binding_status(state: str, generation: int, expiry: float | None, status: str) -> None:
    from agent_board.store_wake_binding import binding_status

    assert binding_status(state, generation, expiry, 100) == status


def test_dispatch_rejects_unrecoverable_state_and_multiple_active_generations(tmp_path: Path) -> None:
    path = tmp_path / "active.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        _seed(db)
        with db:
            insert = ("INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at,lease_until) "
                      "VALUES ('codex-verified',?,1,?,?,?)")
            for state, retry, lease in (("queued", None, None), ("deferred", "soon", None), ("dispatching", None, None)):
                with pytest.raises(sqlite3.IntegrityError):
                    db.execute(insert, (1, state, retry, lease))
            db.execute(insert, (1, "queued", 100.5, None))
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(insert, (2, "queued", 100.5, None))
            db.execute("UPDATE wake_dispatch SET state='revoked',retry_at=NULL WHERE agent='codex-verified'")
            db.execute(insert, (2, "dispatching", None, 120.5))


def test_repo_id_backfill_fills_only_attached_channels_and_does_not_remint(tmp_path: Path) -> None:
    path = tmp_path / "attached-v14.sqlite"
    _archive(path)
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("INSERT INTO channels(channel,git_dir,repo) VALUES ('attached','/test/project/.git','/test/project')")
        with patch.object(store_migrate.secrets, "token_hex", return_value=_REPO_ID):
            store_migrate.initialize(db, path, 101)
        ids = "SELECT channel,repo_id FROM channels ORDER BY channel"
        assert db.execute(ids).fetchall() == [("attached", _REPO_ID), ("general", None)]
        with patch.object(store_migrate.secrets, "token_hex", side_effect=AssertionError("remint")):
            store_migrate.initialize(db, path, 102)
        assert db.execute(ids).fetchall() == [("attached", _REPO_ID), ("general", None)]
        with pytest.raises(sqlite3.IntegrityError), db:
            db.execute("UPDATE channels SET repo_id=NULL WHERE channel='attached'")


def test_direct_checkout_assignment_also_mints_a_stable_id(tmp_path: Path) -> None:
    path = tmp_path / "direct.sqlite"
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        with db:
            db.execute("INSERT INTO channels(channel) VALUES ('general')")
            db.execute("UPDATE channels SET git_dir='/test/source/.git' WHERE channel='general'")
            db.execute("INSERT INTO channels(channel,git_dir) VALUES ('other','/test/other/.git')")
            ids = "SELECT repo_id FROM channels ORDER BY channel"
            first_ids = db.execute(ids).fetchall()
            assert all(re.fullmatch("[0-9a-f]{32}", repo_id) for (repo_id,) in first_ids)
            db.execute("UPDATE channels SET git_dir='/test/new-location/.git' WHERE channel='general'")
            assert db.execute(ids).fetchall() == first_ids


@pytest.mark.parametrize("entry", ["owner", "up", "join"])
def test_new_attachment_mints_and_reuses_an_opaque_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str) -> None:
    home = tmp_path / "git-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    directory = tmp_path / "project"
    init_committed_git(directory)
    store_repo.git(directory, "branch", "working")
    repository = store_repo.Repository.inspect(directory)

    def attach(store: Store, actor: str) -> None:
        if entry == "owner":
            result = store_repo.owner_attach(store, {"channel": "pilot", "repo": str(directory), "branch": "working"})
            assert result["action"] in ("created", "kept")
        elif entry == "up":
            store.up(actor, "codex", "pilot", repository, branch="working")
        else:
            store.join(actor, "codex", channels=["pilot"], repository=repository)

    with closing(Store(tmp_path / "attach.sqlite")) as store:
        attach(store, "codex-first")
        repo_id, = store._db.execute("SELECT repo_id FROM channels WHERE channel='pilot'").fetchone()
        assert re.fullmatch("[0-9a-f]{32}", repo_id)
        attach(store, "codex-second")
        assert store._db.execute("SELECT repo_id FROM channels WHERE channel='pilot'").fetchone()[0] == repo_id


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
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
