"""Compare indexed delivery with the v10 reference and count actual SQLite work."""

import json
import random
import sqlite3
from statistics import median
from time import perf_counter

import pytest

from agent_board import store_actions
from conftest import BUILDER, COORDINATOR, REVIEWER
from test_wait import waits  # noqa: F401


# Snapshot of the v10 notice predicate. Duty sources are shared by both readers.
V10_NOTICES = """
    e.type='claim.lost' AND
    EXISTS (SELECT 1 FROM claims c WHERE c.id=CAST(substr(json_extract(e.data,'$.claim_id'),3) AS INTEGER)
        AND json_extract(e.data,'$.claim_id')='c-'||c.id AND c.agent=:actor AND c.task_id=th.id)

    OR e.type='post' AND e.author IS NOT :actor AND json_type(e.data,'$.mentions')='array'
       AND EXISTS (SELECT 1 FROM json_each(e.data,'$.mentions') WHERE value=:actor)
    OR e.type='question.answer' AND e.author IS NOT :actor AND EXISTS (
        SELECT 1 FROM questions q WHERE q.id=CAST(substr(json_extract(e.data,'$.question_id'),3) AS INTEGER)
          AND q.thread_id=e.thread_id AND q.answer_event_id=e.id AND q.asker=:actor)
    OR EXISTS (
        SELECT 1 FROM parent_copies pc
        JOIN agents child ON child.name=pc.for_agent AND child.joined_by=:actor
        JOIN team_members member ON member.channel=th.channel AND member.agent=child.name
        WHERE pc.parent=:actor AND pc.event_id=e.id)
    OR e.type='pickup.nudge' AND EXISTS (
        SELECT 1 FROM agents child JOIN team_members member ON member.channel=th.channel AND member.agent=child.name
        WHERE child.name=json_extract(e.data,'$.target') AND child.joined_by=:actor)
"""


def params(actor=COORDINATOR):
    return {"actor": actor, "channels": '["#ctx-fix"]', "size": 500, "include_answered": 0}


def reference(db, actor=COORDINATOR):
    sql = store_actions._PENDING.replace(store_actions._LEGACY_NOTICES, V10_NOTICES)
    return [r[0] for r in db.execute(sql, params(actor))]


def seed_posts(db, task_id, count):
    if not count:
        return
    last = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
    db.execute("""
        WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<?)
        INSERT INTO events(thread_id,type,author,created_at,state,data)
        SELECT ?, 'post', ?, 100, 'ready', ? FROM n
    """, (count, task_id, BUILDER, json.dumps({"text": "Peer work", "mentions": [REVIEWER]})))
    db.execute("INSERT INTO inbox(agent,event_id) SELECT ?,id FROM events WHERE id>?", (COORDINATOR, last))


def test_directed_cost_is_flat_behind_unread_peer_posts(waits):
    s = waits.store
    task = waits.task()
    s.ack_all(COORDINATOR)
    counts = []
    medians = []
    for old, current in ((0, 0), (0, 10_000), (10_000, 50_000)):
        with s._write():
            seed_posts(s._db, int(task[1:]), current - old)
        q = s.ask(BUILDER, task, "@lead", "Need a decision")
        # SQLite can count prepare-time instructions on the first execution.
        store_actions._actions(s._db, params(), directed=True)
        steps = 0

        def instruction():
            nonlocal steps
            steps += 1
            return 0

        s._db.set_progress_handler(instruction, 1)
        try:
            assert store_actions._actions(s._db, params(), directed=True) == [int(q.id[2:])]
        finally:
            s._db.set_progress_handler(None, 0)
        counts.append(steps)
        samples = []
        for _ in range(9):
            start = perf_counter()
            store_actions._actions(s._db, params(), directed=True)
            samples.append(perf_counter() - start)
        medians.append(median(samples))
        s.answer(COORDINATOR, q.data["question_id"], "Done")
    plan = [r[3] for r in s._db.execute("EXPLAIN QUERY PLAN " + store_actions._DIRECTED_PENDING, params())]
    print("SQLite instructions:", counts, "median milliseconds:", [round(t * 1000, 3) for t in medians])
    assert max(counts) - min(counts) <= 60, counts
    assert max(medians) - min(medians) < 0.010 and max(medians) < 0.050
    assert any("SEARCH i USING INDEX inbox_directed_unacked (agent=?)" in row for row in plan)


def test_random_event_logs_match_v10(waits):
    s = waits.store
    task = waits.task()
    rng = random.Random(21013)  # noqa: S311 - deterministic fixture
    child = s.join("copy-helper", "claude", parent=waits.sessions[COORDINATOR])

    def equivalent():
        for actor in (BUILDER, REVIEWER, COORDINATOR):
            assert store_actions._actions(s._db, params(actor), directed=True) == reference(s._db, actor)

    def round_trip_ack(event):
        s.ack(COORDINATOR, [event.id])
        equivalent()
        with s._write():
            s._db.execute("UPDATE inbox SET acked_at=NULL WHERE agent=? AND event_id=?",
                          (COORDINATOR, int(event.id[2:])))
        equivalent()

    # Shuffle all operations; ensure each operation appears in every run.
    kinds = list(range(7)) * 10
    rng.shuffle(kinds)
    for kind in kinds:
        author, target = rng.sample([BUILDER, REVIEWER, COORDINATOR], 2)
        if kind <= 2:
            s.post(author, task, ["Peer update", "@" + target, "@lead"][kind])
        elif kind == 3:
            ask = s.ask(author, task, target, "Status?")
            if rng.randrange(3):
                s.answer(target, ask.data["question_id"], "Done")
        elif kind == 4:
            s.ack_all(target)
        elif kind == 5:
            ask = s.ask(COORDINATOR, task, REVIEWER, "Awaiting a linked answer")
            equivalent()
            question = ask.data["question_id"]
            with s._write() as now:
                reply = s._write_event(int(task[1:]), "question.answer", REVIEWER, "ready", now,
                                       {"question_id": question, "answer": "Done"}, {COORDINATOR})
                equivalent()
                s._db.execute("UPDATE questions SET answer_event_id=? WHERE id=?",
                              (int(reply.id[2:]), int(question[2:])))
                equivalent()
            round_trip_ack(reply)
        else:
            post = s.post(BUILDER, task, "Ordinary until copied")
            equivalent()
            # A late routing label can arrive while the parent delivery is read.
            s.ack(COORDINATOR, [post.id])
            equivalent()
            with s._write():
                s._db.execute("INSERT INTO parent_copies(parent,event_id,for_agent) VALUES(?,?,?)",
                              (COORDINATOR, int(post.id[2:]), child.name))
                equivalent()
                s._db.execute("UPDATE inbox SET acked_at=NULL WHERE agent=? AND event_id=?",
                              (COORDINATOR, int(post.id[2:])))
            equivalent()
            round_trip_ack(post)
        equivalent()


def test_inbox_insert_cost_is_bounded_per_delivery(waits):
    db = waits.store._db
    task = waits.task()
    recorded = []
    for author, peer in ((BUILDER, REVIEWER), (REVIEWER, BUILDER)):
        post = waits.store.post(author, task, "@lead and @" + peer)
        number = int(post.id[2:])
        with waits.store._write():
            db.execute("DELETE FROM inbox WHERE event_id=?", (number,))
            for recipient in (COORDINATOR, peer):
                traces = []
                db.set_trace_callback(traces.append)
                try:
                    db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (recipient, number))
                finally:
                    db.set_trace_callback(None)
                assert db.execute("SELECT directed_candidate FROM inbox WHERE event_id=? AND agent=?",
                                  (number, recipient)).fetchone()[0] == 1
                recorded.append(len(traces))
    assert max(recorded) <= 5
    print("Traced inbox insert statements per recipient:", recorded)


@pytest.mark.parametrize("mentions", [None, "not an array", {"actor": COORDINATOR}, [None, 42, {}]])
def test_malformed_mentions_cannot_block_post_delivery_or_create_a_false_mention(waits, mentions):
    s = waits.store
    task = waits.task()
    with s._write() as now:
        post = s._write_event(int(task[1:]), "post", BUILDER, "ready", now,
                              {"text": "@lead", "mentions": mentions}, {COORDINATOR})
    assert post in s.inbox(COORDINATOR)
    assert s._db.execute("SELECT directed_candidate FROM inbox WHERE agent=? AND event_id=?",
                         (COORDINATOR, int(post.id[2:]))).fetchone()[0] == 0
    good = s.post(BUILDER, task, "@lead")
    assert int(good.id[2:]) in store_actions._actions(s._db, params(), directed=True)


def test_invalid_legacy_json_does_not_abort_delivery_or_following_post(waits):
    s = waits.store
    task = waits.task()
    with s._write():
        row = s._db.execute("INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,'post','ready',100,'{')",
                            (int(task[1:]),))
        s._db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (COORDINATOR, row.lastrowid))
        assert s._db.execute("SELECT directed_candidate FROM inbox WHERE agent=? AND event_id=?",
                             (COORDINATOR, row.lastrowid)).fetchone()[0] == 0
    good = s.post(BUILDER, task, "@lead")
    assert int(good.id[2:]) in store_actions._actions(s._db, params(), directed=True)


def test_bulk_ack_invokes_no_sqlite_triggers(waits):
    s = waits.store
    task = waits.task()
    for _ in range(64):
        s.post(BUILDER, task, "@lead")
    statements = []
    origins = set()

    def origin(_action, _arg, _second, _database, trigger):
        if trigger:
            origins.add(trigger)
        return sqlite3.SQLITE_OK

    s._db.set_authorizer(origin)
    s._db.set_trace_callback(statements.append)
    try:
        # Positive control proves this connection observes actual trigger origins.
        s.post(BUILDER, task, "@lead once more")
        assert "directed_delivery" in origins
        origins.clear()
        statements.clear()
        assert s.ack_all(COORDINATOR) >= 65
        assert not origins
        assert sum("UPDATE INBOX" in statement.upper() for statement in statements) == 1
    finally:
        s._db.set_trace_callback(None)
        s._db.set_authorizer(None)
