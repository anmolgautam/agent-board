"""Slot commands through the authenticated Unix routes on a disposable board."""

from __future__ import annotations

from contextlib import closing, suppress
from pathlib import Path
from time import monotonic
from typing import Any, Protocol
import json
import sqlite3
import sys
import subprocess

import pytest
from _pytest.capture import CaptureResult

from agent_board import cli, cli_lifecycle
from agent_board.paths import Paths
from agent_board.client import Client
from agent_board.clock import FakeClock
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import Response, http_board  # noqa: F401
from waits import MUST_HAPPEN


class HttpBoard(Protocol):
    database: Path
    clock: FakeClock
    tokens: dict[str, str]

    def ok(self, method: str, path: str, **kwargs: object) -> dict[str, Any]: ...
    def call(self, method: str, path: str, **kwargs: object) -> Response: ...


class Command(Protocol):
    def __call__(self, actor: str | None, *args: str) -> tuple[int, CaptureResult[str]]: ...


@pytest.fixture
def run(http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Command:
    def command(actor: str | None, *args: str) -> tuple[int, CaptureResult[str]]:
        identity = ["--as", http_board.tokens[actor].partition(".")[0]] if actor else []
        monkeypatch.setattr(sys, "argv", ["board", *identity, "slot", *args])
        code = cli.main()
        return code, capsys.readouterr()
    return command


def test_cli_take_who_release_and_nonblocking_miss(run: Command) -> None:
    code, output = run(BUILDER, "take", "suite", "--ttl", "15", "--json")
    assert code == 0 and json.loads(output.out)["expires_at"] == 115
    code, output = run(REVIEWER, "take", "suite", "--wait", "0", "--json")
    assert code == 1 and json.loads(output.out)["status"] == "timeout"
    code, output = run(REVIEWER, "who", "--limit", "10")
    assert code == 0 and all(text in output.out for text in ("suite", BUILDER, "held"))
    code, output = run(REVIEWER, "release", "suite")
    assert code == 3 and "not_allowed" in output.err
    assert run(BUILDER, "release", "suite")[0] == 0
    assert json.loads(run(REVIEWER, "who", "--json")[1].out)["slots"] == []


def test_cli_wait_returns_only_after_grant(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board import cli_slots
    assert run(BUILDER, "take", "suite")[0] == 0
    def unlock(_: float) -> None:
        http_board.ok("POST", "/slots/release", as_agent=BUILDER, body={"name": "suite"})
    monkeypatch.setattr(cli_slots, "sleep", unlock)
    code, output = run(REVIEWER, "take", "suite", "--wait", "10", "--json")
    assert code == 0 and json.loads(output.out)["agent"] == REVIEWER
    assert json.loads(output.out)["status"] == "held"


def test_cli_host_force_checks_terminal_then_credential(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(BUILDER, "take", "suite")[0] == 0
    assert run(COORDINATOR, "release", "suite", "--force")[0] == 3
    Paths().save_owner_token(http_board.tokens[OWNER])
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    assert run(None, "release", "suite", "--force")[0] == 0


def test_routes_reject_spoofed_host_and_private_text(http_board: HttpBoard, caplog: pytest.LogCaptureFixture) -> None:
    private = "private-request sentinel!"
    for method, path, actor, payload, error in (
        ("POST", "/slots/take", BUILDER, {"name": private}, "invalid_input"),
        ("POST", "/slots/take", BUILDER, {"name": "suite", "actor": OWNER}, "invalid_input"),
        ("POST", "/slots/take", BUILDER, {"name": "suite", "ttl": True}, "invalid_input"),
        ("POST", "/slots/release", REVIEWER, {"name": "suite", "force": True}, "invalid_input"),
        ("POST", "/slots/force-release", REVIEWER, {"name": "suite"}, "unauthorized"),
        ("GET", "/slots/who", None, None, "unauthorized"),
    ):
        reply = http_board.call(method, path, as_agent=actor, unix=True, body=payload)
        assert reply.data.get("error") == error
        assert private not in json.dumps(reply.data)
    assert private not in caplog.text
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT count(*) FROM events WHERE data LIKE ?", (f"%{private}%",)).fetchone() == (0,)


def test_short_wait_can_observe_release_before_deadline(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board import cli_slots
    assert run(BUILDER, "take", "suite")[0] == 0
    # Patch only the wait loop's monotonic clock. The real HTTP client keeps its own deadlines.
    tick = [monotonic()]
    def release_then_wait(seconds: float) -> None:
        http_board.ok("POST", "/slots/release", as_agent=BUILDER, body={"name": "suite"})
        tick[0] += seconds
    monkeypatch.setattr(cli_slots, "monotonic", lambda: tick[0])
    monkeypatch.setattr(cli_slots, "sleep", release_then_wait)
    code, output = run(REVIEWER, "take", "suite", "--wait", "1", "--json")
    assert code == 0 and json.loads(output.out)["status"] == "held"


def test_hostile_wait_is_refused_without_arithmetic_overflow(run: Command) -> None:
    code, output = run(BUILDER, "take", "suite", "--wait", "9" * 400)
    assert code == 3 and "invalid_input" in output.err and "999999" not in output.err


def test_malformed_grant_cannot_report_success_or_crash(run: Command, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Client, "request", lambda *_args, **_fields: {"status": "held"})
    code, output = run(BUILDER, "take", "suite")
    assert code == 3 and "invalid_response" in output.err


def test_full_queue_reports_contention_without_admitting_another_ticket(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOARD_SLOT_QUEUE_LIMIT", "1")
    run: Command = request.getfixturevalue("run")
    http_board: HttpBoard = request.getfixturevalue("http_board")
    assert run(BUILDER, "take", "suite")[0] == 0
    queued = http_board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite"})
    assert queued["status"] == "waiting"
    code, output = run(COORDINATOR, "take", "suite", "--wait", "1")
    assert code == 3 and "slot_full" in output.err and "slot who" in output.err
    assert len(http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]) == 2


def test_host_terminal_who_sees_other_channel(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board.store import Store
    from agent_board import store_slots
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        guest = store.join("guest-probe", "codex", channels=["other-channel"]).name
        store_slots.take(store, guest, "foreign")
    Paths().save_owner_token(http_board.tokens[OWNER])
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    assert json.loads(run(BUILDER, "who", "--json")[1].out)["slots"] == []
    code, out = run(None, "who", "--json")
    assert code == 0 and json.loads(out.out)["slots"][0]["name"] == "foreign"


@pytest.mark.parametrize("interruption", ["deadline", "keyboard", "term"])
def test_waiter_withdraws_on_every_interruption(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch, interruption: str) -> None:
    import signal
    from agent_board import cli_slots
    assert run(BUILDER, "take", "suite")[0] == 0
    tick = [monotonic()]
    def interrupt(_: float) -> None:
        if interruption == "keyboard":
            raise KeyboardInterrupt
        if interruption == "term":
            # Baseline has no handler. Never deliver a default SIGTERM to the test worker.
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler)
            handler(signal.SIGTERM, None)
        tick[0] += 60
    monkeypatch.setattr(cli_slots, "sleep", interrupt)
    monkeypatch.setattr(cli_slots, "monotonic", lambda: tick[0])
    assert run(REVIEWER, "take", "suite", "--wait", "10")[0] == {"term": 143, "keyboard": 130, "deadline": 1}[interruption]
    assert [row["agent"] for row in http_board.ok("GET", "/slots/who", as_agent=BUILDER)["slots"]] == [BUILDER]


def test_nonhead_cli_waits_longer(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board import cli_slots
    run(BUILDER, "take", "suite")
    http_board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite"})
    delays: list[float] = []
    def stop(seconds: float) -> None:
        delays.append(seconds)
        raise KeyboardInterrupt
    monkeypatch.setattr(cli_slots, "sleep", stop)
    assert run(COORDINATOR, "take", "suite")[0] == 130
    assert 1 < delays[0] <= 5


@pytest.mark.parametrize(("argv", "expected"), [([sys.executable, "-c", "raise SystemExit(37)"], 37), (["/missing-t138-command"], 127)])
def test_slot_run_preserves_child_exit_releases_after_spawn_failure(run: Command, http_board: HttpBoard, argv: list[str], expected: int) -> None:
    assert run(BUILDER, "run", "suite", "--", *argv)[0] == expected
    assert http_board.ok("GET", "/slots/who", as_agent=BUILDER)["slots"] == []


@pytest.mark.parametrize(("sent", "observed"), [("SIGINT", 42), ("SIGTERM", 43), ("SIGHUP", 44), ("SIGQUIT", 45)])
def test_os_signal_reaches_child_and_preserves_its_exit(http_board: HttpBoard, tmp_path: Path, sent: str, observed: int) -> None:
    import os
    import selectors
    import signal
    caller = http_board.tokens[BUILDER].partition(".")[0]
    program = """import os,signal,sys
signal.alarm(10)
signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
signal.signal(signal.SIGTERM, lambda *_: sys.exit(43))
signal.signal(signal.SIGHUP, lambda *_: sys.exit(44))
signal.signal(signal.SIGQUIT, lambda *_: sys.exit(45))
print(os.getpid(), flush=True)
signal.pause()
"""
    with subprocess.Popen([sys.executable, "-m", "agent_board.cli", "--as", caller, "slot", "run",
                           "suite", "--", sys.executable, "-c", program], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as parent:
        child_pid = None
        try:
            with selectors.DefaultSelector() as ready:
                assert parent.stdout is not None
                ready.register(parent.stdout, selectors.EVENT_READ)
                assert ready.select(MUST_HAPPEN)
                child_pid = int(parent.stdout.readline())
            os.kill(parent.pid, getattr(signal, sent))
            assert parent.wait(timeout=8) == observed
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)
        finally:
            if parent.poll() is None:
                parent.kill()
            if child_pid is not None:
                with suppress(ProcessLookupError):
                    os.kill(child_pid, signal.SIGKILL)
    assert http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"] == []


def test_slot_run_waits_then_renews_past_original_ttl_and_preserves_argv(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import os
    from agent_board import cli_slots
    fifo = tmp_path / "finish"
    os.mkfifo(fifo)
    program = """import os, selectors, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NONBLOCK)
with selectors.DefaultSelector() as ready:
    ready.register(fd, selectors.EVENT_READ)
    assert ready.select(8)
assert os.read(fd, 1) == b'x'
assert sys.argv[2:] == ['--', '--ttl', 'from child']
sys.exit(28)
"""
    assert run(REVIEWER, "take", "suite")[0] == 0
    def release_holder(_: float) -> None:
        http_board.ok("POST", "/slots/release", as_agent=REVIEWER, body={"name": "suite"})
    monkeypatch.setattr(cli_slots, "sleep", release_holder)
    real_request = Client.request
    renewals: list[object] = []
    def recording(client: Client, method: str, route: str, **kwargs: Any) -> dict[str, object]:
        if route == "/slots/renew":
            http_board.clock.advance(0.4)
            contender = http_board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite", "wait": 0})
            assert contender["status"] == "timeout"
        reply = real_request(client, method, route, **kwargs)
        if route == "/slots/renew":
            renewals.append(reply["expires_at"])
            if len(renewals) == 5:
                os.write(writer, b"x")
        return reply
    monkeypatch.setattr(Client, "request", recording)
    writer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    try:
        code, _ = run(BUILDER, "run", "suite", "--ttl", "1", "--", sys.executable, "-c", program, str(fifo), "--", "--ttl", "from child")
    finally:
        os.close(writer)
    assert code == 28 and len(renewals) >= 5
    assert http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"] == []


def test_run_lease_loss_stops_child_before_cleanup_and_spares_successor(
    run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    import os
    import signal
    real_request = Client.request
    started = tmp_path / "job-pid"
    program = """import os,pathlib,signal,sys
signal.alarm(10)
target = pathlib.Path(sys.argv[1])
temp = target.with_suffix(".tmp")
temp.write_text(str(os.getpid()))
temp.replace(target)
signal.pause()
"""

    def replace_holder(client: Client, method: str, path: str, **kwargs: Any) -> dict[str, object]:
        if path == "/slots/renew" and started.exists():
            http_board.ok("POST", "/slots/release", as_agent=BUILDER, body={"name": "suite"})
            http_board.ok("POST", "/slots/take", as_agent=BUILDER, body={"name": "suite"})
        if path == "/slots/withdraw":
            with pytest.raises(ProcessLookupError):
                os.kill(int(started.read_text()), 0)
        return real_request(client, method, path, **kwargs)

    monkeypatch.setattr(Client, "request", replace_holder)
    code, output = run(BUILDER, "run", "--ttl", "1", "suite", "--", sys.executable, "-c", program, str(started))
    assert code == 128 + signal.SIGKILL and "slot_lost" in output.err
    successor, = http_board.ok("GET", "/slots/who", as_agent=BUILDER)["slots"]
    assert successor["agent"] == BUILDER and successor["status"] == "held"


@pytest.mark.parametrize("whole_group", [False, True], ids=["wrapper", "wrapper-group"])
def test_killed_wrapper_stops_job_tree_before_lease_expiry(http_board: HttpBoard, whole_group: bool) -> None:
    import os
    import selectors
    import signal

    caller = http_board.tokens[BUILDER].partition(".")[0]
    job = """import os,signal,subprocess,sys
child = subprocess.Popen([sys.executable, "-c", "import signal; signal.alarm(15); signal.pause()"])
print(os.getpid(), os.getpgrp(), flush=True)
signal.alarm(15)
signal.pause()
"""
    with subprocess.Popen([sys.executable, "-m", "agent_board.cli", "--as", caller, "slot", "run",
                           "suite", "--ttl", "20", "--", sys.executable, "-c", job],
                          start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as wrapper:
        pgid = None
        try:
            with selectors.DefaultSelector() as ready:
                assert wrapper.stdout is not None
                ready.register(wrapper.stdout, selectors.EVENT_READ)
                assert ready.select(MUST_HAPPEN)
                pid, pgid = map(int, wrapper.stdout.readline().split())
                assert pgid != os.getpgrp()
                (os.killpg if whole_group else os.kill)(wrapper.pid, signal.SIGKILL)
                assert wrapper.wait(timeout=3) == -signal.SIGKILL
                # Both the job and its subprocess retain stdout until they terminate.
                assert ready.select(7), "job tree outlived supervisor cleanup"
                assert os.read(wrapper.stdout.fileno(), 1) == b""
                # EOF can precede completion of the supervisor's waitpid.
                from time import sleep
                end = monotonic() + 2
                while monotonic() < end:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("job leader was not reaped")
            assert http_board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite", "wait": 0})["status"] == "timeout"
        finally:
            if pgid is not None:
                with suppress(ProcessLookupError):
                    os.killpg(pgid, signal.SIGKILL)
            if wrapper.poll() is None:
                wrapper.kill()


def test_unconfirmed_reap_keeps_ticket(run: Command, http_board: HttpBoard, monkeypatch: pytest.MonkeyPatch) -> None:
    original_wait = subprocess.Popen.wait

    def timeout_cleanup(proc: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        if timeout is not None and timeout >= 5:
            raise subprocess.TimeoutExpired("test job", timeout)
        return original_wait(proc, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", timeout_cleanup)
    code, output = run(BUILDER, "run", "suite", "--", sys.executable, "-c", "pass")
    assert code == 3 and "slot_reap_failed" in output.err
    holder, = http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]
    assert holder["agent"] == BUILDER and holder["status"] == "held"


def test_supervisor_reap_timeout_sends_no_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import ExitStack
    import os
    from agent_board import slot_supervisor

    original_wait = subprocess.Popen.wait

    def unconfirmed(proc: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        code = original_wait(proc, timeout=timeout)
        if timeout == slot_supervisor.REAP_SECONDS:
            raise subprocess.TimeoutExpired("test job", timeout)
        return code

    monkeypatch.setattr(subprocess.Popen, "wait", unconfirmed)
    with ExitStack() as fds:
        control, keepalive = os.pipe()
        receipt, result = os.pipe()
        for fd in (control, keepalive, receipt, result):
            fds.callback(os.close, fd)
        monkeypatch.setattr(sys, "argv", ["supervisor", str(control), str(result), sys.executable, "-c", "pass"])
        assert slot_supervisor.main() != 0
        os.set_blocking(receipt, False)
        with pytest.raises(BlockingIOError):
            os.read(receipt, 1)


def test_supervisor_exit_without_receipt_keeps_ticket(
    run: Command, http_board: HttpBoard, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_board import slot_supervisor

    silent_exit = tmp_path / "silent.py"
    silent_exit.write_text("raise SystemExit(0)")
    monkeypatch.setattr(slot_supervisor, "__file__", str(silent_exit))
    code, output = run(BUILDER, "run", "suite", "--", sys.executable, "-c", "pass")
    assert code == 3 and "slot_reap_failed" in output.err
    holder, = http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]
    assert holder["agent"] == BUILDER and holder["status"] == "held"
