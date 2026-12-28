"""Upgrade a logical dump from 41e358b with its committed data still in the WAL."""

from contextlib import closing, contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import stat

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError, NotAllowed
from agent_board.store import Store
from agent_board.store_schema import SCHEMA_VERSION
from agent_board.store_identity import Session
from conftest import legacy_channels
from waits import MUST_HAPPEN

_FIXTURE = Path(__file__).parent / "fixtures/v3/board.sql"
_PRESERVED = ("agents", "claims", "decisions", "inbox", "sessions", "tasks", "verdicts")


def rows(db, sql):
    return [tuple(row) for row in db.execute(sql)]


@pytest.fixture
def legacy(tmp_path):
    path = tmp_path / "board.db"
    schema, data = _FIXTURE.read_text().split("-- WAL rows")
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(schema)
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.executescript(data.replace("/fixture/", str(tmp_path) + "/"))
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as main:
            assert rows(main, "SELECT count(*) FROM verdicts") == [(0,)]
            assert rows(main, "SELECT count(*) FROM inbox WHERE acked_at IS NOT NULL") == [(0,)]
        assert rows(writer, "SELECT count(*) FROM verdicts") == [(3,)]
        assert rows(writer, "SELECT count(*) FROM inbox WHERE acked_at IS NOT NULL") == [(1,)]
        yield path, writer


@contextmanager
def seed_v4(path, monkeypatch, *, clock=None):
    """Use today's CRUD methods with the frozen v4 layout to seed a temporary board."""
    from agent_board import store as store_module
    from agent_board import store_roles

    def initialize_v4(db, _path, _now):
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript((Path(__file__).parent / "fixtures/v4/schema.sql").read_text())

    with monkeypatch.context() as scoped:
        scoped.setattr(store_module, "initialize", initialize_v4)
        scoped.setattr(store_module.store_pickup, "reconcile", lambda db, written, now: None)
        # The frozen schema predates pickup obligations and never repositioned an existing inbox row.
        scoped.setattr(store_roles, "_HANDOVER_POSITION", "inbox.rowid")
        with closing(Store(path, clock=clock)) as store:
            yield store


def snapshot(db):
    return {name: rows(db, f"SELECT * FROM {name} ORDER BY rowid") for name in _PRESERVED}


def backups(path):
    return sorted(path.parent.glob(path.name + ".v3-backup-*"))


def inspect_backup(path, expected):
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
        assert rows(db, "PRAGMA integrity_check") == [("ok",)]
        assert rows(db, "PRAGMA user_version") == [(3,)]
        assert snapshot(db) == expected


def test_upgrade_preserves_history_and_backfills_routes(legacy, caplog):
    path, writer = legacy
    before = snapshot(writer)
    with caplog.at_level("INFO"), closing(Store(path, clock=FakeClock(701))) as store:
        db = store._db
        assert rows(db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
        assert rows(db, "PRAGMA foreign_keys") == [(1,)]
        assert rows(db, "PRAGMA foreign_key_check") == []
        for name, original in before.items():
            current = rows(db, f"SELECT * FROM {name} ORDER BY rowid")
            assert [r[: len(original[0])] for r in current] == original
        assert rows(db, "SELECT channel,lead,generation,git_dir,repo,branch FROM channels ORDER BY channel") == [
            ("A", "chief", 1, None, None, None),
            ("B", None, 0, None, None, None),
        ]
        assert rows(db, "SELECT channel,name,coordinator FROM teams ORDER BY channel,name") == [
            ("A", "claude", "chief"),
            ("A", "codex", None),
            ("A", "cursor", None),
            ("B", "codex", None),
        ]
        assert rows(
            db,
            "SELECT channel,agent,team FROM team_members WHERE agent IN ('helper','nested','owner') ORDER BY 1,2",
        ) == [
            ("A", "helper", "claude"),
            ("A", "nested", "claude"),
            ("B", "helper", "codex"),
        ]
        assert rows(db, "SELECT id FROM tasks WHERE team IS NULL ORDER BY id") == [(1,), (2,), (3,), (4,)]
        assert rows(db, "SELECT DISTINCT team FROM tasks WHERE builder='chief'") == [("claude",)]
        assert rows(db, "SELECT id FROM threads WHERE kind='task' ORDER BY id") == [(i,) for i in range(1, 10)]
        assert rows(db, "SELECT channel,name FROM threads WHERE kind='room' ORDER BY channel") == [
            ("A", "leads"),
            ("B", "leads"),
        ]
        assert rows(
            db,
            """SELECT DISTINCT t.channel,t.kind FROM events e JOIN threads t ON t.id=e.thread_id
                           WHERE e.type='coordinator.replaced'""",
        ) == [("A", "room")]
        assert rows(db, "SELECT route,route_name FROM questions ORDER BY id") == [
            ("agent", "lead"),
            ("lead", None),
        ]
        assert rows(db, "SELECT type,count(*) FROM events WHERE type LIKE 'claim.%' GROUP BY type ORDER BY type") == [
            ("claim.lost", 1),
            ("claim.stale", 2),
            ("claim.taken_over", 1),
        ]
        assert rows(
            db,
            """SELECT e.type FROM action_results a JOIN events e ON e.id=a.result_event_id
                           WHERE a.action='claim.taken_over'""",
        ) == [("claim.taken_over",)]
        assert "unrouted=4" in caplog.text and "reserved_names=1" in caplog.text
    (backup,) = backups(path)
    inspect_backup(backup, before)
    version = rows(writer, "PRAGMA data_version")
    with closing(Store(path)):
        assert rows(writer, "PRAGMA data_version") == version
    assert backups(path) == [backup]


def test_continuing_legacy_work_and_allocating_a_task(legacy):
    path, _ = legacy
    with closing(Store(path, clock=FakeClock(701))) as store:
        assert rows(store._db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
        assert len(store.list_tasks("chief", "A")) == 9
        assert store.handoff("chief", "T8").open_decisions
        assert store.sidebar_tasks(["A"])["A"][0].id == "T9"
        assert store.sidebar_pending(["A"])["A"][1]
        store.answer("chief", "Q-2", "Here")
        saved = store.read_thread("chief", "T4")[-1]
        with pytest.raises(NotAllowed):
            store.renew("foreign", "T4", "c-3")
        with pytest.raises(NotAllowed):
            store.takeover("foreign", "T4", path.parent / "replacement", cause=saved.cause)
        legacy_channels(store, "foreign", ["A", "B"], team="codex")
        assert store.renew("foreign", "T4", "c-3").id == "c-3"
        assert store.takeover("foreign", "T4", path.parent / "replacement", cause=saved.cause).id == "c-3"
        store.task_assign("chief", "T3", team="claude", claim_id="c-1")
        store.takeover("helper", "T3", path.parent / "another", from_claim="c-1")
        checkout = path.parent / "T5"
        checkout.mkdir()
        session = store.resume(Session("lead", "test", "04" * 32), "codex", cwd=checkout)
        assert store.authenticate(session).name == "lead"
        commit = "a" * 40
        request = store.review_request("lead", "T5", "c-4", commit)
        passed = store.verdict("reviewer", "T5", commit, "pass", "ok", cause=request.id)
        store.mark_done("chief", "T5", merged="b" * 40, cause=passed.id)
        assert store.verdict("reviewer", "T9", "abcdef0", "pass", "Reviewed", cause="e-33").id == "e-34"
        greatest = store._db.execute("SELECT max(id) FROM threads").fetchone()[0]
        created = store.create_task("chief", "A", "Next")
        assert created.task_id == f"T{greatest + 1}"


@pytest.mark.parametrize("fault", ["first_ddl", "version", "collision", "directory_sync"])
def test_upgrade_fault_leaves_v3_and_existing_backups_intact(legacy, monkeypatch, fault):
    path, writer = legacy
    before = snapshot(writer)
    original_schema = rows(writer, "SELECT sql FROM sqlite_schema ORDER BY name")
    connect = sqlite3.connect
    link = os.link
    sync = os.fsync

    def connect_with_fault(database, *args, **kwargs):
        db = connect(database, *args, **kwargs)
        if database == path:

            def authorize(action, arg1, arg2, *unused):
                if fault == "first_ddl" and action in (
                    sqlite3.SQLITE_CREATE_TABLE,
                    sqlite3.SQLITE_ALTER_TABLE,
                ):
                    return sqlite3.SQLITE_DENY
                if fault == "version" and (action, arg1, arg2) == (
                    sqlite3.SQLITE_PRAGMA,
                    "user_version",
                    str(SCHEMA_VERSION),
                ):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
        return db

    def collide(src, dst):
        Path(dst).write_bytes(b"older backup")
        return link(src, dst)

    def fail_directory_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("injected")
        return sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect_with_fault)
        if fault == "collision":
            patch.setattr(os, "link", collide)
        if fault == "directory_sync":
            patch.setattr(os, "fsync", fail_directory_sync)
        with pytest.raises(BoardError) as error:
            Store(path)
        assert error.value.code == "migration_failed"
    assert rows(writer, "PRAGMA user_version") == [(3,)]
    assert rows(writer, "SELECT sql FROM sqlite_schema ORDER BY name") == original_schema
    assert snapshot(writer) == before
    (backup,) = backups(path)
    if fault == "collision":
        assert backup.read_bytes() == b"older backup"
    else:
        inspect_backup(backup, before)
    with closing(Store(path)):
        assert len(backups(path)) == 2


def _open_worker(path, gate):
    gate.wait(timeout=MUST_HAPPEN)
    with closing(Store(path)) as store:
        assert rows(store._db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
        assert rows(store._db, "PRAGMA foreign_key_check") == []


def test_parallel_upgrades_preserve_one_complete_history(legacy):
    path, writer = legacy
    before = snapshot(writer)
    context = multiprocessing.get_context("spawn")
    gate = context.Barrier(4)
    workers = [context.Process(target=_open_worker, args=(path, gate)) for _ in range(4)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)
    assert rows(writer, "SELECT count(*) FROM threads") == [(11,)]
    assert backups(path)
    for backup in backups(path):
        inspect_backup(backup, before)


@pytest.mark.parametrize("version,code", [(1, "schema_old"), (SCHEMA_VERSION + 1, "schema_new")])
def test_unknown_version_is_untouched_even_without_tables(tmp_path, version, code):
    path = tmp_path / "board.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA user_version={version}")
    with pytest.raises(BoardError) as error:
        Store(path)
    assert error.value.code == code
    assert backups(path) == []
    with closing(sqlite3.connect(path)) as db:
        assert rows(db, "PRAGMA user_version") == [(version,)]


def test_writer_after_snapshot_invalidates_backup_for_this_upgrade(legacy, monkeypatch):
    path, writer = legacy
    before = snapshot(writer)
    link = os.link

    def concurrent_write(src, dst):
        link(src, dst)
        writer.execute("UPDATE inbox SET acked_at=123 WHERE acked_at IS NOT NULL")

    monkeypatch.setattr(os, "link", concurrent_write)
    with pytest.raises(BoardError) as error:
        Store(path)
    assert error.value.code == "migration_failed"
    assert rows(writer, "PRAGMA user_version") == [(3,)]
    assert rows(writer, "SELECT DISTINCT acked_at FROM inbox WHERE acked_at IS NOT NULL") == [(123,)]
    (backup,) = backups(path)
    inspect_backup(backup, before)


def test_v3_replay_defaults_use_the_bound_branch_and_empty_findings(legacy):
    path, _ = legacy
    with closing(Store(path)) as store:
        assert rows(store._db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
        store._db.execute("UPDATE channels SET branch='integration' WHERE channel='A'")
        verdict = store._saved_result("reviewer", "verdict", 24)
        done = store._saved_result("chief", "task.done", int(verdict.id[2:]))
        store._check_replay(verdict, {"findings": []})
        store._check_replay(done, {"into": "integration"})
        for event, payload in [(verdict, {"findings": ["P1"]}), (done, {"into": "main"})]:
            with pytest.raises(BoardError) as error:
                store._check_replay(event, payload)
            assert error.value.code == "cause_reused"


def test_backup_rejects_a_standalone_copy_missing_role_rows(legacy, monkeypatch):
    path, writer = legacy
    connect = sqlite3.connect

    class LoseRoleOnClose(sqlite3.Connection):
        def close(self):
            self.execute("DELETE FROM coordinators")
            self.commit()
            super().close()

    def damage_copy(database, *args, **kwargs):
        if isinstance(database, Path) and database.name.startswith(".board.db.v3-"):
            kwargs["factory"] = LoseRoleOnClose
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", damage_copy)
    with pytest.raises(BoardError) as error:
        Store(path)
    assert error.value.code == "migration_failed"
    assert rows(writer, "PRAGMA user_version") == [(3,)]
    assert backups(path) == []


def test_server_reports_successful_migration_at_info(legacy, caplog):
    from agent_board.server import create_server

    path, _ = legacy
    with caplog.at_level("INFO"), create_server(path, port=0, owner_token="fixture"):
        assert "migration_complete" in caplog.text
        assert [r.levelname for r in caplog.records if r.msg.startswith("migration_complete")] == ["INFO"]
        assert "unrouted=4" in caplog.text
        assert "Migration fixture" not in caplog.text
        assert "Named recipient?" not in caplog.text


def test_dangling_v3_task_reference_cannot_become_a_room_event(legacy):
    path, writer = legacy
    # 10 is absent in v3 and will be the first migrated room.
    writer.execute("UPDATE events SET task_id=10 WHERE type='post'")
    assert rows(writer, "PRAGMA foreign_key_check")
    with pytest.raises(BoardError) as error:
        Store(path)
    assert error.value.code == "migration_failed"
    assert rows(writer, "PRAGMA user_version") == [(3,)]
    (backup,) = backups(path)
    inspect_backup(backup, snapshot(writer))


def test_ddl_statements_allow_semicolons_inside_literals(tmp_path, monkeypatch):
    from agent_board import store_migrate

    monkeypatch.setattr(
        store_migrate,
        "SCHEMA",
        (
            *store_migrate.SCHEMA,
            "CREATE TABLE example(value TEXT DEFAULT 'one;two')",
        ),
    )
    with closing(Store(tmp_path / "board.db")) as store:
        store._db.execute("INSERT INTO example DEFAULT VALUES")
        assert rows(store._db, "SELECT value FROM example") == [("one;two",)]


def test_migration_failure_logs_one_stable_step_without_error_text(legacy, monkeypatch, caplog):
    path, _ = legacy

    def fail(*args):
        raise OSError("sensitive fixture text")

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(BoardError) as error:
        Store(path)
    assert error.value.code == "migration_failed"
    assert [r.getMessage() for r in caplog.records] == ["migration_failed stage=backup_publish"]
    assert "sensitive fixture text" not in caplog.text


def test_migrated_room_accepts_discussion_and_preserves_old_task_links(legacy):
    path, _ = legacy
    with closing(Store(path)) as store:
        r = "R10"
        existing = store.read_thread("owner", r, snapshot=True)
        assert all(e.subject == r and e.task_id is None for e in existing)
        assert store.read_thread("owner", "T1", snapshot=True)[0].subject == "T1"
        asked = store.ask("helper", r, "@lead", "After upgrade")
        answered = store.answer("chief", asked.data["question_id"], "Done")
        assert store.read_thread("helper", r, limit=2) == [asked, answered]


@pytest.mark.parametrize("opaque", ["/repo/src/legacy.py", "../src/legacy.py", ""])
def test_migrated_opaque_owned_paths_only_conflict_on_exact_match(legacy, opaque):
    path, writer = legacy
    # v3 allowed both tasks to name the same arbitrary string.
    for task, builder in [(1, "helper"), (2, "nested")]:
        writer.execute("UPDATE tasks SET owned_files=?,builder=? WHERE id=?", (json.dumps([opaque]), builder, task))
    # Distinct opaque spellings remain independent, including an absolute path's child.
    writer.execute("UPDATE tasks SET owned_files=? WHERE id=4", (json.dumps([opaque + "/child"]),))
    clock = FakeClock(701)
    with closing(Store(path, clock=clock)) as store:
        normal = store.create_task("chief", "A", "Independent", owned_files=["src/new.py"]).task_id
        store.task_assign("chief", normal, builder="nested")
        original = store.claim("helper", "T1", worktree=path.parent / "first")
        with pytest.raises(BoardError) as conflict:
            store.claim("nested", "T2", worktree=path.parent / "duplicate")
        assert conflict.value.code == "files_overlap"
        store.claim("nested", normal, worktree=path.parent / "independent")
        clock.advance(601)
        resumed = store.takeover("nested", "T1", path.parent / "replacement-tree", from_claim=original.id)
        assert resumed.task_id == "T1"
        with pytest.raises(BoardError) as invalid:
            store.create_task("chief", "A", "New invalid input", owned_files=[opaque])
        assert invalid.value.code == "invalid_input"


@pytest.mark.parametrize("route_stale", [False, True])
def test_stale_migrated_claim_can_move_past_overlapping_ready_peer(legacy, route_stale):
    path, writer = legacy
    writer.execute("UPDATE tasks SET owned_files=?,builder='nested' WHERE id=2", ('["src/store.py"]',))
    if route_stale:
        # T3 is already stale in v3, and its cross-channel builder leaves it unrouted at upgrade.
        writer.execute("UPDATE tasks SET owned_files=? WHERE id=3", ('["src/store.py"]',))
    else:
        writer.execute("UPDATE tasks SET owned_files=?,builder='helper' WHERE id=1", ('["src/store.py"]',))
    clock = FakeClock(701)
    with closing(Store(path, clock=clock)) as store:
        if route_stale:
            task, expected = "T3", "c-1"
            store.task_assign("chief", task, team="claude", claim_id=expected)
        else:
            task = "T1"
            expected = store.claim("helper", task, worktree=path.parent / "first").id
            clock.advance(601)
        with pytest.raises(BoardError) as blocked:
            store.claim("nested", "T2", worktree=path.parent / "peer")
        assert blocked.value.code == "files_overlap"
        resumed = store.takeover("nested", task, path.parent / "new-tree", from_claim=expected)
        assert resumed.agent == "nested"
        with pytest.raises(BoardError) as still_blocked:
            store.claim("nested", "T2", worktree=path.parent / "peer")
        assert still_blocked.value.code == "files_overlap"


@pytest.mark.parametrize("route_stale", [False, True])
def test_stale_transfer_respects_another_active_reservation(legacy, route_stale):
    path, writer = legacy
    writer.execute("UPDATE tasks SET owned_files=? WHERE id IN (3,4)", ('["src/store.py"]',))
    if not route_stale:
        writer.execute("UPDATE tasks SET builder='helper' WHERE id=3")
        writer.execute("UPDATE claims SET agent='helper' WHERE id=1")
    with closing(Store(path, clock=FakeClock(701))) as store:
        with pytest.raises(BoardError) as blocked:
            if route_stale:
                store.task_assign("chief", "T3", team="claude", claim_id="c-1")
            else:
                store.takeover("nested", "T3", path.parent / "new-tree", from_claim="c-1")
        assert blocked.value.code == "files_overlap"
        assert store.handoff("chief", "T3").claim_id == "c-1"
