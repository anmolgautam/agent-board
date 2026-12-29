"""Start and stop the board from the local CLI."""

from contextlib import ExitStack, suppress
from errno import EADDRINUSE
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from time import monotonic, sleep

from . import cli_errors
from .auth import Unauthorized
from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, Busy, InvalidInput, MigrationFailed, NoSession, SchemaNew, SchemaOld, SocketPathTooLong
from .paths import LocalFiles, OwnerFilePermissions, Paths
from .server import serve
from .store_identity import Session
from .web_startup import DEFAULT_PORT, OWNER_READY_SECONDS, PortInUse, WebRuntimeStartFailed, WebStartupReason

_STOP_SECONDS = 5.0
_CHECK_SECONDS = 0.05
_STARTUP_FD_ENV = "_AGENT_BOARD_STARTUP_STATUS_FD"
_STARTUP_REPORT_BYTES = 512
_CAPACITY_STARTUP_EXIT = 25
_PORT_IN_USE_EXIT = 26
# Exit statuses for the other known reasons. A lost start race (board_running) is not one: the winner may still open.
_STARTUP_ERRORS: dict[int, type[BoardError]] = {
    27: SchemaNew, 28: SchemaOld, 29: MigrationFailed, 30: SocketPathTooLong, 31: LocalFiles, 32: OwnerFilePermissions,
}
# Environment variables that agent harnesses (or an inherited board window) set in the shells they run.
AGENT_MARKERS = (
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT", "OPENCODE_SESSION_ID", "BOARD_AS",
)


def _reachable(client: Client, deadline: float) -> bool:
    try:
        client.request("GET", "/whoami", deadline=min(deadline, monotonic() + 0.25))
    except Unauthorized:
        return True
    except Unreachable:
        return False
    return True


def _spawn(paths: Paths, startup_fd: int) -> subprocess.Popen[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]),
               BOARD_HOME=str(paths.home.absolute()), BOARD_STATE=str(paths.state.absolute()))
    env[_STARTUP_FD_ENV] = str(startup_fd)
    with paths.detached_log() as log:
        return subprocess.Popen(
            [sys.executable, "-P", "-s", "-m", "agent_board.cli_lifecycle"],
            cwd=paths.state.resolve(), env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            pass_fds=(startup_fd,),
            start_new_session=True,
        )


def _capacity_startup_error(fd: int) -> InvalidInput | None:
    try:
        data = os.read(fd, _STARTUP_REPORT_BYTES + 1)
        if len(data) > _STARTUP_REPORT_BYTES:
            return None
        report = json.loads(data)
    except (OSError, ValueError):
        return None
    if isinstance(report, dict) and (details := cli_errors.capacity_details(report)) is not None:
        return InvalidInput("Invalid startup capacity", **details)
    return None


def _ensure_listener(paths: Paths) -> None:
    deadline = monotonic() + OWNER_READY_SECONDS
    probe = Client(paths.socket)
    if _reachable(probe, deadline):
        return
    read_fd, write_fd = os.pipe()
    with ExitStack() as cleanup:
        cleanup.callback(os.close, read_fd)
        try:
            os.set_blocking(read_fd, False)
            child = _spawn(paths, write_fd)
        finally:
            os.close(write_fd)
        while monotonic() < deadline:
            if _reachable(probe, deadline):
                return
            # A concurrent starter may have won the locks but not yet opened its socket.
            status = child.poll()
            if status == _CAPACITY_STARTUP_EXIT and (error := _capacity_startup_error(read_fd)) is not None:
                raise error
            if status == _PORT_IN_USE_EXIT:
                raise PortInUse(port=DEFAULT_PORT)
            if status in _STARTUP_ERRORS:
                raise _STARTUP_ERRORS[status]()
            if status is not None:
                try:
                    reason = WebStartupReason(status)
                except ValueError:
                    pass
                else:
                    raise WebRuntimeStartFailed(reason)
            sleep(_CHECK_SECONDS)
    raise Unreachable(log=str(paths.logfile.absolute()))


def _text(result: dict[str, object], name: str) -> str:
    value = result.get(name)
    if not isinstance(value, str):
        raise InvalidResponse()
    return value


def owner_terminal() -> bool:
    """Report whether a person, not an agent, is at an interactive terminal outside any agent harness."""
    if any(marker in os.environ for marker in AGENT_MARKERS):
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


def _require_owner_terminal() -> None:
    """Refuse the owner-only commands from an agent window or a script without a terminal."""
    if not owner_terminal():
        # cli_owner imports this module at load time; the error class is only needed on refusal.
        from .cli_owner import OwnerTerminalOnly

        raise OwnerTerminalOnly()


def start(paths: Paths) -> None:
    """Start or confirm the detached local service."""
    _ensure_listener(paths)


def up(
    paths: Paths, selected: str | None, *, name: str | None, kind: str | None, tool: str | None = None,
    role: str | None = None, focus: str | None = None,
    channel: str | None, branch: str | None,
) -> dict[str, object]:
    """Support legacy registration without returning browser credentials."""
    from .store_repo import Repository, exclude_board

    repo = Repository.inspect(Path.cwd())
    proof = paths.read_session(selected) if selected is not None else None
    if proof is None:
        paths.prepare_sessions()
    _ensure_listener(paths)
    result = Client(paths.socket, proof).request(
        "POST", "/up", name=name, kind=kind, tool=tool, role=role, focus=focus, channel=channel, branch=branch,
        current_branch=repo.branch, git_dir=str(repo.git_dir), repo=str(repo.root),
    )
    if proof is None:
        paths.save_session(Session(_text(result, "name"), _text(result, "handle"), _text(result, "secret")))
    for field in ("secret", "login_url", "code"):
        result.pop(field, None)
    result["exclude_added"] = exclude_board(repo)
    return result


def attach(paths: Paths, selected: str, *, branch: str | None, channel: str | None) -> dict[str, object]:
    """Bind the lead's channel to the current repository; never issues a window or login key.

    Owner only: the owner names the lead window with --as from an interactive terminal.
    """
    _require_owner_terminal()
    from .store_repo import Repository, exclude_board

    repo = Repository.inspect(Path.cwd())
    proof = paths.read_session(selected)
    result = Client(paths.socket, proof).request(
        "POST", "/up", attach=True, channel=channel, branch=branch,
        current_branch=repo.branch, git_dir=str(repo.git_dir), repo=str(repo.root),
    )
    result["exclude_added"] = exclude_board(repo)
    return result


def format_attach(result: dict[str, object]) -> str:
    """Render the attach reply."""
    lines = [f"Channel {_text(result, 'channel')} attached on branch {_text(result, 'branch')}"]
    if not result["exclude_added"]:
        lines.append("Add .board/ to .git/info/exclude")
    return _printable(lines)


def format_up(result: dict[str, object]) -> str:
    """Render the legacy binding reply without its window credential."""
    name, handle = _text(result, "name"), _text(result, "handle")
    channel, lead = _text(result, "channel"), _text(result, "lead")
    lines = [f"board --as {name}@{handle}", f"Lead: {lead}"]
    if "login_hint" in result:
        lines.append(_text(result, "login_hint"))
    if name == lead:
        lines.extend((
            f"Leads room: {result['room_id']}",
            f"Use the agent-board skill and join the agent board, channel {channel}",
        ))
    if not result["exclude_added"]:
        lines.append("Add .board/ to .git/info/exclude")
    return _printable(lines)


def _printable(lines: list[str]) -> str:
    return "\n".join("".join(ch if ch.isprintable() else " " for ch in line) for line in lines)


def down(paths: Paths, selected: str | None, *, owner: Client | None = None) -> dict[str, object]:
    """Request an authenticated shutdown and wait for the listener to close."""
    if owner is None:
        _require_owner_terminal()
        if selected is None:
            raise NoSession()
        owner = Client(paths.socket, paths.read_session(selected))
    try:
        socket_identity = paths.socket.stat()
    except FileNotFoundError:
        raise Unreachable(socket_absent=True) from None
    result = owner.request("POST", "/down")
    deadline = monotonic() + _STOP_SECONDS
    while monotonic() < deadline:
        try:
            current = paths.socket.stat()
        except FileNotFoundError:
            return result
        if (current.st_dev, current.st_ino) != (socket_identity.st_dev, socket_identity.st_ino):
            return result
        sleep(_CHECK_SECONDS)
    raise Busy()


def _startup_report_fd() -> int | None:
    raw = os.environ.pop(_STARTUP_FD_ENV, "")
    if not 0 < len(raw) <= 10 or not raw.isascii() or not raw.isdecimal():
        return None
    fd = int(raw)
    if not 3 <= fd <= 2**31 - 1:
        return None
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return None
    except OSError:
        return None
    try:
        os.set_inheritable(fd, False)
        os.set_blocking(fd, False)
    except OSError:
        with suppress(OSError):
            os.close(fd)
        return None
    return fd


def _startup_exit(kind: type[BoardError]) -> int:
    return next((status for status, known in _STARTUP_ERRORS.items() if known is kind), 3)


def _detached() -> int:
    paths = Paths()
    fd = _startup_report_fd()

    def close_report() -> None:
        nonlocal fd
        if fd is not None:
            original, fd = fd, None
            with suppress(OSError):
                os.close(original)

    try:
        paths.prepare_home()
        if fd is None:
            serve(paths.db, detached=True)
        else:
            serve(paths.db, detached=True, on_ready=close_report)
    except WebRuntimeStartFailed as error:
        print(f"{error.code}: {error.reason.code}", file=sys.stderr)
        return error.reason.value
    except BoardError as error:
        if isinstance(error, InvalidInput) and (details := cli_errors.capacity_details(error.details)) is not None:
            print(cli_errors.fix_line(error, None), file=sys.stderr)
            if fd is not None:
                # One record small enough for an atomic write to this private pipe.
                data = json.dumps(details, separators=(",", ":")).encode("ascii")
                if len(data) <= _STARTUP_REPORT_BYTES:
                    with suppress(OSError):
                        os.write(fd, data)
                        return _CAPACITY_STARTUP_EXIT
            return 3
        print(error.code, file=sys.stderr)
        return _startup_exit(type(error))
    except OSError as error:
        if error.errno == EADDRINUSE:
            print(cli_errors.fix_line(PortInUse(port=DEFAULT_PORT), None), file=sys.stderr)
            return _PORT_IN_USE_EXIT
        print("local_files", file=sys.stderr)
        return _startup_exit(LocalFiles)
    finally:
        close_report()
    return 0


if __name__ == "__main__":
    sys.exit(_detached())
