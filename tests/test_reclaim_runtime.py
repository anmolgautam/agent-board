import re
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_board import cli, cli_run
from agent_board.errors import Busy


class FakeRun:
    def __init__(self):
        self.now = 0.0
        self.child_exit = 15000.0
        self.busy_from = float("inf")
        self.returncode = None
        self.started = []
        self.renewals = []
        self.stopped = []

    def check_claim(self, task, *, action):
        assert (task, action) == ("T1", "renew")
        return {"id": "c-1", "lease_until": self.now + 1000.0}

    def task_request(self, method, task, action, *, claim_id, deadline):
        assert (method, task, action, claim_id) == ("POST", "T1", "renew", "c-1")
        self.renewals.append((self.now, deadline))
        if self.now >= self.busy_from:
            raise Busy()
        return {"lease_until": self.now + 1000.0}

    def spawn(self, argv, *, start_new_session):
        assert start_new_session
        self.started.append(list(argv))
        return self

    def wait(self, *, timeout):
        if self.now + timeout >= self.child_exit:
            self.now = self.child_exit
            self.returncode = 0
            return 0
        self.now += timeout
        raise subprocess.TimeoutExpired("fake-child", timeout)

    def stop(self, child, sig):
        assert child is self
        self.stopped.append((self.now, sig))
        self.returncode = -sig


@pytest.fixture
def runtime(monkeypatch):
    harness = FakeRun()
    for name in ("BOARD_AS", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT"):
        monkeypatch.delenv(name, raising=False)
    proof = SimpleNamespace(name="builder", secret="synthetic-session-proof")
    paths = SimpleNamespace(socket=None, read_session=lambda selected: proof)
    monkeypatch.setattr(cli, "Paths", lambda: paths)
    monkeypatch.setattr(cli, "Client", lambda *_: None)
    monkeypatch.setattr(cli, "_Session", lambda *_: harness)
    monkeypatch.setattr(cli_run, "monotonic", lambda: harness.now)
    monkeypatch.setattr(cli_run, "time", lambda: harness.now)
    monkeypatch.setattr(cli_run.subprocess, "Popen", harness.spawn)
    monkeypatch.setattr(cli_run, "_stop_child", harness.stop)

    def run(*options, child_args=()):
        monkeypatch.setattr(sys, "argv", [
            "board", "--as", "builder@0123456789ab", "run", *options,
            "T1", "--", "fake-child", *child_args,
        ])
        return cli.main()

    return harness, run


def test_default_runtime_stops_child_at_one_hour(runtime, capsys):
    harness, run = runtime
    assert run() != 0
    assert harness.started == [["fake-child"]]
    assert harness.stopped == [(3600.0, signal.SIGTERM)]
    assert harness.renewals
    assert all(start < 3600.0 and bound <= 3600.0 for start, bound in harness.renewals)
    assert re.search(r"timed out|timeout|runtime limit", capsys.readouterr().err, re.IGNORECASE)


def test_default_runtime_bounds_busy_renewal_retries(runtime):
    harness, run = runtime
    harness.busy_from = 3200.0
    assert run() != 0
    retries = [(start, bound) for start, bound in harness.renewals if start >= harness.busy_from]
    assert len(retries) >= 2
    assert all(start < 3600.0 and bound <= 3600.0 for start, bound in retries)
    assert harness.stopped == [(3600.0, signal.SIGTERM)]


@pytest.mark.parametrize("seconds", ["15", "14400"])
def test_runtime_override_accepts_shorter_cap_and_four_hour_ceiling(runtime, seconds):
    harness, run = runtime
    assert run("--max-seconds", seconds) != 0
    assert harness.stopped == [(float(seconds), signal.SIGTERM)]


@pytest.mark.parametrize("seconds", ["0", "-1", "inf", "nan", "14401"])
def test_invalid_runtime_override_refuses_to_start_child(runtime, seconds):
    harness, run = runtime
    with pytest.raises(SystemExit) as error:
        run("--max-seconds", seconds)
    assert error.value.code == 2
    assert harness.started == []


def test_runtime_option_is_forwarded_after_command_separator(runtime):
    harness, run = runtime
    harness.child_exit = 1.0
    assert run(child_args=("--max-seconds", "14401")) == 0
    assert harness.started == [["fake-child", "--max-seconds", "14401"]]
    assert harness.stopped == []


def test_reclaim_requires_explicit_selector_even_in_an_eligible_window(monkeypatch, capsys):
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.setattr(sys, "argv", ["board", "task", "reclaim", "T1"])

    def unexpected_resolution(*args, **kwargs):
        pytest.fail("Reclaim must refuse before implicit window resolution")

    monkeypatch.setattr(cli.cli_identity, "resolve_acting", unexpected_resolution)
    assert cli.main() != 0
    assert "--as NAME@HANDLE" in capsys.readouterr().err
