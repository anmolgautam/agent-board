from contextlib import closing
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from threading import Thread
import time

import pytest

from agent_board import store
from agent_board.errors import Busy
from agent_board.paths import Paths
from agent_board.server import create_server
from agent_board.store_repo import Repository
from conftest import init_committed_git
from test_cli import CLI, _env


_CHILD_START_SECONDS = 15


@pytest.fixture
def run_session(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    init_committed_git(checkout)
    repository = Repository.inspect(checkout)
    database = tmp_path / "run.db"
    setup = store.Store(database)
    try:
        owner = setup.bootstrap_owner()
        builder = setup.join("builder", "codex", channels=["#test"], repository=repository)
        setup.join("reviewer", "claude", channels=["#test"], repository=repository)
        Paths().save_session(builder)
        setup.coordinator_take("reviewer", "#test")
        task = setup.create_task("reviewer", "#test", "Run a command", builder="builder",
                                 reviewer="reviewer", team="codex").task_id
        claim = setup.claim("builder", task, worktree=checkout)
    finally:
        setup.close()

    # Keep the initial lease long enough for the server and CLI to start.
    # Renewals use the real wall clock and a short interval to exercise the guard.
    monkeypatch.setattr("agent_board.store_claims.LEASE_SECONDS", 0.9)
    with create_server(database, port=0, owner_token=owner) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            cli = CLI(_env(tmp_path, server.origin), {"owner": owner, "builder": f"builder@{builder.handle}.{builder.secret}"}, checkout)
            state = Path(cli.env["BOARD_STATE"]) / "claims" / "builder"
            state.mkdir(parents=True)
            (state / f"{task}.json").write_text(json.dumps({
                "claim_id": claim.id, "worktree": str(checkout.resolve()),
            }))
            yield cli, task, claim, server, database
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_run_renews_through_two_second_command_and_propagates_exit(run_session, monkeypatch):
    cli, task, claim, server, _ = run_session
    renewals = []
    renew = server.store.renew

    def tracked_renew(*args):
        result = renew(*args)
        renewals.append(result)
        return result

    monkeypatch.setattr(server.store, "renew", tracked_renew)
    result = cli.call("builder", "run", task, "--", sys.executable, "-c",
                      "import time; time.sleep(2); raise SystemExit(17)")
    assert result.returncode == 17
    assert len(renewals) >= 4 and all(item.id == claim.id for item in renewals)
    assert renewals[-1].lease_until - renewals[0].lease_until > 0.9


def _start_waiting_child(cli, task, *, ignore_term=False):
    started = cli.worktree / "child-started"
    finished = cli.worktree / "child-finished"
    prepare = "signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else ""
    script = ("import os,pathlib,signal,sys,time; " + prepare +
              "ready = pathlib.Path(sys.argv[1]); temp = ready.with_suffix('.tmp'); "
              "temp.write_text(str(os.getpid())); temp.replace(ready); "
              "time.sleep(20); pathlib.Path(sys.argv[2]).touch()")
    # The CLI runs from the temp worktree and must use the same package as the test server.
    sources = Path(store.__file__).resolve().parents[1]
    env = dict(cli.env, BOARD_AS=cli.tokens["builder"].partition(".")[0], PYTHONPATH=str(sources))
    process = subprocess.Popen([sys.executable, "-m", "agent_board.cli", "run", task, "--", sys.executable, "-c",
                                script, str(started), str(finished)], cwd=cli.worktree, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + _CHILD_START_SECONDS
    while not started.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    if not started.exists():
        stdout, stderr = _finish(process, started)
        cli.check_output(subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr))
        pytest.fail(
            f"board run did not start the child within {_CHILD_START_SECONDS} seconds "
            f"(CLI exit code {process.returncode}); stderr: {stderr.strip() or '(empty)'}",
            pytrace=False,
        )
    return process, started, finished


def _assert_dead(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def _finish(process, started):
    if process.poll() is None:
        # Let the CLI reap its guarded child even if the child has not written its PID.
        process.terminate()
        try:
            return process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
    if started.exists():
        try:
            os.killpg(int(started.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass
    return process.communicate(timeout=6)


def test_run_stops_child_if_renewal_reports_lost_claim(run_session):
    cli, task, _, _, database = run_session
    process, started, finished = _start_waiting_child(cli, task)
    try:
        pid = int(started.read_text())
        # Expire the live lease from an independent database connection.
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE claims SET lease_until = 0")
        assert process.wait(timeout=3) == 1
        _assert_dead(pid)
        stdout, stderr = process.communicate(timeout=1)
        assert stderr.startswith("claim_lost")
        assert not finished.exists()
        assert cli.tokens["builder"] not in stdout + stderr
    finally:
        _finish(process, started)


def test_run_interrupt_stops_child_and_returns_130(run_session):
    cli, task, _, _, _ = run_session
    process, started, finished = _start_waiting_child(cli, task)
    try:
        os.kill(process.pid, signal.SIGINT)
        stdout, stderr = process.communicate(timeout=3)
        assert process.returncode == 130
        assert not finished.exists()
        assert cli.tokens["builder"] not in stdout + stderr
    finally:
        _finish(process, started)


def test_run_reports_already_lost_claim_without_starting_child(run_session):
    cli, task, _, _, database = run_session
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE claims SET lease_until = 0")

    result = cli.call("builder", "run", task, "--", sys.executable, "-c", "print('started')")
    assert result.returncode == 1 and result.stderr.startswith("claim_lost")
    assert not result.stdout


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_run_stops_and_reaps_child_after_process_signal(run_session, sig):
    cli, task, _, _, _ = run_session
    cli.env.pop("PYTHONPATH", None)
    process, started, _ = _start_waiting_child(cli, task)
    try:
        pid = int(started.read_text())
        process.send_signal(sig)
        status = process.wait(timeout=7)
        _assert_dead(pid)
        assert status == 128 + sig
        stdout, stderr = process.communicate(timeout=1)
        assert cli.tokens["builder"] not in stdout + stderr
    finally:
        _finish(process, started)


def test_run_retries_transient_renewal_busy(run_session, monkeypatch):
    cli, task, _, server, _ = run_session
    renew = server.store.renew
    calls = 0

    def flaky(*args):
        nonlocal calls
        calls += 1
        if calls in (2, 3):
            raise Busy()
        return renew(*args)

    monkeypatch.setattr(server.store, "renew", flaky)
    result = cli.call("builder", "run", task, "--", sys.executable, "-c",
                      "import time; time.sleep(1.3); raise SystemExit(17)")
    assert result.returncode == 17 and not result.stderr
    assert calls > 3


def test_run_stops_at_last_confirmed_lease_if_renewal_stays_busy(run_session, monkeypatch):
    cli, task, _, server, _ = run_session
    renew = server.store.renew
    attempts = []

    def stays_busy(*args):
        attempts.append(time.monotonic())
        if len(attempts) > 1:
            raise Busy()
        return renew(*args)

    monkeypatch.setattr(server.store, "renew", stays_busy)
    process, started, _ = _start_waiting_child(cli, task)
    try:
        pid = int(started.read_text())
        stdout, stderr = process.communicate(timeout=3)
        assert process.returncode == 1 and stderr.startswith("claim_lost")
        assert "lease expired" in stderr
        assert len(attempts) >= 4
        assert time.monotonic() - attempts[0] >= 0.8
        _assert_dead(pid)
        assert cli.tokens["builder"] not in stdout + stderr
    finally:
        _finish(process, started)


def test_run_gives_term_ignoring_child_five_seconds_before_kill(run_session):
    cli, task, _, _, database = run_session
    process, started, _ = _start_waiting_child(cli, task, ignore_term=True)
    try:
        pid = int(started.read_text())
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE claims SET lease_until = 0")
        before = time.monotonic()
        stdout, stderr = process.communicate(timeout=8)
        assert time.monotonic() - before >= 4.8
        assert process.returncode == 1 and stderr.startswith("claim_lost")
        _assert_dead(pid)
        assert cli.tokens["builder"] not in stdout + stderr
    finally:
        _finish(process, started)


def test_run_child_exit_one_has_no_claim_lost_diagnostic(run_session):
    cli, task, _, _, _ = run_session
    result = cli.call("builder", "run", task, "--", sys.executable, "-c",
                      "raise SystemExit('test failed')")
    assert result.returncode == 1 and result.stderr == "test failed\n"
