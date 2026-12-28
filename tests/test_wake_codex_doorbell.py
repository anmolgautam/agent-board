"""Check the Codex doorbell adapter with isolated queue fixtures."""

from dataclasses import replace
import errno
import subprocess

import pytest

from agent_board.errors import InvalidInput
from agent_board.wake_codex import DoorbellJob, HandshakeJob, WakeJob, WakeResult, run_wake

_BOUND_THREAD = "13131313-1313-4313-8313-131313131313"
_OTHER_THREAD = "24242424-2424-4242-8242-242424242424"
_NOTICE = "[Agent Board] 3 items waiting."


@pytest.fixture
def doorbell(tmp_path):
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o700)
    config = tmp_path / "codex-path"
    config.write_text(f"{executable}\n")
    config.chmod(0o600)
    return DoorbellJob(3, _BOUND_THREAD, config, tmp_path)


def test_doorbell_sends_only_the_tagged_count_to_the_bound_thread(doorbell):
    inboxes = {_BOUND_THREAD: [], _OTHER_THREAD: []}

    def queue(argv, **options):
        assert argv == [
            str(doorbell.cwd / "codex"), "queue", "--thread", _BOUND_THREAD, "--message", _NOTICE,
        ]
        assert options["cwd"] == doorbell.cwd and options["timeout"] == 2
        assert options["shell"] is False
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        assert options["stdout"] == subprocess.PIPE
        inboxes[argv[3]].append(argv[-1])
        return subprocess.CompletedProcess(argv, 0)

    result = run_wake(doorbell, runner=queue, timeout=2, clock=iter((1.0, 1.25)).__next__)

    assert inboxes == {_BOUND_THREAD: [_NOTICE], _OTHER_THREAD: []}
    assert result == WakeResult("sent", "zero", 0.25)
    assert _BOUND_THREAD not in repr(doorbell) + repr(result)


def test_doorbell_does_not_resume_a_closed_window_or_fall_back(doorbell):
    open_threads = {_OTHER_THREAD}
    inboxes = {_BOUND_THREAD: [], _OTHER_THREAD: []}
    destinations = []

    def queue(argv, **_options):
        if "--resume" in argv:
            pytest.fail("doorbell requested host resume")
        thread = argv[3]
        destinations.append(thread)
        if thread not in open_threads:
            return subprocess.CompletedProcess(argv, 1)
        inboxes[thread].append(argv[-1])
        return subprocess.CompletedProcess(argv, 0)

    assert run_wake(doorbell, runner=queue).outcome == "failed"
    assert open_threads == {_OTHER_THREAD}
    assert inboxes == {_BOUND_THREAD: [], _OTHER_THREAD: []}

    open_threads.add(_BOUND_THREAD)
    assert run_wake(doorbell, runner=queue).outcome == "sent"
    assert inboxes == {_BOUND_THREAD: [_NOTICE], _OTHER_THREAD: []}
    assert destinations == [_BOUND_THREAD, _BOUND_THREAD]


@pytest.mark.parametrize("count", [False, True, 0, -1, "3", 3.0, 1 << 63])
def test_doorbell_rejects_noncanonical_counts_before_launch(doorbell, count):
    def unexpected(*_args, **_options):
        pytest.fail("invalid count reached the executable")

    with pytest.raises(InvalidInput, match="Expected a positive item count"):
        run_wake(replace(doorbell, item_count=count), runner=unexpected)


@pytest.mark.parametrize(("returncode", "expected"), [
    (0, WakeResult("sent", "zero", 1.0)),
    (1, WakeResult("failed", "nonzero", 1.0)),
    (-15, WakeResult("failed", "signal", 1.0)),
    (None, WakeResult("timeout", None, 1.0, timed_out=True)),
])
def test_doorbell_reports_only_transport_metadata_for_warnings_and_timeouts(doorbell, returncode, expected, capsys):
    detail = b"fixture diagnostic that must stay private"
    launches = []

    def queue(argv, **options):
        launches.append(argv)
        assert options["stderr"] == subprocess.DEVNULL
        if returncode is None:
            raise subprocess.TimeoutExpired(argv, options["timeout"], stderr=detail)
        return subprocess.CompletedProcess(argv, returncode, stderr=detail)

    result = run_wake(doorbell, runner=queue, clock=iter((1.0, 2.0)).__next__)
    captured = capsys.readouterr()
    assert result == expected
    assert len(launches) == 1
    assert not captured.out and not captured.err
    assert detail.decode() not in repr(result)


@pytest.mark.parametrize("error", [
    OSError(errno.EMFILE, "too many open files"),
    OSError(errno.EAGAIN, "resource unavailable"),
    OSError(errno.ENOMEM, "out of memory"),
    ValueError("spawn configuration failed"),
    subprocess.SubprocessError("spawn failed"),
])
def test_doorbell_reports_confirmed_spawn_failure_separately(doorbell, monkeypatch, error):
    def popen(*_args, **_options):
        raise error

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert run_wake(doorbell, clock=iter((1.0, 2.0)).__next__) == WakeResult("spawn_failed", None, 1.0)
    legacy = WakeJob(3, doorbell.thread_id, doorbell.codex_path_file, doorbell.cwd)
    handshake = HandshakeJob(doorbell.thread_id, "w-0123456789abcdef", doorbell.codex_path_file, doorbell.cwd, "wake-agent@abc123")
    assert run_wake(legacy).outcome == run_wake(handshake).outcome == "unavailable"


@pytest.mark.parametrize("error", [FileNotFoundError(errno.ENOENT, "missing"), PermissionError(errno.EACCES, "denied")])
def test_doorbell_stays_unavailable_if_executable_becomes_inaccessible(doorbell, monkeypatch, error):
    def popen(*_args, **_options):
        raise error

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert run_wake(doorbell).outcome == "unavailable"


def test_doorbell_does_not_report_a_spawn_failure_if_child_has_started(doorbell, monkeypatch):
    class StartedChild:
        stdout = None

        def wait(self, *, timeout):
            raise OSError(errno.EMFILE, "wait failed")

    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_options: StartedChild())
    assert run_wake(doorbell, clock=iter((1.0, 2.0)).__next__) == WakeResult("failed", None, 1.0)
