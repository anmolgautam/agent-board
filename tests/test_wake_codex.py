"""Verify the wake runner with temporary config files and fake subprocesses."""

from dataclasses import replace
import os
from pathlib import Path
import selectors
import shlex
import signal
import stat
import subprocess
import sys

import pytest

from agent_board.errors import InvalidInput
from agent_board.wake_codex import WakeAttempt, WakeJob, rate_limited, run_wake

_THREAD = "f3698250-031d-49ac-a79a-a248085fea98"


@pytest.fixture
def job(tmp_path):
    config = tmp_path / "codex-path"
    executable = tmp_path / "codex"
    executable.write_text("#!/usr/bin/env node\n")
    executable.chmod(0o700)
    config.write_text(f"{executable}\n")
    config.chmod(0o600)
    return WakeJob(42, _THREAD, config, tmp_path)


@pytest.mark.parametrize(
    ("output", "status"),
    [
        (b"codex-cli 0.170.9\n", "unsupported"),
        (b"codex-cli 0.171.0-alpha.1\n", "unsupported"),
        (b"codex-cli 0.171.0\n", "supported"),
        (b"codex-cli 0.172.1\n", "supported"),
        (b"synthetic unknown version\n", "unavailable"),
    ],
)
def test_probe_checks_configured_version_with_fixed_args(job, output, status):
    from agent_board.wake_codex import probe_codex_version

    def runner(argv, **options):
        assert argv == [str(job.cwd / "codex"), "--version"]
        assert options["shell"] is False and options["cwd"] == job.cwd and options["timeout"] == 2
        assert options["stderr"] == options["stdin"] == subprocess.DEVNULL
        assert options["stdout"] == subprocess.PIPE
        return subprocess.CompletedProcess(argv, 0, stdout=output)

    assert probe_codex_version(job.codex_path_file, job.cwd, runner=runner) == status


def test_version_probe_tells_missing_path_unsafe_executable_and_timeout_apart(job):
    from agent_board.wake_codex import probe_codex_version

    def timeout(argv, **options):
        raise subprocess.TimeoutExpired(argv, options["timeout"])

    assert probe_codex_version(job.cwd / "missing", job.cwd, runner=_unexpected) == "not_set_up"
    assert probe_codex_version(job.codex_path_file, job.cwd, runner=timeout) == "no_answer"
    (job.cwd / "codex").chmod(0o722)
    assert probe_codex_version(job.codex_path_file, job.cwd, runner=_unexpected) == "not_allowed"


def test_version_probe_bounds_continuous_output_and_signals_before_reaping(job, monkeypatch):
    from agent_board import wake_codex

    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"x")
    os.close(write_fd)
    reader = os.fdopen(read_fd, "rb", buffering=0)
    calls = []
    read_sizes = []
    original_read = os.read

    class Child:
        pid = 1234
        stdout = reader

        def wait(self, *, timeout):
            assert calls == [(self.pid, signal.SIGKILL)]
            assert reader.closed and 0 < timeout <= 1
            return -signal.SIGKILL

    def spawn(argv, **options):
        assert argv == [str(job.cwd / "codex"), "--version"]
        assert options["stdout"] == subprocess.PIPE
        assert options["start_new_session"] is True
        return Child()

    def read(fd, count):
        if fd != read_fd:
            return original_read(fd, count)
        count = min(19, count)
        read_sizes.append(count)
        return b"x" * count

    monkeypatch.setattr(wake_codex.subprocess, "Popen", spawn)
    monkeypatch.setattr(wake_codex.os, "read", read)
    monkeypatch.setattr(wake_codex.os, "killpg", lambda pid, sig: calls.append((pid, sig)))
    try:
        assert wake_codex.probe_codex_version(job.codex_path_file, job.cwd) == "unavailable"
    finally:
        reader.close()
    assert sum(read_sizes) == 97
    assert calls == [(1234, signal.SIGKILL)]


@pytest.mark.parametrize("finishes", [False, True])
def test_version_probe_shares_one_deadline_between_reading_and_waiting(job, monkeypatch, finishes):
    from agent_board import wake_codex

    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"codex-cli 0.171.0\n")
    os.close(write_fd)
    reader = os.fdopen(read_fd, "rb", buffering=0)
    killed = []
    waits = []

    class Child:
        pid = 1234
        stdout = reader

        def wait(self, *, timeout):
            assert reader.closed
            waits.append(timeout)
            if finishes:
                assert not killed
                return 0
            if not killed:
                raise subprocess.TimeoutExpired(["synthetic"], timeout)
            return -signal.SIGKILL

    monkeypatch.setattr(wake_codex.subprocess, "Popen", lambda *_args, **_options: Child())
    monkeypatch.setattr(wake_codex.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(wake_codex, "monotonic", iter((0.0, 0.25, 1.0, 1.5)).__next__)
    try:
        status = wake_codex.probe_codex_version(job.codex_path_file, job.cwd)
    finally:
        reader.close()
    assert status == ("supported" if finishes else "no_answer")
    assert waits == ([0.5] if finishes else [0.5, 1.0])
    assert killed == ([] if finishes else [(1234, signal.SIGKILL)])


def test_version_probe_closes_stdout_and_signals_if_a_descendant_keeps_it_open(job, monkeypatch):
    from agent_board import wake_codex

    read_fd, write_fd = os.pipe()
    reader = os.fdopen(read_fd, "rb", buffering=0)
    calls = []

    class Child:
        pid = 1234
        stdout = reader

        def wait(self, *, timeout):
            assert reader.closed
            calls.append(("reap", timeout))
            return 0

    monkeypatch.setattr(wake_codex.subprocess, "Popen", lambda *_args, **_options: Child())
    monkeypatch.setattr(wake_codex.os, "killpg", lambda pid, sig: calls.append(("signal", pid, sig)))
    monkeypatch.setattr(wake_codex, "monotonic", iter((0.0, 2.0)).__next__)
    try:
        assert wake_codex.probe_codex_version(job.codex_path_file, job.cwd) == "no_answer"
    finally:
        reader.close()
        os.close(write_fd)
    assert calls == [("signal", 1234, signal.SIGKILL), ("reap", 1.0)]


def test_exact_argv_only_allowlisted_env_and_discarded_output(job, monkeypatch):
    monkeypatch.setenv("HOME", "/fixture/home")
    monkeypatch.setenv("LANG", "C")
    monkeypatch.setenv("PATH", "/fixture/bin")
    monkeypatch.setenv("USER", "owner-fixture")
    monkeypatch.setenv("CODEX_HOME", "/authorized/fixture")
    monkeypatch.setenv("BOARD_TOKEN", "private-token-sentinel")

    def fake(argv, **kwargs):
        assert argv == [
            str(job.cwd / "codex"), "queue", "--thread", _THREAD, "--resume", "--message",
            "Agent Board: pick up e-42. Run: board pickup e-42",
        ]
        assert kwargs == {
            "shell": False, "check": False, "cwd": job.cwd, "timeout": 20.0,
            "env": {
                "HOME": "/fixture/home", "LANG": "C", "USER": "owner-fixture",
                "CODEX_HOME": "/authorized/fixture", "PATH": f"{job.cwd}:/usr/bin:/bin",
            },
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        }
        return subprocess.CompletedProcess(argv, 0)

    result = run_wake(job, runner=fake, clock=iter((2.0, 2.25)).__next__)
    assert (result.outcome, result.exit_class, result.duration, result.timed_out) == ("sent", "zero", 0.25, False)
    assert _THREAD not in repr(job)
    assert _THREAD not in repr(result)


class _EventNumber(int):
    pass


@pytest.mark.parametrize("number", [False, True, _EventNumber(1), 0, -2, 1 << 63, "42; arbitrary text"])
def test_refuses_untrusted_event_numbers(job, number, caplog):
    with pytest.raises(InvalidInput) as error:
        run_wake(replace(job, event_number=number), runner=_unexpected)
    assert _THREAD not in str(error.value) + caplog.text
    assert "arbitrary text" not in str(error.value)


@pytest.mark.parametrize("thread", [_THREAD.upper(), _THREAD.replace("-", ""), "extra", _THREAD + "\n"])
def test_refuses_noncanonical_thread(job, thread, caplog):
    with pytest.raises(InvalidInput) as error:
        run_wake(replace(job, thread_id=thread), runner=_unexpected)
    assert thread not in str(error.value) + caplog.text


@pytest.mark.parametrize("mode", [0o620, 0o602])
def test_refuses_writable_config(job, mode):
    job.codex_path_file.chmod(mode)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


@pytest.mark.parametrize("value", ["codex", "/bin/codex\n/other", "/bin/codex\x00", "/" + "x" * 4096])
def test_refuses_invalid_executable_config(job, value):
    job.codex_path_file.write_text(value)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_refuses_absent_symlink_directory_and_foreign_uid(job, monkeypatch):
    link = job.cwd / "link"
    link.symlink_to(job.codex_path_file)
    for path in (job.cwd / "missing", link, job.cwd):
        assert run_wake(replace(job, codex_path_file=path), runner=_unexpected).outcome == "unavailable"
    monkeypatch.setattr("agent_board.wake_codex.os.getuid", lambda: job.codex_path_file.stat().st_uid + 1)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_timeout_discards_exception_and_representations(job, caplog):
    def fake(argv, **kwargs):
        assert kwargs["timeout"] == 3.5
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="private-child-sentinel")

    result = run_wake(job, timeout=3.5, runner=fake, clock=iter((1.0, 4.5)).__next__)
    assert (result.outcome, result.exit_class, result.duration, result.timed_out) == ("timeout", None, 3.5, True)
    assert _THREAD not in repr(result) + caplog.text
    assert "private-child-sentinel" not in repr(result) + caplog.text


@pytest.mark.parametrize(("returncode", "exit_class"), [(1, "nonzero"), (-15, "signal")])
def test_classifies_process_failure_without_recording_code(job, returncode, exit_class):
    def fake(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, returncode)

    result = run_wake(job, runner=fake)
    assert (result.outcome, result.exit_class, result.timed_out) == ("failed", exit_class, False)


def test_missing_executable_returns_unavailable_without_child_diagnostic(job, caplog, monkeypatch):
    def fake(*_args, **_kwargs):
        raise FileNotFoundError(f"child diagnostic {_THREAD}")

    monkeypatch.setattr(subprocess, "Popen", fake)
    result = run_wake(job)
    assert result.outcome == "unavailable"
    assert _THREAD not in repr(result) + caplog.text


@pytest.mark.parametrize("where", ["wait", "runner"])
def test_legacy_wake_retains_unknown_emission_after_runner_error(job, caplog, monkeypatch, where):
    def fail(*_args, **_kwargs):
        raise FileNotFoundError("private-wait-diagnostic")

    if where == "wait":
        from types import SimpleNamespace

        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: SimpleNamespace(wait=fail))
        result = run_wake(job)
    else:
        result = run_wake(job, runner=fail)
    assert result.outcome == "failed"
    assert "private-wait-diagnostic" not in repr(result) + caplog.text


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_invalid_timeout_never_spawns(job, timeout):
    with pytest.raises(InvalidInput):
        run_wake(job, runner=_unexpected, timeout=timeout)


def test_rate_limits_are_injected_and_use_half_open_windows():
    ago = 10_000.0
    assert not rate_limited(42, "agent", [], now=ago)
    assert not rate_limited(42, "agent", [WakeAttempt(42, "previous", 0)], now=ago)
    assert rate_limited(42, "agent", [WakeAttempt(42, "previous", 0), WakeAttempt(42, "previous", 1)], now=ago)
    assert rate_limited(42, "agent", [WakeAttempt(41, "agent", ago - 299)], now=ago)
    assert not rate_limited(42, "agent", [WakeAttempt(41, "agent", ago - 300)], now=ago)
    current = [WakeAttempt(number, "other", ago - 3599) for number in range(22, 42)]
    assert rate_limited(42, "agent", current, now=ago)
    assert not rate_limited(42, "agent", [*current[1:], WakeAttempt(1, "other", ago - 3600)], now=ago)


def _unexpected(*_args, **_kwargs):
    pytest.fail("wake runner was called for refused input")


def test_refuses_fifo_before_reading(job, monkeypatch):
    path = job.cwd / "fifo"
    os.mkfifo(path)
    monkeypatch.setattr("agent_board.wake_codex.os.fdopen", _unexpected)
    assert run_wake(replace(job, codex_path_file=path), runner=_unexpected).outcome == "unavailable"


def test_default_timeout_kills_group_and_reaps_with_a_short_budget(job, monkeypatch):
    waited = []
    killed = []

    class Child:
        pid = 58347

        def wait(self, *, timeout):
            waited.append(timeout)
            raise subprocess.TimeoutExpired("private-child-sentinel", timeout)

    def fake_spawn(_argv, **kwargs):
        assert kwargs.get("start_new_session") is True
        assert kwargs["shell"] is False
        return Child()

    monkeypatch.setattr("agent_board.wake_codex.subprocess.Popen", fake_spawn)
    monkeypatch.setattr("agent_board.wake_codex.os.killpg", lambda pid, sig: killed.append((pid, sig)))

    result = run_wake(job, timeout=3.5, clock=iter((1.0, 4.5)).__next__)

    assert (result.outcome, result.timed_out) == ("timeout", True)
    assert killed == [(Child.pid, signal.SIGKILL)]
    assert len(waited) == 2
    assert waited[0] == 3.5 and 0 < waited[1] <= 1


def test_default_runs_without_kill_when_the_child_finishes(job, monkeypatch):
    class Child:
        def wait(self, *, timeout):
            assert timeout == 20.0
            return 0

    def fake_spawn(_argv, **kwargs):
        assert kwargs.get("start_new_session") is True
        return Child()

    monkeypatch.setattr("agent_board.wake_codex.subprocess.Popen", fake_spawn)
    monkeypatch.setattr("agent_board.wake_codex.os.killpg", _unexpected)

    assert run_wake(job).outcome == "sent"


def test_shim_gets_trusted_node_directory_without_inheriting_path(job, monkeypatch):
    bin_directory = job.cwd / "bin"
    bin_directory.mkdir(mode=0o755)
    configured = bin_directory / "codex"
    configured.symlink_to(job.cwd / "codex")
    node = bin_directory / "node"
    node.write_text("fixture executable")
    node.chmod(0o700)
    job.codex_path_file.write_text(str(configured))
    for name in ("HOME", "LANG", "USER", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(job.cwd / "untrusted"))

    def fake(argv, **kwargs):
        assert Path(argv[0]).read_text() == "#!/usr/bin/env node\n"
        assert kwargs["env"] == {"PATH": f"{job.cwd}:{bin_directory}:/usr/bin:/bin"}
        assert any((Path(directory) / "node").is_file() for directory in kwargs["env"]["PATH"].split(os.pathsep))
        return subprocess.CompletedProcess(argv, 0)

    assert run_wake(job, runner=fake).outcome == "sent"


@pytest.mark.parametrize("mode", [0o600, 0o720, 0o702])
def test_refuses_unsafe_or_nonexecutable_binary(job, mode):
    (job.cwd / "codex").chmod(mode)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_missing_binary_is_checked_without_starting_a_process(job):
    (job.cwd / "codex").unlink()
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_env_shim_finds_the_interpreter_beside_the_configured_launcher(job):
    bin_directory = job.cwd / "bin"
    bin_directory.mkdir(mode=0o755)
    configured = bin_directory / "codex"
    configured.symlink_to(job.cwd / "codex")
    node = bin_directory / "node"
    # The Codex and Node paths are both temporary, inert launcher fixtures.
    node.write_text("#!/bin/sh\nprintf ok > shim-result\n")
    node.chmod(0o700)
    job.codex_path_file.write_text(str(configured))

    assert run_wake(job).outcome == "sent"
    assert (job.cwd / "shim-result").read_text() == "ok"


def test_group_timeout_closes_the_benign_grandchild_pipe(job):
    fifo = job.cwd / "grandchild-ready"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    child = job.cwd / "child.py"
    child.write_text(
        "import os, signal\n"
        "signal.alarm(8)\n"
        "fd = os.open('grandchild-ready', os.O_WRONLY)\n"
        "os.write(fd, b'R')\n"
        "signal.pause()\n"
    )
    launcher = job.cwd / "launcher.py"
    launcher.write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, '-I', 'child.py'], check=False)\n"
    )
    executable = job.cwd / "codex"
    executable.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I launcher.py\n")
    try:
        with selectors.DefaultSelector() as selector:
            key = selector.register(reader, selectors.EVENT_READ)
            assert run_wake(job, timeout=2.0).outcome == "timeout"
            # The byte proves a grandchild opened the pipe. EOF proves it closed the
            # descriptor even though the fallback timeout has not elapsed.
            assert selector.select(timeout=2.0) == [(key, selectors.EVENT_READ)]
            assert os.read(reader, 1) == b"R"
            # kqueue can report the final byte and writer closure together.
            try:
                eof = os.read(reader, 1)
            except BlockingIOError:
                assert selector.select(timeout=2.0) == [(key, selectors.EVENT_READ)]
                eof = os.read(reader, 1)
            assert eof == b""
    finally:
        os.close(reader)


def test_uses_resolved_interpreter_directory_when_alias_directory_is_writable(job):
    aliases = job.cwd / "aliases"
    aliases.mkdir(mode=0o775)
    aliases.chmod(0o775)
    installation = job.cwd / "installation"
    installation.mkdir(mode=0o755)
    node = installation / "node"
    node.write_text("fixture executable")
    node.chmod(0o700)
    (aliases / "node").symlink_to(node)
    configured = aliases / "codex"
    configured.symlink_to(job.cwd / "codex")
    job.codex_path_file.write_text(str(configured))

    def fake(argv, **kwargs):
        assert kwargs["env"]["PATH"].split(os.pathsep) == [str(job.cwd), str(installation), "/usr/bin", "/bin"]
        return subprocess.CompletedProcess(argv, 0)

    assert run_wake(job, runner=fake).outcome == "sent"


def test_os_error_during_group_cleanup_preserves_the_timeout_outcome(job, monkeypatch):
    waits = []

    class Child:
        pid = 58234

        def wait(self, *, timeout):
            waits.append(timeout)
            raise subprocess.TimeoutExpired("temporary fixture", timeout)

    def cannot_signal(_pid, _signal):
        raise PermissionError("temporary cleanup failure")

    monkeypatch.setattr("agent_board.wake_codex.subprocess.Popen", lambda *_args, **_kwargs: Child())
    monkeypatch.setattr("agent_board.wake_codex.os.killpg", cannot_signal)
    result = run_wake(job, timeout=3.0)
    assert (result.outcome, result.timed_out, waits) == ("timeout", True, [3.0, 1.0])


def test_config_size_cap_refuses_a_still_valid_absolute_executable(job):
    executable = job.cwd / "codex"
    suffix = str(executable).lstrip("/")
    value = "/" * (4097 - len(suffix)) + suffix
    assert len(value.encode("utf-8")) == 4097 and Path(value) == executable
    job.codex_path_file.write_text(value)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_config_refuses_relative_path_even_when_executable_resolves(job, monkeypatch):
    monkeypatch.chdir(job.cwd)
    job.codex_path_file.write_text("codex")
    assert Path("codex").resolve() == job.cwd / "codex"
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_config_owner_check_is_independent_of_executable_checks(job, monkeypatch):
    fstat = os.fstat

    def foreign_config(fd):
        info = list(fstat(fd))
        info[stat.ST_UID] = os.getuid() + 1
        return os.stat_result(info)

    monkeypatch.setattr("agent_board.wake_codex.os.fstat", foreign_config)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_refuses_binary_in_group_writable_directory(job):
    directory = job.cwd / "shared"
    directory.mkdir()
    directory.chmod(0o775)
    executable = directory / "codex"
    executable.write_text("fixture executable")
    executable.chmod(0o700)
    job.codex_path_file.write_text(str(executable))
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_executable_owner_check_is_independent_of_config_and_directory(job, monkeypatch):
    executable = job.cwd / "codex"
    path_stat = Path.stat

    def foreign_executable(path, *args, **kwargs):
        result = path_stat(path, *args, **kwargs)
        if path != executable:
            return result
        info = list(result)
        info[stat.ST_UID] = os.getuid() + 1
        return os.stat_result(info)

    monkeypatch.setattr(Path, "stat", foreign_executable)
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_executable_regular_file_check_refuses_an_executable_directory(job):
    directory = job.cwd / "not-a-file"
    directory.mkdir(mode=0o700)
    assert os.access(directory, os.X_OK)
    job.codex_path_file.write_text(str(directory))
    assert run_wake(job, runner=_unexpected).outcome == "unavailable"


def test_child_argv_uses_resolved_executable_path(job):
    path = job.cwd / "codex-link"
    path.symlink_to(job.cwd / "codex")
    job.codex_path_file.write_text(str(path))

    def fake(argv, **_kwargs):
        assert argv[0] == str(job.cwd / "codex")
        return subprocess.CompletedProcess(argv, 0)

    assert run_wake(job, runner=fake).outcome == "sent"


@pytest.mark.parametrize("variant", ["confirmed", "wrong_thread", "no_output", "trailing_text"])
def test_doorbell_extracts_only_matching_native_receipt(job, variant):
    from agent_board.wake_codex import DoorbellJob

    item = "00000000-0000-7000-8000-000000000010"
    thread = _THREAD if variant != "wrong_thread" else item
    line = f"Queued message {item} for thread {thread}.\n".encode()
    output = b"" if variant == "no_output" else line + (b"unexpected" if variant == "trailing_text" else b"")
    def runner(argv, **kw):
        assert kw["stdout"] == subprocess.PIPE
        return subprocess.CompletedProcess(argv, 0, stdout=output)
    result = run_wake(DoorbellJob(1, _THREAD, job.codex_path_file, job.cwd), runner=runner)
    assert result.native_item_id == (item if variant == "confirmed" else None)
    assert item not in repr(result)
