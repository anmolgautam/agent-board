"""Check runtime dispatch wiring with a disposable store and scripted host results."""

from contextlib import closing, contextmanager
from errno import EMFILE
from threading import Condition, Event, Lock
from types import SimpleNamespace

import pytest

from agent_board import pickup_runtime, store_actions, store_wake, store_wake_dispatch as dispatch, wake_codex
from agent_board.clock import FakeClock
from agent_board.errors import Busy
from agent_board.paths import Paths
from agent_board.pickup_scheduler import WakeScheduler
from agent_board.presence import WaitEpisode, WaitTicket
from agent_board.store import Store
from agent_board.wake_codex import DoorbellJob, WakeResult
from waits import MUST_HAPPEN


_THREAD = "13131313-1313-4313-8313-131313131313"
_CHANNEL = "general"


@pytest.fixture
def runtime(tmp_path, monkeypatch, request):
    clock = FakeClock(100)
    method = getattr(request, "param", "codex_queue")
    kind = "codex" if method == "codex_queue" else "claude"
    with closing(Store(tmp_path / "wake-runtime.sqlite", clock=clock)) as store:
        actor = store.join(f"{kind}-seat", kind, channels=[_CHANNEL])
        lead = store.join("lead-seat", "claude" if kind == "codex" else "codex", channels=[_CHANNEL])
        store.coordinator_take(lead.name, _CHANNEL)
        with store._write() as now:
            store._db.execute("UPDATE channels SET git_dir='fixture.git',repo_id=? WHERE channel=?", ("a" * 32, _CHANNEL))
            store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                    generation,generation_floor,channel,repo_id,expires_at)
                    VALUES (?,?,?,'verified',?,?,1,1,?,?,?)""",
                (actor.name, method, _THREAD, actor.handle, now, _CHANNEL, "a" * 32, now + store_wake.BINDING_LEASE_SECONDS),
            )
        calls, counts = [], []
        outcomes = ["sent"]

        def send(job, *, timeout):
            calls.append((job, timeout))
            return WakeResult(outcomes[0], None, 0.0)

        count = store_actions.wake_duty_count

        def observe_count(*args, **kwargs):
            counts.append(True)
            return count(*args, **kwargs)

        monkeypatch.setattr(pickup_runtime, "run_wake", send)
        monkeypatch.setattr(store_actions, "wake_duty_count", observe_count)
        listener = SimpleNamespace(_changed=Condition(), _waits={}, _last_wait={}, _episode_clock=clock.now)
        runner = pickup_runtime.PickupRuntime(store, Paths(), lambda: None, version_probe=lambda *_: "supported")
        runner.configure_host_wake(listener)
        runner._wake_available = True
        assignment = store.create_task(lead.name, _CHANNEL, "Fixture assignment", team=kind, builder=actor.name)
        key = dispatch.BindingKey(actor.name, 1)
        try:
            yield SimpleNamespace(store=store, clock=clock, runner=runner, key=key, actor=actor,
                                  listener=listener, calls=calls, counts=counts, outcomes=outcomes, event_id=int(assignment.id[2:]))
        finally:
            runner.stop()


def _row(runtime):
    with runtime.store._read():
        return runtime.store._db.execute("SELECT * FROM wake_dispatch WHERE agent=? AND generation=?",
                                         (runtime.key.agent, runtime.key.generation)).fetchone()


@pytest.mark.parametrize("presence,suppressed", [("same_ticket", True), ("recent_wait", True), ("other_ticket", False), ("old_wait", False)])
def test_production_listener_precedence_and_host_deadline(runtime, presence, suppressed):
    listener, clock, actor = runtime.listener, runtime.clock, runtime.actor
    clock.advance(dispatch.COALESCE_SECONDS)
    if presence in {"same_ticket", "other_ticket"}:
        listener._waits[actor.name] = WaitTicket(actor.handle if presence == "same_ticket" else "other-window")
    else:
        gap = 1 if presence == "recent_wait" else 11
        listener._last_wait[actor.name] = WaitEpisode(actor.handle, clock.now() - gap, clock.now() - 12)

    runtime.runner._doorbells.deliver(runtime.key)
    if suppressed:
        row = _row(runtime)
        assert (row["state"], row["retry_at"]) == ("queued", clock.now() + dispatch.COALESCE_SECONDS)
        assert runtime.calls == runtime.counts == []
        listener._waits.clear()
        listener._last_wait.clear()
        clock.advance(dispatch.COALESCE_SECONDS)
        runtime.runner._doorbells.deliver(runtime.key)

    (job, timeout), = runtime.calls
    assert isinstance(job, DoorbellJob) and job.item_count == 1
    assert timeout == 15.0 < dispatch.ATTEMPT_LEASE_SECONDS
    assert _row(runtime)["received_event_id"] is None


@pytest.mark.parametrize("outcome", ["unavailable", "spawn_failed"])
def test_pre_enqueue_failure_retries_without_waiting_for_authenticated_activity(runtime, outcome):
    runtime.clock.advance(dispatch.COALESCE_SECONDS)
    runtime.outcomes[:] = [outcome]
    for delay in (5, 15):
        runtime.runner._doorbells.deliver(runtime.key)
        row = _row(runtime)
        assert (row["state"], row["retry_at"]) == ("queued", runtime.clock.now() + delay)
        runtime.clock.advance(delay)
    runtime.runner._doorbells.deliver(runtime.key)
    assert _row(runtime)["state"] == "failed"
    assert len(runtime.calls) == 3


def test_a_third_transport_retry_never_runs(runtime):
    runtime.outcomes[:] = ["spawn_failed"]
    for delay in (dispatch.COALESCE_SECONDS, 5, 15):
        runtime.clock.advance(delay)
        runtime.runner._doorbells.deliver(runtime.key)
    for seconds in (30, 60, 600):
        runtime.clock.advance(seconds)
        runtime.runner._doorbells._scan()
        runtime.runner._doorbells.deliver(runtime.key)
    assert _row(runtime)["state"] == "failed"
    assert len(runtime.calls) == 3


def test_adapter_spawn_error_schedules_first_retry(runtime, tmp_path, monkeypatch):
    executable = tmp_path / "fixture-codex"
    executable.write_bytes(b"synthetic executable; not launched")
    executable.chmod(0o700)
    config = Paths().codex_path_file
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(str(executable))
    config.chmod(0o600)
    commands = []

    def fail_spawn(argv, **kwargs):
        commands.append(argv)
        raise OSError(EMFILE, "synthetic spawn failure")

    monkeypatch.setattr(wake_codex.subprocess, "Popen", fail_spawn)
    monkeypatch.setattr(pickup_runtime, "run_wake", wake_codex.run_wake)
    runtime.clock.advance(dispatch.COALESCE_SECONDS)
    runtime.runner._doorbells.deliver(runtime.key)
    assert commands == [[str(executable), "queue", "--thread", _THREAD, "--message", "[Agent Board] 1 items waiting."]]
    row = _row(runtime)
    assert (row["state"], row["retry_at"]) == ("queued", runtime.clock.now() + 5)


def _start_attempt(runtime):
    runtime.clock.advance(dispatch.COALESCE_SECONDS)
    with runtime.store._write() as now:
        attempt = dispatch.begin(runtime.store._db, runtime.key, now)
        assert attempt is not None and dispatch.mark_emitting(runtime.store._db, attempt, now)
    assert _row(runtime)["state"] == "dispatching"


def test_runtime_start_recovers_interrupted_attempt_without_resending(runtime, monkeypatch):
    _start_attempt(runtime)
    # Keep periodic maintenance from making this startup assertion pass by itself.
    monkeypatch.setattr(WakeScheduler, "start", lambda _: True)
    assert runtime.runner.start()
    assert _row(runtime)["state"] == "uncertain"
    assert runtime.calls == []


def test_runtime_maintenance_uses_fake_clock_to_recover_expired_lease(runtime):
    doorbells = runtime.runner._doorbells
    doorbells._scan()
    _start_attempt(runtime)
    assert doorbells._scan() == []
    assert _row(runtime)["state"] == "dispatching"
    runtime.clock.advance(30)
    assert doorbells._scan() == []
    assert _row(runtime)["state"] == "uncertain"
    assert runtime.calls == []


def test_scheduler_backoff_does_not_immediately_reoffer_an_unsettled_key(monkeypatch):
    clock = FakeClock(100)
    key, other = dispatch.BindingKey("one", 1), dispatch.BindingKey("two", 1)
    offered = []
    scheduler = WakeScheduler(lambda: [key, other], lambda _: False, clock=clock.now)
    monkeypatch.setattr(scheduler._pool, "submit", lambda item: offered.append(item) or True)
    scheduler._deliver(key)
    scheduler.tick()
    assert offered == [other]
    clock.advance(dispatch.COALESCE_SECONDS)
    scheduler.tick()
    assert offered == [other, key]


def test_real_scheduler_bounds_ready_jobs_and_reoffers_durable_overflow():
    keys = [dispatch.BindingKey(f"fixture-{index}", 1) for index in range(70)]
    release, workers_blocked, first_batch_finished, done = Event(), Event(), Event(), Event()
    pending, seen = set(keys), set()
    batch = keys[:4]
    lock = Lock()

    def scan():
        with lock:
            return [key for key in batch if key in pending]

    def deliver(key):
        with lock:
            assert key not in seen
            seen.add(key)
            if len(seen) == 4:
                workers_blocked.set()
        assert release.wait(MUST_HAPPEN)
        with lock:
            pending.remove(key)
            if len(pending) == 2:
                first_batch_finished.set()
            if not pending:
                done.set()
        return True

    scheduler = WakeScheduler(scan, deliver)
    assert scheduler._pool.start()
    try:
        scheduler.tick()
        assert workers_blocked.wait(MUST_HAPPEN)
        batch = keys
        scheduler.tick()
        assert scheduler._ready == set(keys[:68])
        assert pending == set(keys)
        release.set()
        assert first_batch_finished.wait(MUST_HAPPEN)
        scheduler.tick()
        assert done.wait(MUST_HAPPEN)
        assert seen == set(keys)
    finally:
        release.set()
        assert scheduler.stop()


def test_binding_seen_skips_writer_for_current_lease_and_throttles_reoffer(runtime, monkeypatch):
    writes = []
    original = runtime.store._write

    @contextmanager
    def track_writer():
        writes.append(True)
        with original() as now:
            yield now

    monkeypatch.setattr(runtime.store, "_write", track_writer)
    runtime.runner.binding_seen(runtime.actor)
    assert writes == []
    runtime.clock.advance(dispatch.COALESCE_SECONDS)
    runtime.runner._wake_available = False
    runtime.runner._doorbells.deliver(runtime.key)
    assert _row(runtime)["state"] == "deferred"
    runtime.runner.binding_seen(runtime.actor)
    assert _row(runtime)["state"] == "queued"
    runtime.runner._doorbells.deliver(runtime.key)
    assert _row(runtime)["state"] == "deferred"
    writes.clear()
    runtime.runner.binding_seen(runtime.actor)
    assert writes == []
    runtime.clock.advance(store_wake.BINDING_RENEW_INTERVAL_SECONDS)
    runtime.runner.binding_seen(runtime.actor)
    assert writes == [True]
    assert _row(runtime)["state"] == "queued"


@pytest.mark.parametrize("runtime", ["claude_channel"], indirect=True)
def test_deferred_channel_waits_for_its_connector_before_spending_reoffer(runtime):
    runtime.clock.advance(dispatch.COALESCE_SECONDS)
    runtime.runner._doorbells.deliver(runtime.key)
    assert _row(runtime)["state"] == "deferred"
    runtime.runner.binding_seen(runtime.actor)
    assert _row(runtime)["state"] == "deferred"

    actor = runtime.actor
    runtime.runner.channels.register(actor.name, actor.handle, _THREAD, "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee", capacity=1)
    runtime.runner.binding_seen(actor)
    assert _row(runtime)["state"] == "queued"


def test_busy_wake_bookkeeping_does_not_break_authenticated_request(runtime, monkeypatch, caplog):
    def busy(_):
        raise Busy()

    monkeypatch.setattr(runtime.runner._doorbells, "seen", busy)
    runtime.runner.binding_seen(runtime.actor)
    assert "wake_binding_seen_failed code=busy" in caplog.text


def test_stop_shuts_wake_intake_before_closing_channels(runtime, monkeypatch):
    order = []
    monkeypatch.setattr(runtime.runner._doorbells.scheduler, "stop", lambda: order.append("stop pool") or True)
    monkeypatch.setattr(runtime.runner.channels, "close", lambda: order.append("close channels"))
    assert runtime.runner.stop()
    assert order == ["stop pool", "close channels"]
