"""Exercise v10 mail, migration recovery and the archived opener with temporary boards."""

from contextlib import closing
import json
import sqlite3
from time import perf_counter

import pytest

from agent_board import store_actions, store_migrate, store_schema
from agent_board.errors import MigrationFailed, SchemaNew
from conftest import BUILDER, COORDINATOR, REVIEWER
from test_directed_index import params, reference, seed_posts

CHANNEL = "#ctx-fix"


def legacy_event(db, task, kind, author, data, recipients, *, cause=None):
    number = db.execute(
        "INSERT INTO events(thread_id,type,author,created_at,state,data,cause) VALUES (?,?,?,100,'ready',?,?)",
        (task, kind, author, json.dumps(data), cause),
    ).lastrowid
    db.executemany("INSERT INTO inbox(agent,event_id) VALUES (?,?)", ((agent, number) for agent in recipients))
    return number


def legacy(path):
    # Seed the archived schema directly so current Store write hooks never run against v10.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        for ddl in (*store_schema.SCHEMA_V9, *store_schema.V10_SLOTS):
            db.execute(ddl)
        db.execute("PRAGMA user_version=10")
        db.executemany(
            "INSERT INTO agents(name,kind,channels,joined_by) VALUES (?,?,?,?)",
            ((name, kind, json.dumps([CHANNEL]), parent) for name, kind, parent in (
                (COORDINATOR, "claude", None), (BUILDER, "codex", None), (REVIEWER, "claude", None),
                ("peer", "claude", COORDINATOR),
            )),
        )
        db.execute("INSERT INTO channels(channel,lead) VALUES (?,?)", (CHANNEL, COORDINATOR))
        db.execute("INSERT INTO teams(channel,name,coordinator) VALUES (?,'claude',?)", (CHANNEL, COORDINATOR))
        db.executemany("INSERT INTO team_members(channel,agent,team) VALUES (?,?,'claude')",
                       ((CHANNEL, name) for name in (COORDINATOR, BUILDER, REVIEWER, "peer")))
        task = db.execute("INSERT INTO threads(channel,kind) VALUES (?,'task')", (CHANNEL,)).lastrowid
        db.execute(
            "INSERT INTO tasks(id,channel,builder,reviewer,owned_files,state,team) VALUES (?,?,?,?,'[]','ready','claude')",
            (task, CHANNEL, BUILDER, REVIEWER),
        )
        assignment = legacy_event(db, task, "task.create", COORDINATOR, {"brief": "Sample"}, (BUILDER, REVIEWER))
        db.execute(
            "INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at) VALUES (?,?,'assignment',?,?,100)",
            (assignment, task, f"T{task}", BUILDER),
        )
        legacy_event(db, task, "post", BUILDER, {"text": "Peer chatter", "mentions": []}, (COORDINATOR,))
        acked = legacy_event(db, task, "post", BUILDER, {"text": "@lead", "mentions": [COORDINATOR]}, (COORDINATOR,))
        legacy_event(db, task, "post", REVIEWER, {"text": "@lead again", "mentions": [COORDINATOR]}, (COORDINATOR,))
        db.execute("UPDATE inbox SET acked_at=100 WHERE agent=? AND event_id=?", (COORDINATOR, acked))

        asked = legacy_event(db, task, "question.ask", COORDINATOR,
                             {"question_id": "Q-1", "target": REVIEWER, "question": "For you"}, (REVIEWER,))
        answer = legacy_event(db, task, "question.answer", REVIEWER,
                              {"question_id": "Q-1", "answer": "Here"}, (COORDINATOR,), cause=asked)
        copied = legacy_event(db, task, "question.ask", BUILDER,
                              {"question_id": "Q-2", "target": "peer", "question": "Dispatch"}, ("peer", COORDINATOR))
        db.executemany(
            "INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,answer_event_id,route,route_name) "
            "VALUES (?,?,?,?,?,?,?,'agent',?)",
            ((1, task, COORDINATOR, REVIEWER, "For you", asked, answer, REVIEWER),
             (2, task, BUILDER, "peer", "Dispatch", copied, None, "peer")),
        )
        db.execute("INSERT INTO parent_copies(parent,event_id,for_agent) VALUES (?,?,'peer')", (COORDINATOR, copied))
        claim = db.execute("INSERT INTO claims(task_id,agent,worktree,superseded) VALUES (?,?,?,1)",
                           (task, COORDINATOR, "checkout")).lastrowid
        legacy_event(db, task, "claim.lost", None, {"claim_id": f"c-{claim}"}, (COORDINATOR,))
        legacy_event(db, task, "pickup.nudge", None, {"target": "peer"}, (COORDINATOR,))
    return task, acked


def test_v10_backfill_preserves_all_routes_and_reopens_old_acked_mail(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite"
    _, acked = legacy(path)
    actors = (COORDINATOR, BUILDER, REVIEWER, "peer")
    with closing(sqlite3.connect(path)) as db:
        expected = {actor: reference(db, actor) for actor in actors}
        kinds = [db.execute("SELECT type FROM events WHERE id=?", (event,)).fetchone()[0]
                 for event in expected[COORDINATOR]]
        assert kinds == ["post", "question.answer", "question.ask", "claim.lost", "pickup.nudge"]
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
    task, _ = legacy(path)
    with closing(sqlite3.connect(path)) as db, db:
        seed_posts(db, task, 100_000)
        if half_read:
            db.execute("UPDATE inbox SET acked_at=100 WHERE event_id % 2=0")
        tail = legacy_event(db, task, "post", BUILDER,
                            {"text": "@lead at the end", "mentions": [COORDINATOR]}, (COORDINATOR,))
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
        assert tail in store_actions._actions(db, params(), directed=True)
        assert len(list(tmp_path.glob("*.v10-backup-*"))) == 1


@pytest.mark.parametrize("fault", [sqlite3.SQLITE_IGNORE, sqlite3.SQLITE_DENY])
def test_skipped_or_failed_trigger_install_keeps_original_database_usable(tmp_path, fault):
    path = tmp_path / "retry.sqlite"
    task, _ = legacy(path)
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
