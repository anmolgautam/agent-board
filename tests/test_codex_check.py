"""The board looks again at a Codex program that did not answer in time when the board started."""

from contextlib import closing
import errno
import logging
import os
from pathlib import Path
import subprocess
from threading import Condition, Event
import time
from types import SimpleNamespace

import pytest

from agent_board import pickup_runtime, store_wake, store_wake_dispatch
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from agent_board.wake_codex import WakeResult, probe_codex_version
from test_wake_limit import spend
from waits import MUST_HAPPEN


def until(answer, limit=MUST_HAPPEN):
    end = time.monotonic() + limit
    while not (found := answer()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.01)
    return found


@pytest.fixture
def paths(tmp_path, monkeypatch):
    for name, folder in (("BOARD_HOME", "home"), ("BOARD_STATE", "state")):
        (tmp_path / folder).mkdir(mode=0o700)
        monkeypatch.setenv(name, str(tmp_path / folder))
    return Paths()


@pytest.fixture
def program(paths, tmp_path):
    """Name a harmless stand-in as the Codex program, and return a way to write what it does."""
    folder = tmp_path / "program"
    folder.mkdir(mode=0o700)
    file = folder / "codex"

    def write(body: str) -> Path:
        file.write_text("#!/bin/sh\n" + body)
        file.chmod(0o700)
        paths.codex_path_file.write_text(f"{file}\n")
        paths.codex_path_file.chmod(0o600)
        return file

    return write


@pytest.fixture
def clock():
    return FakeClock(1_000)


@pytest.fixture
def store(tmp_path, clock):
    with closing(Store(tmp_path / "board.db", clock=clock)) as opened:
        yield opened


SLOW_ONCE = """
if [ ! -e "$0.asked" ]; then : > "$0.asked"; exec sleep 60; fi
echo "codex-cli 0.172.0"
"""


def _answer(output=b"codex-cli 0.172.0\n", code=0, error=None):
    def run(argv, **_options):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(argv, code, stdout=output)

    return run


@pytest.mark.parametrize(("run", "status"), [
    (_answer(), "supported"),
    (_answer(b"codex-cli 0.170.0\n"), "unsupported"),
    (_answer(error=subprocess.TimeoutExpired("codex", 2)), "no_answer"),
    (_answer(code=-9), "no_answer"),
    (_answer(error=OSError(errno.EAGAIN, "busy")), "no_answer"),
    (_answer(error=OSError(errno.ENOMEM, "full")), "no_answer"),
    (_answer(error=FileNotFoundError(errno.ENOENT, "no interpreter")), "unavailable"),
    (_answer(b"hello\n"), "unavailable"),
    (_answer(code=1), "unavailable"),
], ids=["good", "old", "slow", "killed", "no process", "no memory", "no interpreter", "no version", "failed"])
def test_only_a_check_that_could_not_finish_counts_as_no_answer(paths, program, run, status):
    program("exit 9\n")
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=run) == status


def _never(*_args, **_options):
    pytest.fail("a refused program was started")


def test_a_computer_without_a_named_program_is_not_set_up(paths):
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "not_set_up"


@pytest.mark.parametrize("fault", ["the named program is missing", "others may change the program", "others may change its folder",
                                   "others may change the name", "the name is not a full path", "the name is a link"])
def test_a_refused_program_is_not_allowed_and_never_started(paths, program, fault):
    file, name = program("exit 9\n"), paths.codex_path_file
    match fault:
        case "the named program is missing":
            file.unlink()
        case "others may change the program":
            file.chmod(0o722)
        case "others may change its folder":
            file.parent.chmod(0o722)
        case "others may change the name":
            name.chmod(0o622)
        case "the name is not a full path":
            name.write_text("codex\n")
        case "the name is a link":
            name.unlink()
            name.symlink_to(paths.state / "nowhere")
    assert probe_codex_version(name, paths.state, runner=_never) == "not_allowed"


def test_a_program_that_was_slow_at_the_start_is_asked_again(store, paths, program, clock):
    program(SLOW_ONCE)
    runtime = PickupRuntime(store, paths, lambda: None)
    try:
        assert runtime.start()
        assert not runtime.wake_available
        clock.advance(30)
        until(lambda: runtime._scheduler.tick() and runtime.wake_available)
    finally:
        assert runtime.stop()


class Answers:
    """Stand in for the check: give these answers in turn, then the last one again, and keep the time of each call."""

    def __init__(self, clock, *answers):
        self._clock, self._answers, self.asked = clock, list(answers), []

    def __call__(self, _path_file, _cwd):
        self.asked.append(self._clock.now() - 1_000)
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]


@pytest.fixture
def started(store, paths):
    runtimes = []

    def start(probe, **options):
        runtime = PickupRuntime(store, paths, lambda: None, version_probe=probe, **options)
        runtimes.append(runtime)
        if (listener := getattr(store, "listener", None)) is not None:
            runtime.configure_host_wake(listener)
        assert runtime.start()
        return runtime

    yield start
    for runtime in runtimes:
        assert runtime.stop()


def _ticks(runtime, clock, seconds, step=30):
    """Let this much time pass in the scheduler's own steps, and let each check end."""
    for _ in range(int(seconds / step)):
        clock.advance(step)
        while not runtime._scheduler._running.acquire(timeout=MUST_HAPPEN):
            pytest.fail("the scheduler is stuck")
        runtime._scheduler._running.release()
        runtime._scheduler.tick()
        until(lambda: not runtime._codex.busy)


def test_the_pauses_grow_to_five_minutes_and_no_further(started, clock):
    probe = Answers(clock, "no_answer")
    runtime = started(probe)
    _ticks(runtime, clock, 1_500)
    assert probe.asked == [0, 30, 90, 210, 450, 750, 1050, 1350]
    assert not runtime.wake_available


def test_a_program_that_answered_is_not_asked_again(started, clock):
    probe = Answers(clock, "no_answer", "supported")
    runtime = started(probe)
    _ticks(runtime, clock, 1_500)
    assert probe.asked == [0, 30]
    assert runtime.wake_available


@pytest.mark.parametrize("status", ["not_set_up", "not_allowed", "unsupported", "unavailable"])
def test_a_program_that_cannot_be_used_stays_off_and_is_looked_at_only_every_five_minutes(started, clock, status):
    probe = Answers(clock, status, status, "supported")
    runtime = started(probe)
    _ticks(runtime, clock, 570)
    assert (probe.asked, runtime.wake_available) == ([0, 300], False)
    _ticks(runtime, clock, 30)
    assert (probe.asked, runtime.wake_available) == ([0, 300, 600], True)


def test_a_clock_that_was_set_back_does_not_stop_the_checks(started, clock):
    probe = Answers(clock, "no_answer", "supported")
    runtime = started(probe)
    clock.timestamp -= 900
    runtime._scheduler._running.acquire()
    runtime._scheduler._running.release()
    runtime._scheduler.tick()
    until(lambda: runtime.wake_available)


def test_one_check_runs_at_a_time_and_nothing_waits_for_it(started, clock, store):
    entered, leave, calls = Event(), Event(), []

    def probe(_path_file, _cwd):
        calls.append(len(calls))
        if len(calls) == 1:
            return "no_answer"
        entered.set()
        assert leave.wait(MUST_HAPPEN)
        return "supported"

    runtime = started(probe)
    try:
        clock.advance(30)
        until(lambda: runtime._scheduler.tick() and entered.is_set())
        for _ in range(5):
            clock.advance(300)
            runtime._scheduler.tick()
        assert calls == [0, 1]
        # The check holds neither the store nor the scheduler nor a transaction.
        assert not store._db.in_transaction
        for lock in (store._lock, runtime._lifecycle, runtime._scheduler._running):
            assert lock.acquire(timeout=MUST_HAPPEN)
            lock.release()
        assert not runtime.wake_available
    finally:
        leave.set()
    until(lambda: runtime.wake_available)


def test_a_check_that_found_the_worker_full_is_made_at_the_next_time(started, clock, monkeypatch):
    probe = Answers(clock, "no_answer", "supported")
    runtime = started(probe)
    monkeypatch.setattr(runtime._worker, "_capacity", 0)
    _ticks(runtime, clock, 30)
    assert probe.asked == [0]
    monkeypatch.setattr(runtime._worker, "_capacity", 8)
    _ticks(runtime, clock, 30)
    assert probe.asked == [0, 60]
    assert runtime.wake_available


def test_a_check_that_crashes_is_made_again(started, clock):
    calls = []

    def probe(_path_file, _cwd):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("synthetic")
        return "supported" if len(calls) == 3 else "no_answer"

    runtime = started(probe)
    _ticks(runtime, clock, 90)
    assert runtime.wake_available


def test_the_log_names_each_change_once(started, clock, caplog):
    caplog.set_level(logging.INFO, logger="agent_board")
    runtime = started(Answers(clock, "no_answer", "no_answer", "not_allowed", "not_allowed", "supported"))
    _ticks(runtime, clock, 900)
    assert runtime.wake_available
    assert [(record.levelname, record.getMessage()) for record in caplog.records if "wake_runtime" in record.getMessage()] == [
        ("WARNING", "wake_runtime_no_answer"), ("WARNING", "wake_runtime_not_allowed"), ("INFO", "wake_runtime_supported"),
    ]


_THREAD = "13131313-1313-4313-8313-131313131313"


@pytest.fixture
def waiting(store, monkeypatch):
    """A verified Codex window with one assignment, and the notices that the board sends to it."""
    actor = store.join("codex-seat", "codex", channels=["general"])
    lead = store.join("lead-seat", "claude", channels=["general"])
    store.coordinator_take(lead.name, "general")
    with store._write() as now:
        store._db.execute("UPDATE channels SET git_dir='fixture.git',repo_id=? WHERE channel='general'", ("a" * 32,))
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                generation,generation_floor,channel,repo_id,expires_at)
                VALUES (?,'codex_queue',?,'verified',?,?,1,1,'general',?,?)""",
            (actor.name, _THREAD, actor.handle, now, "a" * 32, now + store_wake.BINDING_LEASE_SECONDS),
        )
    sent = []

    def send(job, *, timeout):
        sent.append(job)
        return WakeResult("sent", "zero", 0.0, native_item_id="24242424-2424-4424-8424-242424242424")

    monkeypatch.setattr(pickup_runtime, "run_wake", send)
    store.listener = SimpleNamespace(_changed=Condition(), _waits={}, _last_wait={}, _episode_clock=time.monotonic)
    key = store_wake_dispatch.BindingKey(actor.name, 1)

    def state():
        with store._read():
            row = store._db.execute("SELECT state FROM wake_dispatch WHERE agent=?", (actor.name,)).fetchone()
        return row and row["state"]

    return SimpleNamespace(actor=actor, lead=lead, sent=sent, key=key, state=state,
                           assign=lambda: store.create_task(lead.name, "general", "Work", team="codex", builder=actor.name))


def test_held_work_goes_out_by_itself_once_the_program_answers(started, clock, store, waiting):
    runtime = started(Answers(clock, "no_answer", "supported"))
    waiting.assign()
    clock.advance(3)
    until(lambda: waiting.state() == "deferred")
    assert waiting.sent == []
    clock.advance(27)
    until(lambda: runtime._scheduler.tick() and waiting.sent)
    until(lambda: waiting.state() == "sent")
    assert [job.item_count for job in waiting.sent] == [1]


def test_a_notice_that_was_put_off_while_the_program_came_back_is_not_lost(started, clock, store, waiting, monkeypatch):
    runtime = started(Answers(clock, "supported"))
    doorbells = runtime._doorbells
    runtime._wake_available = False
    waiting.assign()
    clock.advance(3)
    until(lambda: waiting.state() == "deferred")
    runtime._wake_available = True  # It came back between the look at the program and the settlement.
    clock.advance(31)
    doorbells.scheduler.signal()
    until(lambda: waiting.state() == "sent")
    assert len(waiting.sent) == 1


def test_held_work_stays_within_the_limits(started, clock, store, waiting):
    runtime = started(Answers(clock, "no_answer", "supported"))
    waiting.assign()
    clock.advance(3)
    until(lambda: waiting.state() == "deferred")
    with store._write() as now:
        spend(store._db, waiting.actor.name, [now] * 10)
    clock.advance(27)
    until(lambda: runtime._scheduler.tick() and runtime.wake_available)
    until(lambda: waiting.state() == "queued")
    runtime._doorbells._scan()
    assert waiting.sent == []


def test_a_window_that_is_gone_is_not_offered_again(started, clock, store, waiting):
    runtime = started(Answers(clock, "no_answer", "supported"))
    waiting.assign()
    clock.advance(3)
    until(lambda: waiting.state() == "deferred")
    with store._write() as now:
        store._db.execute("UPDATE wake_targets SET expires_at=? WHERE agent=?", (now + 1, waiting.actor.name))
    clock.advance(27)
    until(lambda: runtime._scheduler.tick() and runtime.wake_available)
    clock.advance(31)
    runtime._doorbells._scan()
    assert waiting.sent == []
    assert waiting.state() != "queued"


SLOW_ALWAYS = {
    "it says nothing": "echo $$ >> \"$0.pids\"\nexec sleep 60\n",
    "it closes its output and stays": "echo $$ >> \"$0.pids\"\nexec 1>&-\nexec sleep 60\n",
}


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.parametrize("body", SLOW_ALWAYS.values(), ids=SLOW_ALWAYS)
def test_a_stop_ends_a_running_check_and_leaves_no_process(store, paths, program, clock, caplog, body):
    pids = Path(f"{program(body)}.pids")
    first = iter(["no_answer"])
    runtime = PickupRuntime(store, paths, lambda: None)
    runtime._codex._probe, real = (lambda *_: next(first)), runtime._codex._probe
    assert runtime.start()
    runtime._codex._probe = real
    clock.advance(30)
    until(lambda: runtime._scheduler.tick() and pids.exists() and pids.read_text().strip())
    caplog.clear()
    assert runtime.stop()
    until(lambda: _gone(int(pids.read_text())))
    assert not runtime.wake_available
    assert "wake_runtime" not in caplog.text


def test_an_answer_after_the_stop_changes_nothing(store, paths, clock):
    entered, leave = Event(), Event()
    answers = iter(["no_answer"])

    def probe(_path_file, _cwd):
        if (first := next(answers, None)) is not None:
            return first
        entered.set()
        assert leave.wait(MUST_HAPPEN)
        return "supported"

    runtime = PickupRuntime(store, paths, lambda: None, version_probe=probe)
    assert runtime.start()
    clock.advance(30)
    until(lambda: runtime._scheduler.tick() and entered.is_set())
    assert not runtime.stop()  # This one cannot be ended, so the owner of the store waits for it.
    leave.set()
    runtime.wait_closed()
    assert not runtime.wake_available
