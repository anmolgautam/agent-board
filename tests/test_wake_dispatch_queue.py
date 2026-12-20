"""Exercise durable wake transitions with an isolated board and a fake clock."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import store_migrate, store_wake_dispatch as dispatch
from agent_board.clock import FakeClock


_AGENT = "wake-builder"
_HANDLE = "a" * 12
_BINDING = dispatch.BindingKey(_AGENT, 1)


@pytest.fixture
def queue(tmp_path):
    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        store_migrate.initialize(db, path, 100)
        clock = FakeClock(100)
        with db:
            db.execute("INSERT INTO channels(channel) VALUES ('general')")
            db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
            db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[\"general\"]')", (_AGENT,))
            db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,?)", (_AGENT, _HANDLE, "fixture-hash"))
            db.execute(
                """
                INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,channel,repo_id,expires_at)
                VALUES (?,'codex_queue','13131313-1313-4313-8313-131313131313','verified',?,100,1,'general','repo-fixture',1000000.0)
                """,
                (_AGENT, _HANDLE),
            )
            db.executemany(
                "INSERT INTO events(id,thread_id,type,state,created_at,data) VALUES (?,1,'post','',100,'{}')",
                [(number,) for number in range(1, 9)],
            )
        yield db, clock, path


def _row(db):
    return db.execute("SELECT * FROM wake_dispatch WHERE agent=? AND generation=1", (_AGENT,)).fetchone()


def test_coalesces_new_duties_and_acceptance_waits_for_a_bound_receipt(queue):
    db, clock, _path = queue
    with db:
        assert dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(1)
        assert dispatch.mark(db, _BINDING, 2, clock.now())
        assert not dispatch.mark(db, _BINDING, 1, clock.now())
        assert dispatch.due(db, clock.now()) == []
        clock.advance(1)
        assert dispatch.due(db, clock.now()) == [_BINDING]
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job.event_id == 2
        assert dispatch.finish(db, job, "sent", clock.now())
        row = _row(db)
        assert (row["state"], row["notified_event_id"], row["received_event_id"]) == ("sent", 2, None)

        assert dispatch.mark(db, _BINDING, 3, clock.now())
        clock.advance(61)
        assert dispatch.due(db, clock.now()) == []
        assert not dispatch.receipt(db, _AGENT, "wrong-handle", 2, clock.now())
        assert dispatch.receipt(db, _AGENT, _HANDLE, 2, clock.now())
        row = _row(db)
        assert (row["state"], row["received_event_id"], row["retry_at"]) == ("queued", 2, clock.now() + 2.0)


def test_retry_budget_counts_only_definite_failures_and_honors_deadlines(queue):
    db, clock, _path = queue
    with db:
        assert dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        for retry_delay in (5, 15, 30):
            job = dispatch.begin(db, _BINDING, clock.now())
            assert job is not None
            assert dispatch.finish(db, job, "failed", clock.now())
            assert _row(db)["retry_at"] == clock.now() + retry_delay
            clock.advance(retry_delay - 1)
            assert dispatch.due(db, clock.now()) == []
            clock.advance(1)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "failed", clock.now())
        assert (_row(db)["state"], _row(db)["attempt_count"]) == ("failed", 4)


def test_disconnected_binding_defers_until_the_same_handle_reconnects(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "deferred", clock.now())
        assert (_row(db)["state"], _row(db)["attempt_count"]) == ("deferred", 0)
        clock.advance(61)
        assert dispatch.due(db, clock.now()) == []
        assert not dispatch.reconnect(db, _AGENT, "wrong-handle", clock.now())
        assert dispatch.reconnect(db, _AGENT, _HANDLE, clock.now())
        assert dispatch.due(db, clock.now()) == [_BINDING]


def test_restart_recovers_queued_work_and_never_replays_an_inflight_attempt(queue):
    db, clock, path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
    clock.advance(2)
    with closing(sqlite3.connect(path)) as resumed:
        resumed.row_factory = sqlite3.Row
        assert dispatch.due(resumed, clock.now()) == [_BINDING]
        with resumed:
            job = dispatch.begin(resumed, _BINDING, clock.now())
            assert job is not None
    with closing(sqlite3.connect(path)) as restarted:
        restarted.row_factory = sqlite3.Row
        with restarted:
            dispatch.recover(restarted, clock.now())
            assert _row(restarted)["state"] == "uncertain"
            assert not dispatch.finish(restarted, job, "sent", clock.now())
            clock.advance(120)
            assert dispatch.due(restarted, clock.now()) == []
            assert dispatch.receipt(restarted, _AGENT, _HANDLE, 1, clock.now())
            assert _row(restarted)["state"] == "idle"


def test_receipt_during_send_preserves_newer_work(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        dispatch.mark(db, _BINDING, 2, clock.now())
        assert dispatch.receipt(db, _AGENT, _HANDLE, 1, clock.now())
        assert _row(db)["state"] == "dispatching"
        assert dispatch.finish(db, job, "sent", clock.now())
        row = _row(db)
        assert (row["state"], row["notified_event_id"], row["received_event_id"]) == ("queued", 1, 1)


def test_listener_can_receive_without_a_send_and_revoked_binding_cannot_send(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        assert dispatch.begin(db, _BINDING, clock.now(), listener_live=True) is None
        assert db.execute("SELECT count(*) FROM wake_dispatch_attempts").fetchone()[0] == 0
        assert dispatch.receipt(db, _AGENT, _HANDLE, 1, clock.now())
        assert (_row(db)["state"], _row(db)["notified_event_id"]) == ("idle", None)

        dispatch.mark(db, _BINDING, 2, clock.now())
        clock.advance(2)
        db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (_AGENT,))
        assert dispatch.begin(db, _BINDING, clock.now()) is None
        assert _row(db)["state"] == "revoked"
        assert not dispatch.receipt(db, _AGENT, _HANDLE, 2, clock.now())


def test_binding_rate_limit_reopens_at_the_minute_boundary(queue):
    db, clock, _path = queue
    with db:
        for event_id in (1, 2):
            dispatch.mark(db, _BINDING, event_id, clock.now())
            clock.advance(2)
            job = dispatch.begin(db, _BINDING, clock.now())
            assert job is not None
            dispatch.finish(db, job, "sent", clock.now())
            dispatch.receipt(db, _AGENT, _HANDLE, event_id, clock.now())
        dispatch.mark(db, _BINDING, 3, clock.now())
        clock.advance(2)
        assert dispatch.begin(db, _BINDING, clock.now()) is None
        assert _row(db)["retry_at"] == 162.0
        clock.advance(56)
        assert dispatch.begin(db, _BINDING, clock.now()) is not None


def test_retention_drops_at_most_500_old_diagnostics_and_keeps_active_attempts(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        db.executemany(
            "INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state) VALUES (?,1,1,100,'failed')",
            [(_AGENT,)] * 502,
        )
        clock.advance(2)
        assert dispatch.begin(db, _BINDING, clock.now()) is not None
        clock.advance(7 * 86400 + 1)
        assert dispatch.prune(db, clock.now()) == 500
        assert dispatch.prune(db, clock.now()) == 2
        remaining = db.execute("SELECT state FROM wake_dispatch_attempts").fetchall()
        assert [row["state"] for row in remaining] == ["dispatching"]
        assert _row(db)["newest_event_id"] == 1
