"""Exercise v10 mail, migration recovery and the archived opener with temporary boards."""

from contextlib import closing
import sqlite3
from time import perf_counter
from unittest.mock import patch

import pytest

from agent_board import store_actions, store_migrate, store_schema
from agent_board.errors import MigrationFailed, SchemaNew
from agent_board.store import Store
from agent_board.store_wake_controls import parent_route
from conftest import BUILDER, COORDINATOR, REVIEWER
from test_directed_index import params, reference, seed_posts

CHANNEL = "#ctx-fix"


def legacy(path):
    archived = (*store_schema.SCHEMA_V9, *store_schema.V10_SLOTS)
    with patch.object(store_migrate, "SCHEMA_VERSION", 10), patch.object(store_migrate, "SCHEMA", archived):
        s = Store(path)
    try:
        s.bootstrap_owner("claude", channels=[CHANNEL])
        lead = s.join(COORDINATOR, "claude", channels=[CHANNEL])
        s.join(BUILDER, "codex", channels=[CHANNEL], team="claude")
        s.join(REVIEWER, "claude", channels=[CHANNEL], team="claude")
        s.coordinator_take(COORDINATOR, CHANNEL)
        child = s.join("peer", "claude", parent=lead)
        with s._write() as now:
            parent_route(s._db, COORDINATOR, child.name, "on", now)
        task = s.create_task(COORDINATOR, CHANNEL, "Sample", builder=BUILDER, reviewer=REVIEWER).task_id
        s.post(BUILDER, task, "Peer chatter")
        mentioned = s.post(BUILDER, task, "@lead")
        s.post(REVIEWER, task, "@lead again")
        s.ack(COORDINATOR, [mentioned.id])
        q = s.ask(COORDINATOR, task, REVIEWER, "For you")
        s.answer(REVIEWER, q.data["question_id"], "Here")
        s.ask(BUILDER, task, child.name, "Dispatch")
        with s._write() as now:
            db = s._db
            t = int(task[1:])
            claim = db.execute("INSERT INTO claims(task_id,agent,worktree,superseded) VALUES (?,?,?,1)",
                               (t, COORDINATOR, "checkout")).lastrowid
            s._write_event(t, "claim.lost", None, "ready", now, {"claim_id": f"c-{claim}"}, {COORDINATOR})
            s._write_event(t, "pickup.nudge", None, "ready", now, {"target": child.name}, {COORDINATOR})
        return s, t, int(mentioned.id[2:])
    except BaseException:
        s.close()
        raise


def test_v10_backfill_preserves_all_routes_and_reopens_old_acked_mail(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite"
    old, _, acked = legacy(path)
    actors = (COORDINATOR, BUILDER, REVIEWER, "peer")
    with closing(old):
        expected = {actor: reference(old._db, actor) for actor in actors}
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 100)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        assert [r[0] for r in db.execute("SELECT count(*) FROM directed_backfill")] == [0]
        for actor in actors:
            assert store_actions._actions(db, params(actor), directed=True) == expected[actor]
        assert db.execute("SELECT directed_candidate FROM inbox WHERE agent=? AND event_id=?", (COORDINATOR, acked)).fetchone() == (1,)
        with db:
            db.execute("UPDATE inbox SET acked_at=NULL WHERE agent=? AND event_id=?", (COORDINATOR, acked))
        assert acked in store_actions._actions(db, params(), directed=True)
        assert store_actions._actions(db, params(), directed=True) == reference(db)
        monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 10)
        with pytest.raises(SchemaNew):
            store_migrate.initialize(db, path, 100)


@pytest.mark.parametrize("half_read", [False, True], ids=["unread", "mixed"])
def test_large_backfill_commits_and_resumes_at_batch_boundary(tmp_path, monkeypatch, half_read):
    path = tmp_path / "large.sqlite"
    old, t, _ = legacy(path)
    with closing(old):
        with old._write():
            seed_posts(old._db, t, 100_000)
            if half_read:
                old._db.execute("UPDATE inbox SET acked_at=100 WHERE event_id % 2=0")
        tail = old.post(BUILDER, f"T{t}", "@lead at the end")
    from agent_board import store_directed_index

    checkpoints = []
    step = store_directed_index.backfill_batch

    def interrupt(db):
        cursor = db.execute("SELECT last_rowid FROM directed_backfill").fetchone()
        if cursor:
            checkpoints.append(cursor[0])
        if len(checkpoints) == 3:
            raise sqlite3.OperationalError("simulated interruption")
        return step(db)

    with closing(sqlite3.connect(path)) as db:
        start = perf_counter()
        with monkeypatch.context() as broken:
            broken.setattr(store_directed_index, "backfill_batch", interrupt)
            with pytest.raises(MigrationFailed):
                store_migrate.initialize(db, path, 100)
        assert checkpoints == [0, 512, 1024]
        assert db.execute("SELECT last_rowid FROM directed_backfill").fetchone() == (1024,)
        assert db.execute("PRAGMA user_version").fetchone() == (store_schema.SCHEMA_VERSION,)
        store_migrate.initialize(db, path, 101)
        print("100,000 peer rows + mixed mail upgrade seconds (including backup and interruption), half_read =", half_read,
              round(perf_counter() - start, 3))
        assert not db.execute("SELECT 1 FROM directed_backfill").fetchone()
        assert store_actions._actions(db, params(), directed=True) == reference(db)
        assert int(tail.id[2:]) in store_actions._actions(db, params(), directed=True)
        assert len(list(tmp_path.glob("*.v10-backup-*"))) == 1


@pytest.mark.parametrize("fault", [sqlite3.SQLITE_IGNORE, sqlite3.SQLITE_DENY])
def test_skipped_or_failed_trigger_install_keeps_original_database_usable(tmp_path, fault):
    path = tmp_path / "retry.sqlite"
    old, task, _ = legacy(path)
    old.close()
    with closing(sqlite3.connect(path)) as db:
        def fail_trigger(op, name, *_):
            if op == sqlite3.SQLITE_CREATE_TRIGGER and name == "directed_delivery":
                return fault
            return sqlite3.SQLITE_OK

        db.set_authorizer(fail_trigger)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        db.set_authorizer(None)
        assert db.execute("PRAGMA user_version").fetchone() == (10,)
        assert not db.execute("SELECT 1 FROM pragma_table_info('inbox') WHERE name='directed_candidate'").fetchone()
        # A failed upgrade must leave an ordinary v10 post writable.
        with db:
            post = db.execute("""INSERT INTO events(thread_id,type,author,created_at,state,data)
                                 VALUES (?,'post',?,100,'ready',json_object('mentions',json_array(?)))""",
                              (task, BUILDER, COORDINATOR)).lastrowid
            db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (COORDINATOR, post))
        store_migrate.initialize(db, path, 101)
        assert post in store_actions._actions(db, params(), directed=True)
        assert store_actions._actions(db, params(), directed=True) == reference(db)
