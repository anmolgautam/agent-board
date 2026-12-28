"""Runtime wiring with fake dispatch and disposable test path values."""

from contextlib import closing
import logging
from threading import Event

import pytest

from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime, ReminderDelivery
from agent_board.store import Store
from agent_board.store_pickup_due import DueBatch
from agent_board.store_wake import Deadlines, Reservation, TargetBinding
from agent_board.wake_codex import WakeResult, run_wake
from waits import MUST_HAPPEN

_THREAD_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.fixture
def runtime_store(tmp_path):
    with closing(Store(tmp_path / "board.db", clock=FakeClock(100))) as store:
        yield store


def _reservation():
    return Reservation(1, "W", "builder", TargetBinding("builder", "verified"), 2, Deadlines(100, 200))


@pytest.mark.parametrize("status", ["supported", "unavailable", "unsupported"])
def test_start_checks_version_once_and_runs_nudges_without_unsupported_wakes(runtime_store, monkeypatch, caplog, status):
    from agent_board import store_wake_delivery

    observed = Event()
    caplog.set_level(logging.INFO, logger="agent_board.pickup_runtime")
    paths = Paths()
    probes = []
    reservations = []

    def probe(path_file, cwd):
        probes.append((path_file, cwd))
        return status

    def due(*, reserve):
        reservations.append(reserve)
        return DueBatch(1, 1, ())

    monkeypatch.setattr(runtime_store, "pickup_due", due)
    runtime = PickupRuntime(
        runtime_store, paths, observed.set, version_probe=probe,
        runner=lambda *_args, **_kwargs: pytest.fail("version gate launched a real queue operation"),
    )
    member = _approved(runtime_store)
    try:
        assert runtime.start()
        assert observed.wait(MUST_HAPPEN)
        assert not runtime.start()
        assert runtime.wake_available is (status == "supported")
        if status != "supported":
            with runtime_store._write() as now:
                handshake = store_wake_delivery.prepare_handshake(runtime_store._db, member.name, now)
            assert handshake is not None
            assert not runtime.enqueue_handshake(handshake)
            assert runtime_store._db.execute(
                "SELECT state FROM wake_attempts WHERE id=?", (handshake.attempt_id,),
            ).fetchone()[0] == "unavailable"
    finally:
        assert runtime.stop()
    assert probes == [(paths.codex_path_file, paths.state)]
    assert all(callable(reserve) is (status == "supported") for reserve in reservations)
    levels = {"unavailable": logging.INFO, "unsupported": logging.WARNING}
    expected = [] if status == "supported" else [("agent_board.pickup_runtime", levels[status], f"wake_runtime_{status}")]
    assert caplog.record_tuples == expected


@pytest.mark.parametrize("outcome, exit_class", [("sent", "zero"), ("unavailable", "-")])
def test_runtime_passes_opaque_committed_job_to_injected_runner(
    runtime_store, monkeypatch, tmp_path, caplog, outcome, exit_class,
):
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "board-home"))
    paths = Paths()
    caplog.set_level("INFO", logger="agent_board.pickup_runtime")
    settled = Event()
    calls = []
    reservation = _reservation()

    def due(*, reserve):
        assert callable(reserve)
        calls.append("commit")
        return DueBatch(1, 1, (reservation,))

    def begin(job):
        assert job is reservation
        calls.append("begin")
        return ReminderDelivery(33, _THREAD_ID)

    def runner(job, *, timeout):
        assert (job.event_number, job.thread_id) == (33, _THREAD_ID)
        assert job.codex_path_file == paths.home / "codex-path"
        assert job.cwd == paths.state
        assert timeout == 15
        calls.append("runner")
        if outcome == "unavailable":
            return run_wake(
                job, timeout=timeout, runner=lambda *_args, **_kwargs: pytest.fail("unconfigured runner launched"),
            )
        return WakeResult("sent", "zero", 0.01)

    def settle(job, expected, outcome):
        assert job is reservation
        calls.append((expected, outcome))
        settled.set()

    monkeypatch.setattr(runtime_store, "pickup_due", due)
    runtime = PickupRuntime(
        runtime_store, paths, lambda: calls.append("notify"), begin_reminder=begin, settle=settle, runner=runner,
        version_probe=lambda *_: "supported",
    )
    try:
        assert runtime.start()
        assert settled.wait(MUST_HAPPEN)
    finally:
        assert runtime.stop()
    assert calls == ["commit", "notify", "begin", "runner", ("dispatching", outcome)]
    assert caplog.messages == [
        f"wake_attempt agent=builder request=e-33 stage=W outcome={outcome} exit={exit_class}",
    ]
    assert not runtime.start()


def test_runtime_recovers_before_first_due_transaction(runtime_store, monkeypatch):
    observed = Event()
    first_due = []

    with runtime_store._write():
        runtime_store._db.execute("INSERT INTO agents(name,kind,channels) VALUES ('synthetic','codex','[]')")
        runtime_store._db.executemany(
            "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H','synthetic',100,?)",
            [("reserved",), ("dispatching",)],
        )

    def due(*, reserve):
        assert callable(reserve)
        with runtime_store._read():
            states = [row[0] for row in runtime_store._db.execute("SELECT state FROM wake_attempts ORDER BY id")]
        first_due.extend(states)
        observed.set()
        return DueBatch(0, 0, ())

    monkeypatch.setattr(runtime_store, "pickup_due", due)
    runtime = PickupRuntime(
        runtime_store, Paths(), lambda: None, begin_reminder=lambda _job: None,
        settle=lambda *_args: None, runner=lambda *_args, **_kwargs: pytest.fail("empty tick launched a runner"),
        version_probe=lambda *_: "supported",
    )
    try:
        assert runtime.start()
        assert observed.wait(MUST_HAPPEN)
    finally:
        assert runtime.stop()
    assert first_due == ["cancelled", "ambiguous"]


def test_handshake_runner_uses_fixed_template_and_a_silent_fake_process(tmp_path, monkeypatch):
    from subprocess import CompletedProcess
    from agent_board import wake_codex
    from agent_board.wake_codex import HandshakeJob, run_wake

    executable = tmp_path / "synthetic-codex"
    monkeypatch.setattr(wake_codex, "_configured_path", lambda _path: executable)
    monkeypatch.setattr(wake_codex, "_trusted_executable", lambda _path: executable)
    monkeypatch.setattr(wake_codex, "_launch_env", lambda *_paths: {"PATH": "/usr/bin"})
    calls = []

    def fake_process(argv, **options):
        calls.append((argv, options))
        return CompletedProcess(argv, 0)

    nonce = "w-0123456789abcdef"
    task = HandshakeJob(_THREAD_ID, nonce, tmp_path / "codex-path", tmp_path, "wake-agent@abc123")
    result = run_wake(task, runner=fake_process, timeout=15)
    assert result.outcome == "sent"
    argv, options = calls[0]
    assert argv == [
        str(executable), "queue", "--thread", _THREAD_ID, "--resume", "--message",
        f"Agent Board: to confirm wake for this window run: board --as wake-agent@abc123 wake confirm {nonce}",
    ]
    assert options["shell"] is False and options["timeout"] == 15
    assert options["stdout"] == options["stderr"]
    assert _THREAD_ID not in repr(task) and nonce not in repr(task)

    from agent_board.errors import InvalidInput

    with pytest.raises(InvalidInput):
        run_wake(HandshakeJob(_THREAD_ID, "wrong-proof-shape", tmp_path / "codex-path", tmp_path, "wake-agent@abc123"), runner=fake_process)
    assert len(calls) == 1


def _approved(store):
    from agent_board import store_wake

    member = store.join("wake-agent", "codex")
    lead = store.join("lead-agent", "claude")
    store.lead_take(lead.name, "general")
    with store._write() as now:
        store._db.execute("INSERT INTO board_control(singleton, channel) VALUES (1, 'general')")
        assert store_wake.enable(store._db, member.name, member.handle, _THREAD_ID, now) == "pending"
        store_wake.approve(store._db, lead.name, member.name, now)
    return member


def test_handshake_reservation_rechecks_its_live_binding_and_never_claims_twice(runtime_store):
    from agent_board import store_wake_delivery

    member = _approved(runtime_store)
    db = runtime_store._db
    with runtime_store._write() as now:
        reservation = store_wake_delivery.prepare_handshake(db, member.name, now)
        assert reservation is not None and reservation.nonce not in repr(reservation)
        assert store_wake_delivery.handshake_is_current(db, reservation, now)
        delivery = store_wake_delivery.begin_handshake(db, reservation, now)
        assert delivery == _THREAD_ID
        assert store_wake_delivery.begin_handshake(db, reservation, now) is None
        assert store_wake_delivery.finish_delivery(db, reservation.attempt_id, "dispatching", "sent")
        assert not store_wake_delivery.finish_delivery(db, reservation.attempt_id, "reserved", "cancelled")
    assert db.execute("SELECT state FROM wake_attempts WHERE id=?", (reservation.attempt_id,)).fetchone()[0] == "sent"


def test_handshake_rate_refusal_and_replacement_are_durable(runtime_store):
    from agent_board import store_wake, store_wake_controls, store_wake_delivery

    member = _approved(runtime_store)
    db = runtime_store._db
    with runtime_store._write() as now:
        first = store_wake_delivery.prepare_handshake(db, member.name, now)
        assert first is not None
        assert [tuple(row) for row in db.execute(
            "SELECT id, stage, state FROM wake_attempts ORDER BY id"
        )] == [(first.attempt_id, "H", "reserved")]
        assert store_wake_controls.show(db, member.name, member.name)["handshake"] == "reserved"
        store_wake.enable(db, member.name, member.handle, _THREAD_ID, now)
        assert store_wake_delivery.prepare_handshake(db, member.name, now) is None
        assert store_wake_delivery.begin_handshake(db, first, now) is None
        assert store_wake_controls.show(db, member.name, member.name)["handshake"] == "rate_limited"
    assert [tuple(row) for row in db.execute(
        "SELECT stage, state FROM wake_attempts ORDER BY id"
    )] == [("H", "cancelled"), ("H", "rate_limited")]



def test_runtime_drives_approved_handshake_without_running_a_real_process(runtime_store, caplog):
    from agent_board import store_wake_delivery
    from agent_board.wake_codex import HandshakeJob

    caplog.set_level("INFO", logger="agent_board.pickup_runtime")
    member = _approved(runtime_store)
    finished = Event()
    calls = []

    def runner(job, *, timeout):
        assert isinstance(job, HandshakeJob)
        assert timeout == 15
        with runtime_store._read():
            state = runtime_store._db.execute("SELECT state FROM wake_attempts WHERE stage='H'").fetchone()[0]
        assert state == "dispatching"
        calls.append(job)
        finished.set()
        return WakeResult("sent", "zero", 0.01)

    runtime = PickupRuntime(
        runtime_store, Paths(), lambda: None, runner=runner, version_probe=lambda *_: "supported",
    )
    try:
        assert runtime.start()
        with runtime_store._write() as now:
            reservation = store_wake_delivery.prepare_handshake(runtime_store._db, member.name, now)
        assert reservation is not None
        assert runtime.enqueue_handshake(reservation)
        assert finished.wait(MUST_HAPPEN)
    finally:
        assert runtime.stop()
    assert len(calls) == 1
    assert runtime_store._db.execute("SELECT state FROM wake_attempts WHERE stage='H'").fetchone()[0] == "sent"

    assert caplog.messages == [
        "wake_attempt agent=wake-agent request=- stage=H outcome=sent exit=zero",
    ]


def test_runtime_cancels_a_handshake_that_expires_in_the_queue(runtime_store, monkeypatch):
    from agent_board import store_wake_delivery

    member = _approved(runtime_store)
    queued = []
    runtime = PickupRuntime(
        runtime_store, Paths(), lambda: None,
        runner=lambda *_args, **_kwargs: pytest.fail("expired handshake reached the runner"),
        version_probe=lambda *_: "supported",
    )

    def submit(reservation):
        queued.append(reservation)
        return True

    monkeypatch.setattr(runtime._worker, "submit", submit)
    try:
        assert runtime.start()
        with runtime_store._write() as now:
            reservation = store_wake_delivery.prepare_handshake(runtime_store._db, member.name, now)
        assert reservation is not None
        assert runtime.enqueue_handshake(reservation)
        assert queued == [reservation]

        runtime_store._clock.advance(600)
        runtime._dispatch(queued.pop())
    finally:
        assert runtime.stop()
    row = runtime_store._db.execute("SELECT state FROM wake_attempts WHERE id=?", (reservation.attempt_id,)).fetchone()
    assert row["state"] == "cancelled"


def test_reminder_re_resolves_a_team_handover_before_dispatch(runtime_store):
    from agent_board import store_wake, store_wake_delivery

    member = _approved(runtime_store)
    replacement = runtime_store.join("replacement", "codex")
    db = runtime_store._db
    with runtime_store._write() as now:
        store_wake.queue_handshake(db, member.name, "w-0123456789abcdef", now)
        assert store_wake.confirm(db, member.name, member.handle, "w-0123456789abcdef", now) == "verified"
        thread = db.execute("SELECT id FROM threads WHERE channel='general' AND kind='room'").fetchone()[0]
        request = db.execute(
            "INSERT INTO events(thread_id,type,author,state,created_at,data) VALUES (?,'question.ask','lead-agent','',?,'{}')",
            (thread, now),
        ).lastrowid
        db.execute(
            """INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,route,route_name)
               VALUES (1,?,'lead-agent','team:codex','Synthetic question',?,'team','codex')""",
            (thread, request),
        )
        pickup = db.execute(
            """INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at,wake_due)
               VALUES (?,?,'question','Q-1',?,?,?)""",
            (request, thread, member.name, now, now),
        ).lastrowid
        reservation = store_wake.reserve(db, pickup, "W", member.name, now)
        assert reservation is not None
        db.execute("UPDATE teams SET coordinator=? WHERE channel='general' AND name='codex'", (replacement.name,))
        assert db.execute("SELECT target FROM pickups WHERE id=?", (pickup,)).fetchone()[0] == member.name
        assert store_wake_delivery.begin_reminder(db, reservation, now) is None
    assert db.execute("SELECT state FROM wake_attempts WHERE id=?", (reservation.attempt_id,)).fetchone()[0] == "cancelled"


def test_handshake_and_confirmation_keep_the_approval_anchor(runtime_store):
    from agent_board import store_wake, store_wake_delivery

    member = _approved(runtime_store)
    db = runtime_store._db
    runtime_store._clock.advance(1)
    with runtime_store._write() as now:
        reservation = store_wake_delivery.prepare_handshake(db, member.name, now)
        assert reservation is not None
        assert db.execute("SELECT set_at FROM wake_targets WHERE agent=?", (member.name,)).fetchone()[0] == 100
    runtime_store._clock.advance(1)
    with runtime_store._write() as now:
        assert store_wake.confirm(db, member.name, member.handle, reservation.nonce, now) == "verified"
        assert db.execute("SELECT set_at FROM wake_targets WHERE agent=?", (member.name,)).fetchone()[0] == 100


@pytest.mark.parametrize("unavailable", ["worker", "scheduler"])
def test_runtime_start_is_false_when_a_component_cannot_start(runtime_store, monkeypatch, unavailable):
    attempts = []

    def worker_start():
        attempts.append("worker")
        return unavailable != "worker"

    def scheduler_start():
        attempts.append("scheduler")
        return unavailable != "scheduler"

    def worker_stop():
        attempts.append("worker stopped")
        return True

    runtime = PickupRuntime(runtime_store, Paths(), lambda: None)
    monkeypatch.setattr(runtime._worker, "start", worker_start)
    monkeypatch.setattr(runtime._worker, "stop", worker_stop)
    monkeypatch.setattr(runtime._scheduler, "start", scheduler_start)
    assert not runtime.start()
    expected = ["worker"] if unavailable == "worker" else ["worker", "scheduler", "worker stopped"]
    assert attempts == expected
    assert not runtime.start()
    assert attempts == expected


def test_concurrent_stop_reports_resources_still_in_use_while_cancelling(runtime_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    entered = Event()
    release = Event()

    def cancel_and_stop():
        if not entered.is_set():
            entered.set()
            assert release.wait(MUST_HAPPEN)
        return True

    runtime = PickupRuntime(runtime_store, Paths(), lambda: None)
    monkeypatch.setattr(runtime._worker, "stop", cancel_and_stop)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(runtime.stop)
        assert entered.wait(MUST_HAPPEN)
        try:
            assert not runtime.stop()
        finally:
            release.set()
        assert first.result(timeout=5)
    runtime.wait_closed()


def test_parallel_callbacks_settle_only_their_expected_states(runtime_store):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from agent_board.store_wake_delivery import HandshakeReservation

    member = _approved(runtime_store)
    with runtime_store._write() as now:
        ids = [
            runtime_store._db.execute(
                "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,?)",
                (member.name, now, state),
            ).lastrowid
            for state in ("dispatching", "reserved", "reserved")
        ]
    finished, cancelled, overflow = [HandshakeReservation(number, member.name, "w-0123456789abcdef") for number in ids]
    runtime = PickupRuntime(runtime_store, Paths(), lambda: None)
    ready = Barrier(3, timeout=5)

    def settle(callback):
        ready.wait()
        callback()

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [
            pool.submit(settle, callback)
            for callback in (
                lambda: runtime._finish(finished, "dispatching", "sent"),
                lambda: (runtime._cancel(finished), runtime._cancel(cancelled)),
                lambda: runtime._overflow(overflow),
            )
        ]
        for result in results:
            result.result(timeout=5)
    assert [row[0] for row in runtime_store._db.execute("SELECT state FROM wake_attempts ORDER BY id")] == [
        "sent", "cancelled", "rate_limited",
    ]
