"""A listener outlives a stopped board: it keeps trying, then goes on without losing or repeating an entry."""

from contextlib import closing
from itertools import pairwise
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from time import monotonic, sleep

import pytest

from agent_board import cli, cli_wait
from agent_board.client import Unreachable
from agent_board.clock import FakeClock
from agent_board.errors import Busy, SandboxDenied, SessionReplaced
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_identity import Session

CHANNEL = "#restart"
LEAD, WORKER = "desk", "worker"
PAGE = {"entries": [{"id": "e-9", "task_id": "T1", "subject": "T1", "type": "post", "author": LEAD,
                     "data": {"text": "@worker go on"}, "delivery": "action"}]}


@pytest.fixture
def outage(monkeypatch, capsys):
    """Run the CLI against a scripted board on a controlled clock. The board is away in ``[down, back)``."""
    clock = FakeClock()
    monkeypatch.setattr(cli_wait, "monotonic", clock.now)
    monkeypatch.setattr(cli_wait, "sleep", clock.advance)
    monkeypatch.setattr(cli.Paths, "read_session", lambda *args: Session(WORKER, "abc", "unused"))

    def run(args, *, down, back, error=None, closing_reply=None, page=PAGE, ran_here=True):
        lock = Paths().state / ".socket.lock"
        if ran_here:
            lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock.touch(mode=0o600)
        start = clock.now()
        calls, tries = [], []

        def request(client, method, path, *, deadline=None, **fields):
            if (method, path) == ("GET", "/wake"):
                return {}
            now = clock.now() - start
            if down <= now < back:
                tries.append(now)
                raise error or Unreachable(socket_absent=True)
            calls.append(fields)
            if now >= back:
                return json.loads(json.dumps(page))
            end = now + fields["timeout"]
            clock.advance(min(end, down) - now)
            if end >= down and closing_reply is not None:
                return dict(closing_reply)
            return {"timeout": True}

        monkeypatch.setattr(cli.Client, "request", request)
        monkeypatch.setattr(sys, "argv", ["board", "--as", f"{WORKER}@abc", *args])
        status = cli.main()
        return status, capsys.readouterr(), calls, tries, clock.now() - start

    return run


@pytest.mark.parametrize("command", ["listen", "wait"])
@pytest.mark.parametrize("minutes", [3, 20])
def test_a_long_stop_does_not_end_the_listener(outage, command, minutes):
    status, output, _, tries, elapsed = outage([command, "--timeout", "60m"], down=45, back=45 + minutes * 60)
    assert status == 0 and "e-9 action" in output.out
    assert output.err.count("\n") == 1 and "waiting for the board" in output.err
    assert elapsed < 45 + minutes * 60 + 6, "it comes back soon after the board does"
    pauses = [after - before for before, after in pairwise(tries)]
    assert pauses[0] < 1 and max(pauses) <= 5 and len(tries) < minutes * 60


def test_a_listener_started_during_the_stop_waits_too(outage):
    status, output, _, _, _ = outage(["listen", "--timeout", "10m"], down=0, back=180)
    assert status == 0 and "e-9 action" in output.out


@pytest.mark.parametrize("args", [["listen", "--timeout", "2m"], ["--json", "listen", "--timeout", "2m"]])
def test_the_time_limit_still_ends_it(outage, args):
    status, output, _, _, elapsed = outage(args, down=30, back=10_000)
    assert status == 1 and elapsed == pytest.approx(120)
    if args[0] == "--json":
        assert json.loads(output.out) == {"timeout": True, "board_away": True}
        assert json.loads(output.err)["code"] == "board_away"
    else:
        assert output.out.startswith("timeout") and "board is still away" in output.out and "again" in output.out


def test_a_board_that_never_ran_here_fails_at_once(outage):
    status, output, _, tries, elapsed = outage(["listen", "--timeout", "10m"], down=0, back=60, ran_here=False)
    assert status == 3 and output.err.startswith("unreachable") and len(tries) == 1 and elapsed == 0


def test_a_plain_read_does_not_wait_for_the_board(outage):
    status, output, _, tries, elapsed = outage(["wait", "--timeout", "0"], down=0, back=60)
    assert status == 3 and output.err.startswith("unreachable") and len(tries) == 1 and elapsed == 0


def test_a_cut_or_overloaded_request_is_tried_again(outage):
    status, output, _, _, _ = outage(["listen", "--timeout", "10m"], down=30, back=40, error=Busy(ambiguous_write=True))
    assert status == 0 and "e-9 action" in output.out


@pytest.mark.parametrize("error", [SessionReplaced(), SandboxDenied()])
def test_a_refusal_still_ends_it_at_once(outage, error):
    status, output, _, tries, _ = outage(["listen", "--timeout", "10m"], down=30, back=600, error=error)
    assert status == 3 and error.code in output.err and len(tries) == 1


def test_what_was_already_shown_is_reported_to_the_new_service(outage):
    """The history of shown actions ends with the old service, so its last reply hands it over."""
    goodbye = {"timeout": True, "backlog": 1, "closing": True, "shown": ["e-4"]}
    status, output, calls, tries, _ = outage(["listen", "--timeout", "10m"], down=10, back=20, closing_reply=goodbye)
    assert status == 0 and "e-9 action" in output.out
    assert "seen" not in calls[0] and calls[-1]["seen"] == ["e-4"]
    assert tries[0] < 11, "a closing service does not hold the poll to its end"


def test_a_builder_notice_is_dropped_once_only(outage):
    from agent_board.wait_outage import Outage

    state = Outage(Paths())
    assert state.closing({"timeout": True, "closing": True, "shown_builders": ["a-builder", "b-builder"]})
    mixed = {"entries": [], "roster": {"builders": ["a-builder", "c-builder"], "more": 0}}
    assert not state.closing(mixed) and not state.only_old_notices(mixed) and mixed["roster"]["builders"] == ["c-builder"]
    old = {"entries": [], "roster": {"builders": ["b-builder"], "more": 0}}
    assert state.only_old_notices(old)
    again = {"entries": [], "roster": {"builders": ["b-builder"], "more": 0}}
    assert not state.only_old_notices(again)
    state.closing({"timeout": True, "closing": True, "shown_builders": ["d-builder"]})
    state.closing({"timeout": True})
    assert not state.only_old_notices({"entries": [], "roster": {"builders": ["d-builder"], "more": 0}})


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _Service:
    """The real service in its own process, on the folders of this test."""

    def __init__(self, log):
        self.port, self.log, self.proc = _free_port(), log, None

    def start(self):
        with self.log.open("ab") as log:
            self.proc = subprocess.Popen([sys.executable, "-m", "agent_board.cli", "serve", "--port", str(self.port)],
                                         env={**os.environ, "HOME": str(self.log.parent)}, stdout=log, stderr=log)
        end = monotonic() + 20
        while not Paths().socket.exists():
            assert self.proc.poll() is None and monotonic() < end, self.log.read_text()
            sleep(0.05)

    def stop(self, sig=signal.SIGTERM):
        self.proc.send_signal(sig)
        self.proc.wait(timeout=20)

    def kill(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)


@pytest.fixture
def service(tmp_path):
    board = _Service(tmp_path / "serve.log")
    board.start()
    try:
        yield board
    finally:
        board.kill()


def _listen(session, *args):
    return subprocess.Popen([sys.executable, "-m", "agent_board.cli", "--json", "listen", *args],
                            env={**os.environ, "BOARD_AS": f"{session.name}@{session.handle}"},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _entries(proc, timeout):
    out, err = proc.communicate(timeout=timeout)
    assert proc.returncode == 0, err
    return [entry["id"] for entry in json.loads(out)["entries"]], json.loads(out)


@pytest.fixture
def listener(service):
    with closing(Store(Path(Paths().db))) as store:
        lead = store.join(LEAD, "claude", channels=[CHANNEL])
        Paths().save_session(lead)
        store.coordinator_take(LEAD, CHANNEL)
        session = store.join(WORKER, "codex", channels=[CHANNEL], team="claude")
        Paths().save_session(session)
        yield store, session, lead


@pytest.mark.parametrize("mode", [(), ("--directed",)])
def test_a_real_ten_second_stop_loses_and_repeats_nothing(service, listener, mode):
    store, session, _ = listener
    first = store.create_task(LEAD, CHANNEL, "first", builder=WORKER)
    assert _entries(_listen(session, "--timeout", "1m", *mode), 20)[0] == [first.id]
    parked = _listen(session, "--timeout", "10m", *mode)
    try:
        sleep(1.5)
        service.stop()
        stopped = monotonic()
        missed = store.post(LEAD, first.task_id, f"@{WORKER} written during the stop")
        sleep(10 - (monotonic() - stopped))
        assert parked.poll() is None
        service.start()
        shown, _ = _entries(parked, 20)
        assert shown == [missed.id], "the shown action is not repeated and the missed one is not lost"
    finally:
        parked.kill()
        parked.wait(timeout=5)


def test_a_lead_is_not_told_twice_that_a_builder_joined(service, listener):
    store, _, lead = listener
    store.join("early-builder-1", "codex", channels=[CHANNEL], team="claude")
    _, page = _entries(_listen(lead, "--timeout", "1m"), 20)
    assert page["roster"]["builders"] == ["early-builder-1"]
    parked = _listen(lead, "--timeout", "10m")
    try:
        sleep(1.5)
        service.stop()
        service.start()
        sleep(7)
        assert parked.poll() is None, "the old notice came back after the restart"
        store.join("late-builder-2", "codex", channels=[CHANNEL], team="claude")
        _, page = _entries(parked, 20)
        assert page["roster"]["builders"] == ["late-builder-2"]
    finally:
        parked.kill()
        parked.wait(timeout=5)
