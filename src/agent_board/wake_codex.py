"""Run an already authorized Codex wake and report only process metadata."""

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
from time import monotonic
from typing import Literal

from .errors import BoardError, InvalidInput
from .store_identity import window
from .trusted_program import (
    NO_ROOM as _NO_ROOM, NoRoom, configured_path as _configured_path, is_named, trusted_executable as _trusted_executable,
)

_THREAD_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_QUEUE_RECEIPT = re.compile(rf"Queued message ({_THREAD_ID.pattern}) for thread ({_THREAD_ID.pattern})\.?\n?")
_NONCE = re.compile(r"w-[0-9a-f]{16}")
_HANDSHAKE = "Agent Board: to confirm wake for this window run: board --as {selector} wake confirm {nonce}"
_MESSAGE = "Agent Board: pick up e-{number}. Run: board pickup e-{number}"
_DOORBELL = "[Agent Board] {count} items waiting."
_MAX_SQLITE_INTEGER = (1 << 63) - 1
_VERSION_BYTES = 96
_VERSION_TIMEOUT = 2.0
_STOP_LOOK = 0.1
_MIN_VERSION = (0, 171, 0)
_VERSION = re.compile(rb"codex-cli (\d{1,5})\.(\d{1,5})\.(\d{1,5})(-[\w.-]{1,40})?(?:\+[\w.-]{1,20})?")
_AGENT_WINDOW = 5 * 60
_BOARD_WINDOW = 60 * 60
# Only "no_answer" is a check that could not finish. "unavailable" is an answer that names no version.
VersionStatus = Literal["supported", "unsupported", "unavailable", "not_set_up", "not_allowed", "no_answer"]


@dataclass(frozen=True, slots=True)
class WakeJob:
    """An eligible wake and the owner-configured path file and private working directory."""

    event_number: int
    thread_id: str = field(repr=False)
    codex_path_file: Path = field(repr=False)
    cwd: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class DoorbellJob:
    """A queued notice for one approved, already-open Codex thread."""

    item_count: int
    thread_id: str = field(repr=False)
    codex_path_file: Path = field(repr=False)
    cwd: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class HandshakeJob:
    """An approved handshake whose message is assembled from a fixed template.

    ``selector`` is the approved binding's own session, so the message is a complete command.
    """

    thread_id: str = field(repr=False)
    nonce: str = field(repr=False)
    codex_path_file: Path = field(repr=False)
    cwd: Path = field(repr=False)
    selector: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WakeResult:
    """The subprocess outcome, with queue acceptance distinct from actual pickup."""

    outcome: Literal["sent", "failed", "timeout", "unavailable", "spawn_failed"]
    exit_class: Literal["zero", "nonzero", "signal"] | None
    duration: float
    timed_out: bool = False
    native_item_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ConfirmedEnqueue:
    """Correlated native submission receipt for the exact thread."""

    item_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WakeAttempt:
    """One previously reserved attempt and its Unix timestamp."""

    request_id: int
    agent: str
    at: float


class _SpawnError(Exception):
    def __init__(self, *, unavailable: bool = False) -> None:
        super().__init__()
        self.unavailable = unavailable


def _launch_env(configured: Path, executable: Path) -> dict[str, str] | None:
    directories = [str(executable.parent)]
    # A package-manager link can sit beside a Node alias in a writable directory.
    # Search the verified interpreter's installation directory, even in that case.
    node = _trusted_executable(configured.parent / "node")
    if node is not None and node.name == "node" and node.parent != executable.parent:
        directories.append(str(node.parent))
    if any(os.pathsep in directory for directory in directories):
        return None
    env = {name: os.environ[name] for name in ("HOME", "LANG", "USER", "CODEX_HOME") if name in os.environ}
    env["PATH"] = os.pathsep.join([*directories, "/usr/bin", "/bin"])
    return env


def _launch(path_file: Path) -> tuple[Path, dict[str, str]] | None:
    """Return the named program and its environment, or None when it may not run. ``NoRoom`` passes through."""
    configured = _configured_path(path_file)
    executable = _trusted_executable(configured) if configured is not None else None
    if executable is None or configured is None:
        return None
    env = _launch_env(configured, executable)
    return None if env is None else (executable, env)


def _run_group(
    argv: list[str], *, timeout: float, cwd: Path, env: dict[str, str], stdin: int, stdout: int,
    stderr: int, shell: bool, check: bool,
) -> subprocess.CompletedProcess[bytes]:
    # run_wake supplies an absolute executable, fixed arguments and shell=False.
    try:
        process = subprocess.Popen(  # noqa: S603
            argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
            shell=shell, start_new_session=True,
        )
    except (FileNotFoundError, PermissionError) as error:
        raise _SpawnError(unavailable=True) from error
    except (OSError, OverflowError, ValueError, subprocess.SubprocessError) as error:
        raise _SpawnError() from error
    if stdout == subprocess.PIPE and process.stdout is not None:
        deadline = monotonic() + timeout
        try:
            with process.stdout as pipe:
                output = _read_version_output(pipe.fileno(), argv, deadline, timeout, limit=128)
            return subprocess.CompletedProcess(argv, process.wait(timeout=max(0.0, deadline - monotonic())), stdout=output)
        except (OSError, ValueError, subprocess.SubprocessError):
            _kill_unreaped_group(process)
            raise
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_unreaped_group(process)
        raise
    return subprocess.CompletedProcess(argv, returncode)


def _kill_unreaped_group(process: subprocess.Popen[bytes]) -> None:
    # The child PID still identifies the group until we reap it.
    with suppress(OSError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=1.0)


def _read_version_output(
    fd: int, argv: list[str], deadline: float, timeout: float, limit: int = _VERSION_BYTES,
    stopped: Callable[[], bool] | None = None,
) -> bytes:
    output = bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(fd, selectors.EVENT_READ)
        while len(output) <= limit:
            remaining = deadline - monotonic()
            if remaining <= 0 or (stopped is not None and stopped()):
                raise subprocess.TimeoutExpired(argv, timeout)
            if not ready.select(remaining if stopped is None else min(remaining, _STOP_LOOK)):
                if stopped is None:
                    raise subprocess.TimeoutExpired(argv, timeout)
                continue
            chunk = os.read(fd, limit + 1 - len(output))
            if not chunk:
                return bytes(output)
            output.extend(chunk)
    raise subprocess.SubprocessError("Version output exceeded its limit")


def _run_version(
    argv: list[str], *, timeout: float, cwd: Path, env: dict[str, str], stdin: int, stdout: int,
    stderr: int, shell: bool, check: bool, stopped: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    deadline = monotonic() + timeout
    process = subprocess.Popen(  # noqa: S603 - absolute executable and fixed --version argument
        argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
        shell=shell, start_new_session=True,
    )
    try:
        if process.stdout is None:
            raise subprocess.SubprocessError("Version output pipe was unavailable")
        with process.stdout as pipe:
            output = _read_version_output(pipe.fileno(), argv, deadline, timeout, stopped=stopped)
    except (OSError, ValueError, subprocess.SubprocessError):
        # Closing the pipe precedes signaling, and neither operation reaps the child.
        _kill_unreaped_group(process)
        raise
    while True:
        remaining = max(0.0, deadline - monotonic())
        try:
            returncode = process.wait(timeout=remaining if stopped is None else min(remaining, _STOP_LOOK))
        except subprocess.TimeoutExpired:
            if stopped is not None and remaining > _STOP_LOOK and not stopped():
                continue
            _kill_unreaped_group(process)
            raise
        return subprocess.CompletedProcess(argv, returncode, stdout=output)


def probe_codex_version(
    path_file: Path, cwd: Path, *, runner: Callable[..., subprocess.CompletedProcess[bytes]] = _run_version,
    stopped: Callable[[], bool] | None = None,
) -> VersionStatus:
    """Check the configured CLI against the wake version floor without starting a session.

    ``stopped`` is asked while the program runs. When it says yes, the program is ended at once.
    """
    if stopped is not None:
        runner = partial(runner, stopped=stopped)
    try:
        launch = _launch(path_file)
        if launch is None:
            return "not_allowed" if is_named(path_file) else "not_set_up"
    except NoRoom:
        return "no_answer"
    executable, env = launch
    try:
        result = runner(
            [str(executable), "--version"], timeout=_VERSION_TIMEOUT, cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False, check=False,
        )
    except subprocess.TimeoutExpired:
        return "no_answer"
    except OSError as error:
        return "no_answer" if error.errno in _NO_ROOM else "unavailable"
    except (OverflowError, ValueError, subprocess.SubprocessError):
        return "unavailable"
    if result.returncode < 0:
        return "no_answer"  # Something ended it with a signal before it could answer.
    version = result.stdout
    if result.returncode != 0 or not isinstance(version, bytes) or len(version) > _VERSION_BYTES:
        return "unavailable"
    match = _VERSION.fullmatch(version.strip())
    if match is None:
        return "unavailable"
    release = (int(match[1]), int(match[2]), int(match[3]))
    if release < _MIN_VERSION or (release == _MIN_VERSION and match[4] is not None):
        return "unsupported"
    return "supported"


def _canonical_selector(value: str) -> str:
    """Return a value only in the exact form the board prints, so no other text reaches the chat."""
    try:
        name, handle = window(value)
    except (BoardError, TypeError):
        raise InvalidInput("Expected a canonical selector") from None
    if value != f"{name}@{handle}":
        raise InvalidInput("Expected a canonical selector")
    return value


def run_wake(
    job: WakeJob | HandshakeJob | DoorbellJob, *, runner: Callable[..., subprocess.CompletedProcess[bytes]] = _run_group,
    clock: Callable[[], float] = monotonic, timeout: float = 20.0,
) -> WakeResult:
    """Dispatch one validated wake with a bounded timeout and silent child output."""
    if isinstance(job, HandshakeJob):
        if not isinstance(job.nonce, str) or not _NONCE.fullmatch(job.nonce):
            raise InvalidInput("Expected a canonical handshake code")
        message = _HANDSHAKE.format(selector=_canonical_selector(job.selector), nonce=job.nonce)
    elif isinstance(job, DoorbellJob):
        if type(job.item_count) is not int or not 1 <= job.item_count <= _MAX_SQLITE_INTEGER:
            raise InvalidInput("Expected a positive item count")
        message = _DOORBELL.format(count=job.item_count)
    else:
        if type(job.event_number) is not int or not 1 <= job.event_number <= _MAX_SQLITE_INTEGER:
            raise InvalidInput("Expected a positive event number")
        message = _MESSAGE.format(number=job.event_number)
    if not isinstance(job.thread_id, str) or not _THREAD_ID.fullmatch(job.thread_id):
        raise InvalidInput("Expected a canonical thread identifier")
    if not math.isfinite(timeout) or timeout <= 0:
        raise InvalidInput("Expected a positive finite wake timeout")
    started = clock()
    try:
        launch = _launch(job.codex_path_file)
    except NoRoom:
        launch = None  # Nothing was started, so nothing can have been sent.
    if launch is None:
        return WakeResult("unavailable", None, clock() - started)
    executable, env = launch
    argv = [str(executable), "queue", "--thread", job.thread_id]
    if not isinstance(job, DoorbellJob):
        argv.append("--resume")
    argv.extend(("--message", message))
    try:
        process = runner(
            argv, shell=False, check=False, timeout=timeout, cwd=job.cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if isinstance(job, DoorbellJob) else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return WakeResult("timeout", None, clock() - started, timed_out=True)
    except _SpawnError as error:
        if isinstance(job, DoorbellJob) and not error.unavailable:
            return WakeResult("spawn_failed", None, clock() - started)
        return WakeResult("unavailable", None, clock() - started)
    except (OSError, OverflowError, ValueError, subprocess.SubprocessError):
        # A runner can fail in wait() after the child reached the host.
        return WakeResult("failed", None, clock() - started)
    duration = clock() - started
    if process.returncode == 0:
        item = None
        if isinstance(job, DoorbellJob) and process.stdout and len(process.stdout) <= 128:
            match = _QUEUE_RECEIPT.fullmatch(process.stdout.decode("ascii", errors="replace"))
            if match and match[2] == job.thread_id:
                item = match[1]
        return WakeResult("sent", "zero", duration, native_item_id=item)
    return WakeResult("failed", "signal" if process.returncode < 0 else "nonzero", duration)


def rate_limited(request_id: int, agent: str, history: Iterable[WakeAttempt], *, now: float) -> bool:
    """Check request lifetime and rolling agent/board budgets against reservation history."""
    requests = 0
    recent = 0
    for attempt in history:
        if attempt.request_id == request_id:
            requests += 1
            if requests >= 2:
                return True
        if attempt.agent == agent and attempt.at > now - _AGENT_WINDOW:
            return True
        if attempt.at > now - _BOARD_WINDOW:
            recent += 1
            if recent >= 20:
                return True
    return False
