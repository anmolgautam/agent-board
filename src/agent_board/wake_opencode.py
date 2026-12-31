"""Ask a running OpenCode about one chat. This module never starts, stops or signals a program of OpenCode.

OpenCode's own command finds its service and signs in by itself, so the board never sees an address or
a password. That command can also start a service, or end one that hangs. It therefore runs only inside
a macOS guard that forbids it to start or signal any program.
"""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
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
from .trusted_program import NO_ROOM, NoRoom, configured_path, is_named, is_present, trusted_executable
from .wake_methods import OPENCODE_CHAT

Reason = Literal[
    "opencode_missing", "opencode_guard", "opencode_version", "opencode_stopped", "opencode_not_local",
    "opencode_unclear", "opencode_busy", "opencode_gone",
]
NoticeState = Literal["queued", "delivered", "missing"]
SendResult = Literal["accepted", "refused", "unknown"]
# These say something about OpenCode as a whole, so no other chat can be reached either.
HOST_REASONS: frozenset[str] = frozenset({
    "opencode_missing", "opencode_guard", "opencode_version", "opencode_stopped", "opencode_not_local",
})
# A send that was answered with one of these did not happen.
_REFUSALS = frozenset({"SessionNotFoundError", "ConflictError", "InvalidRequestError"})
_LABEL = "Agent Board"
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
    # The last turn was stopped. This stays so while the next turn runs, until that one ends.
    was_interrupted: bool = False
    has_open_revert: bool = False
    # After a Stop: whether a turn runs again. None when nobody asked or OpenCode did not say.
    runs_again: bool | None = None
    # That turn waits for a permission or an answer from the person. False also when OpenCode did not say.
    asks_person: bool = False
    # Where the notice is that the caller asked about.
    notice: NoticeState | None = None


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
    """Whether a folder belongs to a repository. Its subfolders and linked worktrees do.

    It does not only when Git answers for both and they differ, or when the folder is certainly in no checkout.
    Git exits in the same way for a damaged checkout, so everything else raises ``HostUnavailable``.
    """
    deadline = monotonic() + _COMMAND_SECONDS
    try:
        # Git passes over a damaged repository without a word and answers for the one around it.
        repository = _repository(folder, deadline)
        if _is_nearest(repository, folder):
            if repository.samefile(git_dir):
                return True
            if _repository(git_dir, deadline).samefile(git_dir):
                return False
    except NotGitRoot:
        if _is_in_no_checkout(folder):
            return False
    except (OSError, ValueError):
        pass
    raise HostUnavailable("opencode_unclear")


def _repository(folder: str, deadline: float) -> Path:
    return Path(git(Path(folder), "rev-parse", "--path-format=absolute", "--git-common-dir", deadline=deadline))


def _is_nearest(repository: Path, folder: str) -> bool:
    """Whether Git answered for the first repository at or above the folder."""
    place = Path(folder).resolve(strict=True)
    for above in (place, *place.parents):
        own = above / ".git"
        if _is_there(own):
            if own.is_file():
                # A linked worktree or a submodule. Git never passes over this file: it follows it or fails.
                return True
            # Git ignores an empty folder of this name, and nothing in it can be damaged.
            if any(own.iterdir()):
                return own.samefile(repository)
        if _is_bare(above):
            return above.samefile(repository)
    return False


def _is_bare(folder: Path) -> bool:
    return _is_there(folder / "HEAD") and _is_there(folder / "objects")


def _is_in_no_checkout(folder: str) -> bool:
    """Whether the folder is gone, or neither it nor one above it holds anything that Git would open."""
    try:
        place = Path(folder).resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, RuntimeError, ValueError):
        return False
    try:
        return not any(_is_there(above / ".git") or _is_bare(above) for above in (place, *place.parents))
    except OSError:
        return False


def _is_there(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


class OpenCode:
    """Run the few commands that read one chat or send it one notice, one at a time, each within the guard."""

    def __init__(self, path_file: Path, folder: Path) -> None:
        self._path_file = path_file
        self._folder = folder
        self._one_at_a_time = Lock()
        self._checked: _Program | None = None

    def look(self, chat_id: str, notice_id: str | None = None, *, seconds: float = _LOOK_SECONDS) -> ChatLook:
        """Read one chat, or raise ``HostUnavailable``. Never call this inside a store transaction."""
        if not is_chat_id(chat_id):
            raise ValueError("Expected a chat id")
        with self._alone(seconds) as deadline:
            program, pid = self._service(deadline)
            chat = self._answer(program, "session.get", "--param", f"sessionID={chat_id}", deadline=deadline).get("data")
            look = _read_chat(chat, chat_id, pid)
            if notice_id is not None:
                look = replace(look, notice=self._notice(program, chat_id, notice_id, deadline))
            # Only a stopped chat needs this, and it comes last, so that it cannot cost the look its other answers.
            if not look.was_interrupted:
                return look
            runs = self._runs(program, chat_id, deadline)
            return replace(look, runs_again=runs, asks_person=runs is True and self._asks(program, chat_id, deadline))

    def send(self, chat_id: str, notice_id: str, text: str) -> SendResult:
        """Put one notice into a chat, right after a look. Never send the same id twice: that can start a stopped chat."""
        body = json.dumps(
            {"id": notice_id, "text": text, "description": _LABEL, "delivery": "queue"}, separators=(",", ":"))
        ran = False
        try:
            # Another request may be in the middle of its look.
            with self._alone(_LOOK_SECONDS + _COMMAND_SECONDS) as deadline:
                program = self._program(deadline)
                ran = True
                code, answer = self._reply(
                    program, "session.synthetic", "--param", f"sessionID={chat_id}", "--data", body, deadline=deadline)
        except HostUnavailable:
            return "unknown" if ran else "refused"
        if code != 0:
            return "refused" if answer.get("_tag") in _REFUSALS else "unknown"
        item = answer.get("data")
        accepted = isinstance(item, dict) and (item.get("id"), item.get("sessionID")) == (notice_id, chat_id)
        return "accepted" if accepted else "unknown"

    @contextmanager
    def _alone(self, seconds: float) -> Iterator[float]:
        deadline = monotonic() + seconds
        if not self._one_at_a_time.acquire(timeout=max(0.0, seconds)):
            raise HostUnavailable("opencode_busy")
        try:
            yield deadline
        finally:
            self._one_at_a_time.release()

    def _service(self, deadline: float) -> tuple[_Program, int]:
        """Check the program and its service, and return the service's process id."""
        program = self._program(deadline)
        # This command never starts a service, so it comes before those that could.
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
        return program, pid

    def _runs(self, program: _Program, chat_id: str, deadline: float) -> bool | None:
        """Whether a turn runs in this chat now, or None when OpenCode does not say.

        The times in the chat do not tell: the service 2.1.4 shows no start of a turn. The answer names every
        running chat of the service and nothing else, and the board keeps none of the others.
        """
        try:
            running = self._answer(program, "session.active", deadline=deadline).get("data")
        except HostUnavailable:
            return None
        return chat_id in running if isinstance(running, dict) else None

    def _asks(self, program: _Program, chat_id: str, deadline: float) -> bool:
        """Whether OpenCode lists an open permission or question for this chat. What it asks can quote the chat and is not read."""
        for operation in ("session.permission.list", "session.form.list"):
            try:
                waiting = self._answer(program, operation, "--param", f"sessionID={chat_id}", deadline=deadline).get("data")
            except HostUnavailable:
                continue
            if isinstance(waiting, list) and waiting:
                return True
        return False

    def _notice(self, program: _Program, chat_id: str, notice_id: str, deadline: float) -> NoticeState:
        chat = f"sessionID={chat_id}"
        # The queue first. In the other order a notice that is delivered between the two calls would seem lost.
        waiting = self._answer(program, "session.inbox.list", "--param", chat, deadline=deadline).get("data")
        if not isinstance(waiting, list):
            raise HostUnavailable("opencode_unclear")
        if any(isinstance(item, dict) and item.get("id") == notice_id for item in waiting):
            return "queued"
        code, answer = self._reply(
            program, "session.message.get", "--param", chat, "--param", f"messageID={notice_id}", deadline=deadline)
        if code != 0:
            if answer.get("_tag") != "MessageNotFoundError":
                raise HostUnavailable(_refusal(answer))
            return "missing"
        message = answer.get("data")
        if not isinstance(message, dict) or message.get("id") != notice_id:
            raise HostUnavailable("opencode_unclear")
        return "delivered"

    def _program(self, deadline: float) -> _Program:
        if sys.platform != "darwin" or not os.access(_SANDBOX, os.X_OK):
            raise HostUnavailable("opencode_guard")
        path = self._find()
        try:
            info = path.stat()
        except OSError as error:
            raise HostUnavailable("opencode_unclear" if error.errno in NO_ROOM else "opencode_missing") from None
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
        try:
            if is_named(self._path_file):
                # The owner's own choice decides. A bad one is an error and never falls through.
                chosen = configured_path(self._path_file)
            else:
                chosen = next((place for place in _PLACES if is_present(place)), None)
            path = trusted_executable(chosen) if chosen is not None else None
        except NoRoom:
            raise HostUnavailable("opencode_unclear") from None
        if path is None:
            raise HostUnavailable("opencode_missing")
        return path

    def _test_guard(self, deadline: float) -> None:
        code, output = self._run(_Program(Path("/bin/sh"), ()), "-c", _SELF_TEST, deadline=deadline)
        if code == 0 or output != b"refused\n":
            raise HostUnavailable("opencode_guard")

    def _answer(self, program: _Program, *arguments: str, deadline: float) -> dict[str, object]:
        code, answer = self._reply(program, *arguments, deadline=deadline)
        if code != 0:
            raise HostUnavailable(_refusal(answer))
        return answer

    def _reply(self, program: _Program, *arguments: str, deadline: float) -> tuple[int, dict[str, object]]:
        code, output = self._run(program, "api", *arguments, deadline=deadline)
        # A refusal is one line of JSON. Only its tag is read, because the rest can quote the chat.
        lines = output.splitlines()
        try:
            answer = json.loads(output if code == 0 or not lines else lines[0])
        except (ValueError, RecursionError):
            raise HostUnavailable("opencode_unclear") from None
        if not isinstance(answer, dict):
            raise HostUnavailable("opencode_unclear")
        return code, answer

    def _run(self, program: _Program, *arguments: str, deadline: float) -> tuple[int, bytes]:
        environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
        started = monotonic()
        until = min(deadline, started + _COMMAND_SECONDS)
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
            # A command that had its full time shows a service that hangs. One that was cut short shows nothing.
            raise HostUnavailable("opencode_stopped" if until - started >= _COMMAND_SECONDS else "opencode_busy") from None
        finally:
            if process.returncode is None:
                # Only the group that this call made. The process is not reaped yet, so its id is still its own.
                with suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1.0)


def _refusal(answer: dict[str, object]) -> Reason:
    return "opencode_gone" if answer.get("_tag") == "SessionNotFoundError" else "opencode_unclear"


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
        # A new chat has no title yet.
        times, place, title = chat.get("time"), chat.get("location"), chat.get("title", "")
        folder = place.get("directory") if isinstance(place, dict) else None
        if isinstance(times, dict) and isinstance(title, str) and isinstance(folder, str) and os.path.isabs(folder):
            return ChatLook(
                pid, chat.get("parentID") is not None, times.get("archived") is not None, title, folder,
                was_interrupted=chat.get("outcome") == "interrupted", has_open_revert=chat.get("revert") is not None,
            )
    raise HostUnavailable("opencode_unclear")
