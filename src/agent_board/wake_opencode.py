"""Ask a running OpenCode about one chat. This module never starts, stops or signals a program of OpenCode.

OpenCode's own command finds its service and signs in by itself, so the board never sees an address or
a password. That command can also start a service, or end one that hangs. It therefore runs only inside
a macOS guard that forbids it to start or signal any program.
"""

from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
from threading import Lock
from time import monotonic
from typing import Literal
import unicodedata
from urllib.parse import urlsplit

from .errors import NotGitRoot
from .store_repo import git
from .trusted_program import configured_path, trusted_executable
from .wake_methods import OPENCODE_CHAT

Reason = Literal[
    "opencode_missing", "opencode_guard", "opencode_version", "opencode_stopped", "opencode_not_local",
    "opencode_unclear", "opencode_busy", "opencode_gone",
]
_SANDBOX = Path("/usr/bin/sandbox-exec")
_PROFILE = "(version 1)(allow default)(deny process-fork)(deny signal)"
# The guard is trusted only after a signal to the board and a child process were both refused.
_SELF_TEST = "kill -CONT $PPID 2>/dev/null || echo refused; (echo forked)"
# The desktop app's own copy, then the folder of the official installer. PATH is never searched.
_PLACES = (
    Path("/Applications/OpenCode.app/Contents/Resources/opencode-cli"),
    Path.home() / ".opencode/bin/opencode",
)
_VERSION = re.compile(r"(?:opencode )?v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
_MIN_VERSION, _NEXT_MAJOR = (2, 1, 4), (3, 0, 0)
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_COMMAND_SECONDS = 2.0
# With one Git check after it, shorter than the client's ten seconds, so that the caller always hears the reason.
_LOOK_SECONDS = 6.0
_MAX_OUTPUT = 64 * 1024
_ENVIRONMENT = ("HOME", "USER", "LANG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


class HostUnavailable(Exception):
    """OpenCode cannot answer for this chat now. It carries a fixed reason and nothing that OpenCode said."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True, slots=True)
class ChatLook:
    """What one chat and its service look like now. The private parts stay out of any printed form."""

    service_pid: int
    is_sub_agent: bool
    is_archived: bool
    title: str = field(repr=False)
    folder: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Program:
    path: Path
    identity: tuple[int, ...]


def is_chat_id(value: str) -> bool:
    """Whether the text has the form of an OpenCode chat id."""
    return OPENCODE_CHAT.fullmatch(value) is not None


def supported(printed: str) -> bool:
    """Whether the printed version is one whose calls were measured."""
    match = _VERSION.fullmatch(printed.strip())
    return match is not None and _MIN_VERSION <= (int(match[1]), int(match[2]), int(match[3])) < _NEXT_MAJOR


def guarded(program: Path) -> list[str]:
    """Return the start of every OpenCode command line: the guard, then the program."""
    return [str(_SANDBOX), "-p", _PROFILE, str(program)]


def plain(text: str, limit: int) -> str:
    """Remove control and direction characters, then cut the text to a length."""
    kept = "".join(character for character in text if unicodedata.category(character) not in _HIDDEN_CATEGORIES)
    return kept if len(kept) <= limit else kept[:limit - 1] + "…"


def in_project(folder: str, git_dir: str) -> bool:
    """Whether a folder belongs to a repository. Its subfolders and linked worktrees do."""
    try:
        common = git(Path(folder), "rev-parse", "--path-format=absolute", "--git-common-dir", deadline=monotonic() + _COMMAND_SECONDS)
        return Path(common).samefile(git_dir)
    except (NotGitRoot, OSError, ValueError):
        return False


class OpenCode:
    """Run the few read-only commands that approve a chat, one at a time, each within the guard."""

    def __init__(self, path_file: Path, folder: Path) -> None:
        self._path_file = path_file
        self._folder = folder
        self._one_at_a_time = Lock()
        self._checked: _Program | None = None

    def look(self, chat_id: str) -> ChatLook:
        """Read one chat, or raise ``HostUnavailable``. Never call this inside a store transaction."""
        if not is_chat_id(chat_id):
            raise ValueError("Expected a chat id")
        deadline = monotonic() + _LOOK_SECONDS
        if not self._one_at_a_time.acquire(timeout=_LOOK_SECONDS):
            raise HostUnavailable("opencode_busy")
        try:
            program = self._program(deadline)
            # This command never starts a service, so it comes before the two that could.
            code, output = self._run(program, "service", "status", deadline=deadline)
            address = output.decode("utf-8", errors="replace").strip()
            if code != 0:
                raise HostUnavailable("opencode_unclear")
            if address == "stopped":
                raise HostUnavailable("opencode_stopped")
            _require_local(address)
            info = self._answer(program, "get", "/api/info", deadline=deadline)
            urls, pid, version = info.get("urls"), info.get("pid"), info.get("version")
            # The status shows one address. Only the full list says that no other one is open.
            if not isinstance(urls, list) or not urls or type(pid) is not int or pid <= 0 or not isinstance(version, str):
                raise HostUnavailable("opencode_unclear")
            # An update can replace the service and leave the command, so its version is read at every look.
            if not supported(version):
                raise HostUnavailable("opencode_version")
            for url in urls:
                _require_local(url)
            chat = self._answer(program, "session.get", "--param", f"sessionID={chat_id}", deadline=deadline).get("data")
            return _read_chat(chat, chat_id, pid)
        finally:
            self._one_at_a_time.release()

    def _program(self, deadline: float) -> _Program:
        if sys.platform != "darwin" or not os.access(_SANDBOX, os.X_OK):
            raise HostUnavailable("opencode_guard")
        path = self._find()
        try:
            info = path.stat()
        except OSError:
            raise HostUnavailable("opencode_missing") from None
        program = _Program(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        if program != self._checked:
            self._checked = None
            self._test_guard(deadline)
            code, printed = self._run(program, "--version", deadline=deadline)
            if code != 0 or not supported(printed.decode("utf-8", errors="replace")):
                raise HostUnavailable("opencode_version")
            self._checked = program
        return program

    def _find(self) -> Path:
        if os.path.lexists(self._path_file):
            # The owner's own choice decides. A bad one is an error and never falls through.
            chosen = configured_path(self._path_file)
        else:
            chosen = next((place for place in _PLACES if place.exists()), None)
        path = trusted_executable(chosen) if chosen is not None else None
        if path is None:
            raise HostUnavailable("opencode_missing")
        return path

    def _test_guard(self, deadline: float) -> None:
        code, output = self._run(_Program(Path("/bin/sh"), ()), "-c", _SELF_TEST, deadline=deadline)
        if code == 0 or output != b"refused\n":
            raise HostUnavailable("opencode_guard")

    def _answer(self, program: _Program, *arguments: str, deadline: float) -> dict[str, object]:
        code, output = self._run(program, "api", *arguments, deadline=deadline)
        # A refusal is one line of JSON. Only its tag is read, because the rest can quote the chat.
        lines = output.splitlines()
        try:
            answer = json.loads(output if code == 0 or not lines else lines[0])
        except (ValueError, RecursionError):
            raise HostUnavailable("opencode_unclear") from None
        if not isinstance(answer, dict):
            raise HostUnavailable("opencode_unclear")
        if code != 0:
            raise HostUnavailable("opencode_gone" if answer.get("_tag") == "SessionNotFoundError" else "opencode_unclear")
        return answer

    def _run(self, program: _Program, *arguments: str, deadline: float) -> tuple[int, bytes]:
        environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
        until = min(deadline, monotonic() + _COMMAND_SECONDS)
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed arguments, a checked program and no shell
                [*guarded(program.path), *arguments], cwd=self._folder, env={**environment, "PATH": "/usr/bin:/bin"},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise HostUnavailable("opencode_unclear") from None
        try:
            output = _read(process, until)
            return process.wait(timeout=max(0.0, until - monotonic())), output
        except subprocess.TimeoutExpired:
            raise HostUnavailable("opencode_stopped") from None
        finally:
            if process.returncode is None:
                # Only the group that this call made. The process is not reaped yet, so its id is still its own.
                with suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1.0)


def _read(process: subprocess.Popen[bytes], until: float) -> bytes:
    output = bytearray()
    if process.stdout is None:
        raise HostUnavailable("opencode_unclear")
    with process.stdout as pipe, selectors.DefaultSelector() as ready:
        ready.register(pipe, selectors.EVENT_READ)
        while len(output) <= _MAX_OUTPUT:
            remaining = until - monotonic()
            if remaining <= 0 or not ready.select(remaining):
                raise subprocess.TimeoutExpired("opencode", _COMMAND_SECONDS)
            chunk = os.read(pipe.fileno(), _MAX_OUTPUT + 1 - len(output))
            if not chunk:
                return bytes(output)
            output.extend(chunk)
    raise HostUnavailable("opencode_unclear")


def _require_local(address: object) -> None:
    try:
        parts = urlsplit(address) if isinstance(address, str) else None
        host = parts.hostname if parts is not None and parts.scheme in ("http", "https") else None
    except ValueError:
        host = None
    if host is None:
        raise HostUnavailable("opencode_unclear")
    if host not in _LOCAL_HOSTS:
        raise HostUnavailable("opencode_not_local")


def _read_chat(chat: object, chat_id: str, pid: int) -> ChatLook:
    if isinstance(chat, dict) and chat.get("id") == chat_id:
        times, place, title = chat.get("time"), chat.get("location"), chat.get("title")
        folder = place.get("directory") if isinstance(place, dict) else None
        if isinstance(times, dict) and isinstance(title, str) and isinstance(folder, str) and os.path.isabs(folder):
            return ChatLook(pid, chat.get("parentID") is not None, times.get("archived") is not None, title, folder)
    raise HostUnavailable("opencode_unclear")
