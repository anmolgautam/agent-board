"""Exercise durable wake transitions with an isolated board and a fake clock."""

from contextlib import closing
import sqlite3
from threading import Event, Lock

import pytest

from _wake_recovery import begin_emitting
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import http_board

from agent_board import store_migrate, store_wake_dispatch as dispatch
from agent_board.clock import FakeClock
from agent_board.pickup_worker import PickupWorker
from waits import MUST_HAPPEN

_AGENT = "wake-builder"
_HANDLE = "a" * 12
_BINDING = dispatch.BindingKey(_AGENT, 1)


@pytest.fixture
def queue(tmp_path, request):
    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        store_migrate.initialize(db, path, 100)
        clock = FakeClock(100)
        with db:
            db.execute("INSERT INTO channels(channel,git_dir,repo_id) VALUES ('general','fixture.git',?)", ("b" * 32,))
            db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
            db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[\"general\"]')", (_AGENT,))
            db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,?)", (_AGENT, _HANDLE, "fixture-hash"))
            db.execute(
                """
                INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor,channel,repo_id,expires_at)
                VALUES (?,?,'13131313-1313-4313-8313-131313131313','verified',?,100,1,1,'general',?,1000000.0)
                """,
                (_AGENT, getattr(request, "param", "codex_queue"), _HANDLE, "b" * 32),
            )
            db.executemany(
                "INSERT INTO events(id,thread_id,type,state,created_at,data) VALUES (?,1,'post','',100,'{}')",
                [(number,) for number in range(1, 9)],
            )
        yield db, clock, path


def _row(db):
    return db.execute("SELECT * FROM wake_dispatch WHERE agent=? AND generation=1", (_AGENT,)).fetchone()


@pytest.mark.parametrize("queue", ["claude_channel"], indirect=True)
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
        for retry_delay in (5, 15):  # N8 permits two retries after the initial definite failure.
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
        assert (_row(db)["state"], _row(db)["attempt_count"]) == ("failed", 3)  # Initial failure plus both retries.


def test_disconnected_binding_defers_until_the_same_handle_reconnects(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "deferred", clock.now())
        assert (_row(db)["state"], _row(db)["attempt_count"]) == ("deferred", 0)
        assert _row(db)["retry_at"] == 1000000.0
        clock.advance(61)
        assert dispatch.due(db, clock.now()) == []
        assert not dispatch.reconnect(db, _AGENT, "wrong-handle", clock.now())
        assert dispatch.reconnect(db, _AGENT, _HANDLE, clock.now())
        assert dispatch.due(db, clock.now()) == [_BINDING]


def test_restart_recovers_queued_work_and_never_replays_an_already_emitting_attempt(queue):
    db, clock, path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
    clock.advance(2)
    with closing(sqlite3.connect(path)) as resumed:
        resumed.row_factory = sqlite3.Row
        assert dispatch.due(resumed, clock.now()) == [_BINDING]
        with resumed:
            job = begin_emitting(resumed, _BINDING, clock.now())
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
            job = begin_emitting(db, _BINDING, clock.now())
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


def test_fresh_work_can_ring_after_uncertain_or_deferred_transport(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, 100)
        for previous, next_event, outcome in ((1, 2, "uncertain"), (2, 3, "deferred")):
            clock.advance(2)
            job = dispatch.begin(db, _BINDING, clock.now())
            assert job is not None and job.event_id == previous
            assert dispatch.finish(db, job, outcome, clock.now())
            assert not dispatch.mark(db, _BINDING, previous, clock.now())
            assert dispatch.due(db, clock.now()) == []
            assert dispatch.mark(db, _BINDING, next_event, clock.now())
            assert _row(db)["state"] == "queued"


def test_deferred_work_stays_deferred_across_restart_and_expires_with_binding(queue):
    db, clock, path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        dispatch.finish(db, job, "deferred", clock.now())
    clock.advance(30)
    with closing(sqlite3.connect(path)) as reopened:
        reopened.row_factory = sqlite3.Row
        with reopened:
            dispatch.recover(reopened, clock.now())
            assert dispatch.due(reopened, clock.now()) == []
            assert dispatch.reconnect(reopened, _AGENT, _HANDLE, clock.now())
            assert dispatch.due(reopened, clock.now()) == [_BINDING]
            job = dispatch.begin(reopened, _BINDING, clock.now())
            assert job is not None
            dispatch.finish(reopened, job, "deferred", clock.now())
            reopened.execute("UPDATE wake_targets SET expires_at=? WHERE agent=?", (clock.now(), _AGENT))
            assert dispatch.expire_bindings(reopened, clock.now()) == 1
            assert dispatch.due(reopened, clock.now()) == []
            assert _row(reopened)["state"] == "expired"
            assert not dispatch.reconnect(reopened, _AGENT, _HANDLE, clock.now())


def test_pair_guard_pauses_only_the_reciprocal_pair_and_thread_until_resume(queue):
    db, clock, _path = queue
    with db:
        db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (2,'general','room','other')")
        db.executemany("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[\"general\"]')", [("other",), ("third",)])
        for number in range(10):
            sender, recipient = (_AGENT, "other") if number % 2 == 0 else ("other", _AGENT)
            assert dispatch.record_send(db, 1, sender, recipient, 1, clock.now())
            clock.advance(1)
        assert not dispatch.record_send(db, 1, _AGENT, "other", 1, clock.now())
        assert dispatch.record_send(db, 2, _AGENT, "other", 1, clock.now())
        assert dispatch.record_send(db, 1, _AGENT, "third", 1, clock.now())
        assert dispatch.clear_pause(db, 1, "other", _AGENT)
        assert dispatch.record_send(db, 1, _AGENT, "other", 1, clock.now())


def test_pair_guard_resets_count_after_progress_or_ten_minute_rollover(queue):
    db, clock, _path = queue
    with db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('other','codex','[\"general\"]')")
        for number in range(9):
            sender, recipient = (_AGENT, "other") if number % 2 == 0 else ("other", _AGENT)
            assert dispatch.record_send(db, 1, sender, recipient, 1, clock.now())
            clock.advance(1)
        assert dispatch.record_send(db, 1, "other", _AGENT, 2, clock.now())
        assert db.execute("SELECT send_count FROM wake_dispatch_pauses").fetchone()[0] == 1
        clock.advance(600)
        assert dispatch.record_send(db, 1, _AGENT, "other", 2, clock.now())
        assert db.execute("SELECT send_count FROM wake_dispatch_pauses").fetchone()[0] == 1



def test_dispatch_pool_starts_four_workers_and_caps_waiting_jobs_at_64():
    active, release, lock = Event(), Event(), Lock()
    started, cancelled, overflowed = [], [], []

    def process(number):
        with lock:
            started.append(number)
            if len(started) == 4:
                active.set()
        assert release.wait(MUST_HAPPEN)

    pool = PickupWorker(process, cancelled.append, overflowed.append, workers=4, capacity=64)
    assert pool.start()
    try:
        assert all(pool.submit(number) for number in range(4))
        assert active.wait(MUST_HAPPEN)
        assert all(pool.submit(number) for number in range(4, 68))
        assert not pool.submit(68)
        assert overflowed == [68]
        assert sorted(started) == list(range(4))
    finally:
        release.set()
        assert pool.stop()



def test_repeated_commit_signals_do_not_duplicate_inflight_work_or_block_other_keys():
    from agent_board import pickup_scheduler

    hung, healthy = dispatch.BindingKey("hung", 1), dispatch.BindingKey("healthy", 1)
    started, release, delivered = Event(), Event(), Event()
    calls = []
    ready = [hung, healthy]

    def send(key):
        calls.append(key)
        ready.remove(key)
        if key == hung:
            started.set()
            assert release.wait(MUST_HAPPEN)
        else:
            delivered.set()

    scheduler = pickup_scheduler.WakeScheduler(lambda: [hung, *ready], send)
    assert scheduler.start()
    try:
        assert started.wait(MUST_HAPPEN)
        assert delivered.wait(MUST_HAPPEN)
        for _ in range(4):
            scheduler.tick()
        assert calls.count(hung) == calls.count(healthy) == 1
    finally:
        release.set()
        assert scheduler.stop()


def test_store_marks_actionable_work_in_the_event_transaction_and_signals_after_commit(queue):
    from agent_board.store import Store

    db, clock, path = queue
    observed = []

    def duties(connection, _agent, _channel, *, after, limit):
        return [row[0] for row in connection.execute(
            "SELECT id FROM events WHERE type='post' AND json_extract(data,'$.wake') AND id>? ORDER BY id LIMIT ?", (after, limit),
        )]

    def signalled():
        observed.append(_row(db)["newest_event_id"])

    store = Store(path, clock=clock)
    try:
        store.configure_wake_dispatch(duties, signalled)
        with store._write() as now:
            store._write_event(1, "post", None, "", now, {}, {_AGENT})
        assert observed == []
        with pytest.raises(RuntimeError, match="roll back"):
            with store._write() as now:
                store._write_event(1, "post", None, "", now, {"wake": True}, {_AGENT})
                raise RuntimeError("roll back")
        assert _row(db) is None
        assert observed == []
        with store._write() as now:
            event = store._write_event(1, "post", None, "", now, {"wake": True}, {_AGENT})
            assert observed == []
        assert observed == [int(event.id[2:])]
    finally:
        store.close()


def test_runtime_sends_only_current_duties_and_keeps_transport_separate_from_receipt(queue):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store import Store

    db, clock, path = queue
    store = Store(path, clock=clock)
    calls = []

    def duties(_db, _agent, _channel, *, after, limit):
        return [number for number in [1, 2] if number > after][:limit]

    def count(_db, agent, channel, *, after, through):
        assert (agent, channel) == (_AGENT, "general")
        return sum(after < number <= through for number in [1, 2])

    def deliver(job, item_count, timeout):
        calls.append((job.event_id, item_count, timeout))
        return "sent"

    runtime = PickupRuntime(store, Paths(), lambda: None, version_probe=lambda *_: "unavailable")
    try:
        runtime.configure_wake(duties, count, lambda *_: False, deliver)
        with store._write() as now:
            dispatch.mark(store._db, _BINDING, 2, now)
        clock.advance(2)
        runtime._doorbells.deliver(_BINDING)
        assert calls == [(2, 2, 15.0)]
        assert (_row(db)["notified_event_id"], _row(db)["received_event_id"]) == (2, None)
        with store._write() as now:
            dispatch.receipt(store._db, _AGENT, _HANDLE, 2, now)
            dispatch.mark(store._db, _BINDING, 3, now)
        clock.advance(2)
        runtime._doorbells.deliver(_BINDING)
        assert calls == [(2, 2, 15.0)]
        assert (_row(db)["state"], _row(db)["received_event_id"]) == ("idle", 2)
    finally:
        runtime.stop()
        store.close()


def test_channel_doorbell_payload_hides_attempt_and_generation():
    from agent_board.errors import InvalidInput
    from agent_board.wake_channel_registry import ChannelNotice

    notice = ChannelNotice(42, count=3, generation=4)
    assert notice.payload() == {"count": 3}
    for values in ({"count": 3}, {"count": True, "generation": 4}, {"count": 3, "generation": 4, "event_number": 1}):
        with pytest.raises(InvalidInput):
            ChannelNotice(42, **values)


@pytest.mark.parametrize("queue", ["claude_channel"], indirect=True)
def test_channel_rechecks_live_attempt_and_exact_generation_before_delivery(queue):
    db, clock, _path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = begin_emitting(db, _BINDING, clock.now())
        assert job is not None
        accepts = dispatch.channel_notice_current
        args = (db, job.attempt_id, _BINDING, _HANDLE, job.binding.thread, clock.now())
        assert accepts(*args)
        assert not accepts(db, job.attempt_id, dispatch.BindingKey(_AGENT, 2), _HANDLE, job.binding.thread, clock.now())
        assert not accepts(db, job.attempt_id, _BINDING, "wrong-handle", job.binding.thread, clock.now())
        db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (_AGENT,))
        assert not accepts(*args)


def test_approved_binding_can_offer_existing_duties_and_resume_a_paused_pair(queue):
    db, clock, _ = queue

    calls = []

    def latest(_db, agent, channel, *, after):
        calls.append((agent, channel, after))
        return 4 if after < 4 else None

    with db:
        assert dispatch.offer_pending(db, _BINDING, clock.now(), latest)
        assert calls == [(_AGENT, "general", 0)]
        assert _row(db)["newest_event_id"] == 4
        assert not dispatch.offer_pending(db, _BINDING, clock.now(), latest)
        assert calls == [(_AGENT, "general", 0), (_AGENT, "general", 4)]
        assert dispatch.receipt(db, _AGENT, _HANDLE, 4, clock.now())
        db.executemany("INSERT INTO agents(name,kind,channels) VALUES (?,'codex','[\"general\"]')", [("other",), ("third",)])
        db.execute("UPDATE events SET author='other' WHERE id=5")
        db.execute("UPDATE events SET author='third' WHERE id=6")
        for index in range(10):
            sender, recipient = ("other", _AGENT) if index % 2 == 0 else (_AGENT, "other")
            dispatch.record_send(db, 1, sender, recipient, 1, clock.now())

        def held(_db, _agent, _channel, *, after, limit):
            return [number for number in (5, 6) if number > after][:limit]

        assert not dispatch.resume_pair(db, 1, _AGENT, "third", clock.now(), held)
        assert dispatch.resume_pair(db, 1, "other", _AGENT, clock.now(), held)
        assert (_row(db)["state"], _row(db)["newest_event_id"]) == ("queued", 5)


@pytest.mark.parametrize(("report", "exit_class", "expected"), [
    ("sent", "zero", "uncertain"),
    ("failed", "nonzero", "uncertain"),
    pytest.param("failed", None, "uncertain", id="unknown-post-launch-error"),
    ("timeout", None, "uncertain"),
    ("unavailable", None, "failed"),
])
def test_codex_transport_classification_preserves_uncertainty(queue, report, exit_class, expected):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store import Store
    from agent_board.wake_codex import WakeResult

    db, clock, path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
    store = Store(path, clock=clock)
    runtime = PickupRuntime(store, Paths(), lambda: None, version_probe=lambda *_: "supported")
    try:
        runtime._wake_available = True

        def codex(target, count, timeout):
            assert (target, count, timeout) == (job.binding, 3, 15.0)
            return WakeResult(report, exit_class, 1.0)

        outcome = runtime.send_doorbell(job, 3, 15.0, codex=codex)
        assert outcome == expected
        with db:
            assert dispatch.finish(db, job, outcome, clock.now())
        assert _row(db)["received_event_id"] is None
        if expected == "uncertain":
            clock.advance(31)
            assert _row(db)["state"] == "uncertain"
            assert dispatch.due(db, clock.now()) == []
    finally:
        store.close()


@pytest.mark.parametrize("queue", ["claude_channel"], indirect=True)
def test_channel_defers_absent_connector_and_retries_only_an_untaken_offer(queue, monkeypatch):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store import Store

    db, clock, path = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
    store = Store(path, clock=clock)
    runtime = PickupRuntime(store, Paths(), lambda: None)

    def never_codex(*_):
        pytest.fail("Claude channel should not call the Codex adapter")

    try:
        assert runtime.send_doorbell(job, 3, 15.0, codex=never_codex) == "deferred"
        for outcome, expected in (("timeout", "failed"), ("ambiguous", "uncertain"), ("sent", "sent")):
            def offer(actor, handle, thread, notice, *, timeout, result=outcome):
                assert (actor, handle, thread, timeout) == (_AGENT, _HANDLE, job.binding.thread, 15.0)
                assert notice.generation == _BINDING.generation
                assert notice.payload() == {"count": 3}
                return result

            monkeypatch.setattr(runtime.channels, "send", offer)
            assert runtime.send_doorbell(job, 3, 15.0, codex=never_codex) == expected
    finally:
        store.close()


def test_nonpolling_channel_defers_doorbells_without_a_transport_failure():
    from agent_board.wake_channel_registry import ChannelNotice, ChannelRegistry

    registry = ChannelRegistry()
    binding, instance = "13131313-1313-4313-8313-131313131313", "24242424-2424-4242-8242-242424242424"
    lease = registry.register(_AGENT, _HANDLE, binding, instance, capacity=3)
    assert registry.receive(lease, timeout=0) is None
    notice = ChannelNotice(1, count=1, generation=1)
    assert registry.send(_AGENT, _HANDLE, binding, notice, timeout=0) == "unavailable"


def test_binding_with_a_different_project_id_cannot_claim_committed_work(queue):
    db, clock, _path = queue
    with db:
        assert dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        db.execute("UPDATE wake_targets SET repo_id=? WHERE agent=?", ("c" * 32, _AGENT))
        assert dispatch.begin(db, _BINDING, clock.now()) is None
        assert _row(db)["state"] == "expired"



def test_unix_wake_routes_distinguish_pending_receipts_and_authorize_only_owner_resume(http_board):
    task = http_board.create()["task_id"]
    plain = http_board.ok("GET", "/pending", as_agent=BUILDER)
    assert "receipt_status" not in plain
    wake = http_board.ok("GET", "/pending?mode=wake", as_agent=BUILDER)
    assert wake["receipt_status"] == "unbound"

    low, high = sorted((BUILDER, COORDINATOR))
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute(
            """INSERT INTO wake_dispatch_pauses
               (thread_id,agent_low,agent_high,window_started_at,send_count,last_sender,paused_at)
               VALUES (?,?,?,100,10,?,100)""",
            (int(task[1:]), low, high, low),
        )
    values = {"task": task, "first": high, "second": low}
    agent_refusal = http_board.call("POST", "/owner/wake/resume", as_agent=BUILDER, body=values)
    assert agent_refusal.status in {401, 403}
    owner = {"Authorization": f"Owner {http_board.tokens[OWNER]}"}
    web_refusal = http_board.call("POST", "/owner/wake/resume", headers=owner, body=values)
    assert web_refusal.status in {401, 403, 404, 405}
    resumed = http_board.ok("POST", "/owner/wake/resume", headers=owner, unix=True, body=values)
    assert (resumed["first"], resumed["second"], resumed["resumed"]) == (low, high, True)
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT count(*) FROM wake_dispatch_pauses").fetchone()[0] == 0


def _batched_runtime(queue):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store import Store

    db, clock, path = queue
    with db:
        db.executemany(
            "INSERT INTO events(id,thread_id,type,state,created_at,data) VALUES (?,1,'post','',100,'{}')",
            [(number,) for number in range(9, 232)],
        )
    store = Store(path, clock=clock)
    calls = []

    def duties(connection, _agent, _channel, *, after, limit):
        return [row[0] for row in connection.execute("SELECT id FROM events WHERE id>? ORDER BY id LIMIT ?", (after, limit))]

    def count(connection, _agent, _channel, *, after, through):
        return connection.execute("SELECT count(*) FROM events WHERE id>? AND id<=?", (after, through)).fetchone()[0]

    def deliver(job, count, _timeout):
        calls.append((job.event_id, count))
        return "sent"

    runtime = PickupRuntime(store, Paths(), lambda: None)
    runtime.configure_wake(duties, count, lambda *_: False, deliver)
    return runtime, store, calls


def test_burst_rings_for_200_and_then_30_without_bypassing_the_binding_rate_limit(queue):
    db, clock, _ = queue
    runtime, store, calls = _batched_runtime(queue)
    doorbells = runtime._doorbells
    assert doorbells is not None
    try:
        with store._write() as now:
            dispatch.mark(store._db, _BINDING, 230, now)
        clock.advance(2)
        doorbells.deliver(_BINDING)
        assert calls == [(200, 200)]
        assert (_row(db)["newest_event_id"], _row(db)["notified_event_id"]) == (230, 200)

        with store._write() as now:
            assert dispatch.receipt(store._db, _AGENT, _HANDLE, 200, now)
        clock.advance(2)
        doorbells.deliver(_BINDING)
        assert calls == [(200, 200), (230, 30)]
        with store._write() as now:
            assert dispatch.receipt(store._db, _AGENT, _HANDLE, 230, now)
            assert _row(store._db)["state"] == "idle"
            dispatch.mark(store._db, _BINDING, 231, now)
        clock.advance(2)
        doorbells.deliver(_BINDING)
        assert calls == [(200, 200), (230, 30)]
        assert _row(db)["retry_at"] == 162.0
        clock.advance(56)
        doorbells.deliver(_BINDING)
        assert calls[-1] == (231, 1)
    finally:
        store.close()


@pytest.mark.parametrize("queue", ["claude_channel"], indirect=True)
def test_partial_receipt_stall_rings_once_after_30_seconds_of_no_progress(queue):
    db, clock, _ = queue
    runtime, store, calls = _batched_runtime(queue)
    doorbells = runtime._doorbells
    assert doorbells is not None
    try:
        with store._write() as now:
            dispatch.mark(store._db, _BINDING, 200, now)
        clock.advance(2)
        doorbells.deliver(_BINDING)
        with store._write() as now:
            assert dispatch.receipt(store._db, _AGENT, _HANDLE, 50, now)
        clock.advance(20)
        with store._write() as now:
            assert dispatch.receipt(store._db, _AGENT, _HANDLE, 120, now)
        clock.advance(29)
        assert doorbells._scan() == []
        clock.advance(1)
        assert doorbells._scan() == [_BINDING]
        doorbells.deliver(_BINDING)
        assert calls == [(200, 200), (200, 80)]
        clock.advance(30)
        assert doorbells._scan() == []
        assert (_row(db)["state"], _row(db)["received_event_id"]) == ("sent", 120)
        with store._write() as now:
            assert dispatch.receipt(store._db, _AGENT, _HANDLE, 200, now)
        assert _row(db)["state"] == "idle"
    finally:
        store.close()


def test_discovery_validates_mcp_proof_without_expiring_unrelated_wake_rows(queue):
    from email.message import Message

    from agent_board import server_connection
    from agent_board.errors import InvalidInput
    from agent_board.store import Store
    from agent_board.store_records import current_provenance

    db, clock, path = queue
    store = Store(path, clock=clock)
    try:
        issued = server_connection.open_connection(store)
        header = Message()
        header[server_connection.CONNECTION_HEADER] = issued["id"] + "." + issued["secret"]
        with store._write() as now:
            store._db.execute("UPDATE wake_targets SET expires_at=? WHERE agent=?", (now + 2, _AGENT))
            assert dispatch.mark(store._db, _BINDING, 1, now)
        clock.advance(61)
        with server_connection.request_scope(store, header, "/pending", refresh=False):
            assert current_provenance("actor").connection == issued["id"]
        assert _row(db)["state"] == "queued"
        assert db.execute("SELECT last_used FROM connections WHERE id=?", (issued["id"],)).fetchone()[0] == 100

        wrong = Message()
        wrong[server_connection.CONNECTION_HEADER] = issued["id"] + "." + "0" * 64
        with pytest.raises(InvalidInput) as refused, server_connection.request_scope(store, wrong, "/pending", refresh=False):
            pytest.fail("invalid proof reached discovery")
        assert refused.value.details["reason"] == "connection_unknown"

        with server_connection.request_scope(store, header, "/whoami"):
            assert current_provenance("actor").connection == issued["id"]
        assert _row(db)["state"] == "expired"
    finally:
        store.close()


def test_receipt_fences_the_exact_returned_page_even_without_an_existing_dispatch(queue):
    db, clock, _path = queue
    with db:
        assert _row(db) is None
        assert dispatch.receipt(db, _AGENT, _HANDLE, 2, clock.now())
        row = _row(db)
        assert (row["newest_event_id"], row["received_event_id"], row["state"]) == (2, 2, "idle")

        dispatch.mark(db, _BINDING, 3, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "sent", clock.now())
        assert dispatch.receipt(db, _AGENT, _HANDLE, 4, clock.now())
        row = _row(db)
        assert (row["newest_event_id"], row["received_event_id"], row["notified_event_id"], row["state"]) == (4, 4, 3, "idle")
        assert not dispatch.receipt(db, _AGENT, _HANDLE, 3, clock.now())


def test_authenticated_mcp_activity_renews_only_the_current_bound_session(http_board):
    from agent_board.server_connection import CONNECTION_HEADER
    from agent_board.store_wake import BINDING_LEASE_SECONDS, BINDING_RENEW_INTERVAL_SECONDS

    with closing(sqlite3.connect(http_board.database)) as db, db:
        channel, repo = db.execute("SELECT channel,repo_id FROM channels WHERE git_dir IS NOT NULL LIMIT 1").fetchone()
        handle = db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (BUILDER,)).fetchone()[0]
        expires = http_board.clock.now() + 60
        db.execute(
            """
            INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor,channel,repo_id,expires_at)
            VALUES (?,'codex_queue','13131313-1313-4313-8313-131313131313','verified',?,?,1,1,?,?,?)
            """,
            (BUILDER, handle, http_board.clock.now(), channel, repo, expires),
        )

    def expiry():
        with closing(sqlite3.connect(http_board.database)) as db:
            return db.execute("SELECT expires_at FROM wake_targets WHERE agent=?", (BUILDER,)).fetchone()[0]

    connection = http_board.ok("POST", "/connections", unix=True)
    headers = {CONNECTION_HEADER: connection["id"] + "." + connection["secret"]}
    http_board.ok("GET", "/pending", as_agent=BUILDER, headers=headers)
    http_board.ok("GET", "/whoami", as_agent=COORDINATOR, headers=headers)
    assert expiry() == expires
    http_board.ok("GET", "/whoami", as_agent=BUILDER, headers=headers)
    renewed = http_board.clock.now() + BINDING_LEASE_SECONDS
    assert expiry() == renewed
    http_board.clock.advance(BINDING_RENEW_INTERVAL_SECONDS - 1)
    http_board.ok("GET", "/whoami", as_agent=BUILDER, headers=headers)
    assert expiry() == renewed
    http_board.clock.advance(1)
    http_board.ok("GET", "/whoami", as_agent=BUILDER, headers=headers)
    assert expiry() == http_board.clock.now() + BINDING_LEASE_SECONDS


def test_foreground_listener_that_arrives_during_reservation_still_wins(queue):
    from agent_board.paths import Paths
    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store import Store

    db, clock, path = queue
    store = Store(path, clock=clock)
    runtime = PickupRuntime(store, Paths(), lambda: None)
    waiting = False
    launches = []

    def count(_db, _agent, _channel, *, after, through):
        nonlocal waiting
        waiting = True
        return through - after

    def send(*job):
        launches.append(job)
        return "sent"

    try:
        runtime.configure_wake(lambda *_args, **_page: [], count, lambda *_: waiting, send)
        with store._write() as now:
            dispatch.mark(store._db, _BINDING, 1, now)
        clock.advance(2)
        assert runtime._doorbells is not None
        runtime._doorbells.deliver(_BINDING)
        assert launches == []
        assert (_row(db)["state"], _row(db)["attempt_count"], _row(db)["notified_event_id"]) == ("queued", 0, None)
    finally:
        store.close()



def test_migrated_claude_binding_gets_a_count_over_the_unix_socket(http_board):
    from concurrent.futures import ThreadPoolExecutor

    binding = "13131313-1313-4313-8313-131313131313"
    instance = "24242424-2424-4242-8242-242424242424"
    work = http_board.create()["task_id"]
    now = http_board.clock.now()
    with closing(sqlite3.connect(http_board.database)) as db, db:
        channel, repo = db.execute("SELECT channel,repo_id FROM channels WHERE git_dir IS NOT NULL LIMIT 1").fetchone()
        handle = db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (REVIEWER,)).fetchone()[0]
        db.execute(
            """
            INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor,channel,repo_id,expires_at)
            VALUES (?,'claude_channel',?,'verified',?,?,1,1,?,?,?)
            """,
            (REVIEWER, binding, handle, now, channel, repo, now + 600),
        )
    with ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(http_board.ok, "POST", "/wake/channel/next", as_agent=REVIEWER,
                                   body={"binding": binding, "instance": instance})
        for _ in range(50):
            if http_board.ok("GET", "/wake", as_agent=REVIEWER)["wake"] == "verified":
                break
        else:
            pytest.fail("fixture connector never registered")
        http_board.ok("POST", f"/tasks/{work}/ask", as_agent=BUILDER, body={
            "target": REVIEWER, "text": "Can you inspect the isolated fixture?",
        })
        http_board.clock.advance(2)
        assert response.result(timeout=5) == {"notification": {"count": 1}}
    with closing(sqlite3.connect(http_board.database)) as db:
        row = db.execute("SELECT state,received_event_id FROM wake_dispatch WHERE agent=?", (REVIEWER,)).fetchone()
        assert row[0] in {"dispatching", "sent"} and row[1] is None


@pytest.mark.parametrize("queue", ["codex_queue", "claude_channel"], indirect=True)
@pytest.mark.parametrize("outcome", ["uncertain", "deferred"])
def test_new_work_queued_during_transport_skips_only_the_covered_slice(queue, outcome):
    db, clock, _ = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        first = dispatch.begin(db, _BINDING, clock.now())
        assert first is not None
        assert dispatch.mark(db, _BINDING, 2, clock.now())
        assert dispatch.finish(db, first, outcome, clock.now())
        assert _row(db)["state"] == "queued"
        assert dispatch.due(db, clock.now()) == []
        clock.advance(2)
        start = 0 if first.binding.method == "codex_queue" and outcome == "deferred" else 1
        assert dispatch.due_marks(db, _BINDING, clock.now()) == (start, 2)
        if start:
            assert dispatch.begin(db, _BINDING, clock.now(), through=1) is None
        second = dispatch.begin(db, _BINDING, clock.now(), through=2)
        assert second is not None and second.event_id == 2


@pytest.mark.parametrize("outcome", ["sent", "uncertain"])
def test_reconnect_cannot_retry_an_accepted_or_uncertain_attempt(queue, outcome):
    db, clock, _ = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, outcome, clock.now())
        assert not dispatch.reconnect(db, _AGENT, _HANDLE, clock.now())
        assert _row(db)["state"] == outcome


@pytest.mark.parametrize("terminal", ["expired", "revoked"])
def test_mark_keeps_terminal_dispatch_rows_terminal(queue, terminal):
    db, clock, _ = queue
    with db:
        assert dispatch.mark(db, _BINDING, 1, clock.now())
        db.execute("UPDATE wake_dispatch SET state=?,retry_at=NULL", (terminal,))
        assert not dispatch.mark(db, _BINDING, 2, clock.now())
        assert (_row(db)["state"], _row(db)["newest_event_id"]) == (terminal, 1)


def test_begin_rejects_received_ranges_and_sent_rows_even_with_a_due_timer(queue):
    db, clock, _ = queue
    with db:
        assert dispatch.receipt(db, _AGENT, _HANDLE, 1, clock.now())
        dispatch.mark(db, _BINDING, 2, clock.now())
        clock.advance(2)
        assert dispatch.begin(db, _BINDING, clock.now(), through=1) is None
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "sent", clock.now())
        db.execute("UPDATE wake_dispatch SET retry_at=?", (clock.now(),))
        assert dispatch.begin(db, _BINDING, clock.now()) is None
        assert db.execute("SELECT count(*) FROM wake_dispatch_attempts").fetchone()[0] == 1


def test_uncertain_attempts_count_toward_the_binding_cap(queue):
    db, clock, _ = queue
    with db:
        for event_id in (1, 2):
            dispatch.mark(db, _BINDING, event_id, clock.now())
            clock.advance(2)
            job = begin_emitting(db, _BINDING, clock.now())
            assert job is not None
            dispatch.finish(db, job, "uncertain", clock.now())
        dispatch.mark(db, _BINDING, 3, clock.now())
        clock.advance(2)
        assert dispatch.begin(db, _BINDING, clock.now()) is None
        assert _row(db)["retry_at"] == 162.0


def test_expiry_cost_does_not_scan_50000_terminal_dispatches(queue, record_property):
    from time import perf_counter

    db, clock, _ = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        db.executemany(
            """INSERT INTO wake_dispatch(agent,generation,newest_event_id,state) VALUES (?, ?, 1, 'expired')""",
            ((_AGENT, generation) for generation in range(2, 50002)),
        )
        operations = []

        def track():
            operations.append(1)
            return 0

        db.set_progress_handler(track, 100)
        started = perf_counter()
        try:
            for _ in range(20):
                assert dispatch.expire_bindings(db, clock.now()) == 0
        finally:
            db.set_progress_handler(None, 0)
        record_property("expiry_50k_seconds", perf_counter() - started)
        record_property("expiry_50k_vm_steps_upper_bound", (len(operations) + 1) * 100)
        assert len(operations) < 50
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + dispatch._EXPIRING_BINDINGS, (clock.now(), dispatch.READY_CAPACITY))]
        assert any("SEARCH d USING INDEX wake_dispatch_active_binding" in step for step in plan)
        assert not any("SCAN d" in step for step in plan)


def test_terminal_dispatch_retention_shares_the_batch_cap_and_preserves_current_generation(queue):
    db, clock, _ = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        db.execute("UPDATE wake_dispatch SET state='failed',retry_at=NULL WHERE generation=1")
        db.executemany(
            """INSERT INTO wake_dispatch(agent,generation,newest_event_id,state) VALUES (?, ?, 1, 'expired')""",
            ((_AGENT, generation) for generation in range(2, 507)),
        )
        db.execute(
            "INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state) VALUES (?,2,1,100,'failed')",
            (_AGENT,),
        )
        clock.advance(7 * 86400 + 1)
        db.execute(
            """INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,received_at) VALUES (?,507,1,'expired',?)""",
            (_AGENT, clock.now()),
        )
        assert dispatch.prune(db, clock.now()) == 500
        assert dispatch.prune(db, clock.now()) == 6
        assert [row[0] for row in db.execute("SELECT generation FROM wake_dispatch ORDER BY generation")] == [1, 507]


@pytest.mark.parametrize("queue", ["claude_channel"], indirect=True)
def test_successful_notice_can_be_received_after_its_diagnostics_are_pruned(queue):
    db, clock, _ = queue
    with db:
        dispatch.mark(db, _BINDING, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _BINDING, clock.now())
        assert job is not None
        assert dispatch.finish(db, job, "sent", clock.now())
        dispatch.mark(db, _BINDING, 2, clock.now())
        clock.advance(7 * 86400 + 1)
        assert dispatch.prune(db, clock.now()) == 1
        assert dispatch.receipt(db, _AGENT, _HANDLE, 1, clock.now())
        assert (_row(db)["state"], _row(db)["retry_at"]) == ("queued", clock.now() + 2)


def test_reassigned_review_queues_the_move_once_for_the_new_binding(board):
    from agent_board import store_actions
    from helpers_server import CHANNEL

    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, "c" * 40)
    replacement = store.join("new-reviewer", "claude", channels=[CHANNEL], team="claude")
    ask = store.ask(BUILDER, task, replacement.name, "Earlier question?")
    answered = store.answer(replacement.name, ask.data["question_id"], "Already handled.")
    previous = int(answered.id[2:])
    bindings = ((REVIEWER, "13131313-1313-4313-8313-131313131313"),
                (replacement.name, "24242424-2424-4242-8242-242424242424"))
    with store._write() as now:
        db = store._db
        db.execute("UPDATE channels SET git_dir=? WHERE channel=?", (str(board.worktree / ".git"), CHANNEL))
        for reviewer, thread in bindings:
            handle = db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (reviewer,)).fetchone()[0]
            db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
                                             generation_floor,channel,repo_id,expires_at)
                   SELECT ?, 'claude_channel', ?, 'verified', ?, ?, 1, 1, channel, repo_id, ?
                   FROM channels WHERE channel=?""",
                (reviewer, thread, handle, now, now + 600, CHANNEL),
            )
            assert dispatch.receipt(db, reviewer, handle, previous, now)

    signals = []
    store.configure_wake_dispatch(store_actions.wake_duty_ids, lambda: signals.append(True))
    moved = store.task_assign(COORDINATOR, task, reviewer=replacement.name, cause=request.id)
    moved_id = int(moved.id[2:])
    assert moved_id > previous
    assert store.task_assign(COORDINATOR, task, reviewer=replacement.name, cause=request.id) == moved
    assert signals == [True]
    rows = store._db.execute("SELECT agent, newest_event_id, received_event_id, state FROM wake_dispatch")
    assert {row[0]: tuple(row)[1:] for row in rows} == {
        REVIEWER: (previous, previous, "idle"),
        replacement.name: (moved_id, previous, "queued"),
    }
