"""The board looks again at a Codex program that did not answer in time when the board started."""

from contextlib import closing
import errno
import json
import logging
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Condition, Event
import time
from types import SimpleNamespace

import pytest

from agent_board import cli, cli_lifecycle, cli_owner, codex_check, pickup_runtime, store_wake, store_wake_dispatch, wake_codex
from agent_board.cli_pickup import _UNAVAILABLE_WAKE, wake_text
from agent_board.next_steps import CODEX_OFF, codex_wake_off
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from agent_board.wake_codex import _MIN_VERSION, WakeResult, probe_codex_version
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401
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
def test_a_program_that_gave_a_clear_result_is_not_asked_again(started, clock, status):
    probe = Answers(clock, status, "supported")
    runtime = started(probe)
    _ticks(runtime, clock, 900)
    assert (probe.asked, runtime.wake_available) == ([0], False)


def test_a_later_check_can_find_a_refused_program_and_then_ends(started, clock):
    probe = Answers(clock, "no_answer", "not_allowed", "supported")
    runtime = started(probe)
    _ticks(runtime, clock, 900)
    assert (probe.asked, runtime.wake_available, runtime.codex_reason) == ([0, 30], False, "codex_not_allowed")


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
        assert calls == [0, 1] and not runtime._worker._jobs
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


@pytest.mark.parametrize(("last", "level"), [("supported", "INFO"), ("not_allowed", "WARNING")])
def test_the_log_names_each_change_once(started, clock, caplog, last, level):
    caplog.set_level(logging.INFO, logger="agent_board")
    runtime = started(Answers(clock, "no_answer", "no_answer", "no_answer", last))
    _ticks(runtime, clock, 900)
    assert runtime.wake_available is (last == "supported")
    assert [(record.levelname, record.getMessage()) for record in caplog.records if "wake_runtime" in record.getMessage()] == [
        ("WARNING", "wake_runtime_no_answer"), (level, f"wake_runtime_{last}"),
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


def test_held_work_is_left_alone_while_the_program_cannot_be_used(started, clock, store, waiting):
    runtime = started(Answers(clock, "not_allowed"))
    waiting.assign()
    clock.advance(3)
    until(lambda: waiting.state() == "deferred")
    for _ in range(3):
        clock.advance(31)
        runtime._doorbells._scan()
        assert waiting.state() == "deferred"


@pytest.mark.parametrize(("change", "offered"), [
    ("", 1), ("expires_at=1000", 0), ("state='stale'", 0), ("method='claude_channel'", 0), ("method='opencode_session'", 0),
], ids=["a Codex window", "its wake ended", "another window", "a Claude terminal", "an OpenCode chat"])
def test_only_the_held_work_of_a_reachable_codex_window_is_offered(store, waiting, change, offered):
    with store._write() as now:
        db = store._db
        if change:
            db.execute("DROP TRIGGER wake_target_rebind")
            db.execute(f"UPDATE wake_targets SET {change}")
        db.execute("INSERT INTO wake_dispatch(agent,generation,state,retry_at) VALUES (?,1,'deferred',?)", (waiting.actor.name, now + 900))
        assert store_wake_dispatch.offer_held(db, now) == offered
        assert db.execute("SELECT state FROM wake_dispatch").fetchone()[0] == ("queued" if offered else "deferred")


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
def test_a_stop_ends_a_running_check_and_leaves_no_process(store, paths, program, clock, caplog, monkeypatch, body):
    monkeypatch.setattr(wake_codex, "_VERSION_TIMEOUT", 60.0)  # So only the stop can end it.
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


def test_a_changed_program_is_checked_only_when_the_board_starts_again(paths, program, store, clock):
    """This is why the words for the owner end with board down and board up."""
    program("echo codex-cli 0.170.0\n")
    runtime = PickupRuntime(store, paths, lambda: None)
    assert runtime.start() and runtime.codex_reason == "codex_too_old"
    program("echo codex-cli 0.172.0\n")
    clock.advance(3_600)
    assert runtime._scheduler.tick() and runtime.codex_reason == "codex_too_old"
    assert runtime.stop()
    again = PickupRuntime(store, paths, lambda: None)
    try:
        assert again.start() and (again.wake_available, again.codex_reason) == (True, None)
    finally:
        assert again.stop()


REASONS = {
    "not_set_up": "codex_not_set_up", "not_allowed": "codex_not_allowed", "unsupported": "codex_too_old",
    "unavailable": "codex_no_version", "no_answer": "codex_no_answer", "supported": None,
}


@pytest.mark.parametrize(("status", "reason"), REASONS.items())
def test_the_runtime_names_the_reason(started, clock, status, reason):
    assert started(Answers(clock, status)).codex_reason == reason


@pytest.fixture
def board(request, monkeypatch):
    """A served board whose check gives the answer of this test."""
    status = getattr(request, "param", "no_answer")
    monkeypatch.setattr(codex_check, "probe_codex_version", lambda *_args, **_options: status)
    return request.getfixturevalue("http_board")


@pytest.mark.parametrize(("board", "reason"), [pair for pair in REASONS.items() if pair[1]], indirect=["board"])
def test_wake_show_names_the_reason_for_an_approved_codex_window(board, reason):
    with closing(sqlite3.connect(board.database)) as db, db:
        db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES(1,?)", (CHANNEL,))
    board.ok("POST", "/wake/enable", as_agent=BUILDER, body={"codex_thread": _THREAD})
    waiting = board.ok("GET", "/wake", as_agent=BUILDER)
    assert (waiting["wake"], waiting.get("unavailable_reason")) == ("pending", None)
    board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})
    shown = board.ok("GET", "/wake", as_agent=BUILDER)
    assert (shown["wake"], shown["unavailable_reason"]) == ("unavailable", reason)
    assert f" | {_UNAVAILABLE_WAKE[reason]}" in wake_text("show", shown)


@pytest.mark.parametrize("reason", [reason for reason in REASONS.values() if reason])
def test_each_reason_has_plain_words_without_a_path(reason):
    words = _UNAVAILABLE_WAKE[reason]
    assert "/" not in words and "_" not in words and words.endswith(".")
    assert ("again by itself" in words) is (reason == "codex_no_answer")
    assert ("Ask your owner to " in words) is (reason != "codex_no_answer")
    told = codex_wake_off(reason)
    assert "owner" not in told and told.startswith("Codex wake is ")
    # Only a start makes the board check a program again that it has refused.
    assert ("then run board down and board up." in told) is (reason not in ("codex_no_answer", "codex_not_set_up"))


@pytest.mark.parametrize("reason", CODEX_OFF)
def test_the_guide_has_the_same_words(reason):
    guide = (Path(__file__).resolve().parents[1] / "docs/guide.md").read_text()
    off = CODEX_OFF[reason]
    row = next(line for line in guide.splitlines() if line.startswith(f"| {off.wrong} |"))
    assert reason == "codex_not_set_up" or off.todo in row.replace("`", "")


def test_the_words_name_the_version_that_the_check_asks_for():
    assert f"{'.'.join(map(str, _MIN_VERSION))} or later" in _UNAVAILABLE_WAKE["codex_too_old"]


@pytest.mark.parametrize(("board", "told"), [
    ("no_answer", "codex_no_answer"), ("not_allowed", "codex_not_allowed"), ("unsupported", "codex_too_old"),
    ("unavailable", "codex_no_version"), ("not_set_up", None), ("supported", None),
], indirect=["board"])
def test_opening_tells_the_owner_only_about_a_wake_that_is_set_up_and_off(board, told):
    reply = board.call("POST", "/owner/open", headers={"Authorization": f"Owner {board.tokens[OWNER]}"}, unix=True)
    assert reply.status == 200
    assert reply.data.get("codex_wake") == told
    assert ("codex_wake" in reply.data) is (told is not None)


@pytest.mark.parametrize("reason", [None, "codex_no_answer", "codex_not_allowed", "codex_newer", "channel_disconnected", 7])
@pytest.mark.parametrize("as_json", [False, True])
def test_board_up_prints_one_line_about_codex(monkeypatch, capsys, reason, as_json):
    opened = {"origin": "http://127.0.0.1:7401", "code": "c" * 32, "attachment_quota_bytes": 1_000_000_000}
    if reason is not None:
        opened["codex_wake"] = reason
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(cli_lifecycle, "_ensure_listener", lambda *_: None)
    monkeypatch.setattr(cli_owner, "owner_operation", lambda *_: dict(opened))
    monkeypatch.setattr(cli_owner.subprocess, "run", lambda *_args, **_options: None)
    monkeypatch.setattr(sys, "argv", ["board", *(["--json"] if as_json else []), "up"])
    assert cli.main() == 0
    out = capsys.readouterr().out
    known = reason in REASONS.values() and reason is not None
    if as_json:
        assert json.loads(out) == {"opened": True, "attachment_quota_bytes": 1_000_000_000, **({"codex_wake": reason} if known else {})}
        return
    lines = ["Opened the board.", "Attachment quota: 1.0 GB"]
    assert out.splitlines() == ([*lines, codex_wake_off(reason)] if known else lines)
