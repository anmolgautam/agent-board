"""Start and stop the board from the local CLI."""

import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

from .auth import Unauthorized
from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, Busy, NoSession
from .paths import Paths
from .server import serve
from .store_identity import Session
from .web_startup import OWNER_READY_SECONDS, WebRuntimeStartFailed, WebStartupReason

_STOP_SECONDS = 5.0
_CHECK_SECONDS = 0.05
# Environment variables that agent harnesses (or an inherited board window) set in the shells they run.
AGENT_MARKERS = (
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT", "BOARD_AS",
)


def _reachable(client: Client, deadline: float) -> bool:
    try:
        client.request("GET", "/whoami", deadline=min(deadline, monotonic() + 0.25))
    except Unauthorized:
        return True
    except Unreachable:
        return False
    return True


def _spawn(paths: Paths) -> subprocess.Popen[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]),
               BOARD_HOME=str(paths.home.absolute()), BOARD_STATE=str(paths.state.absolute()))
    with paths.detached_log() as log:
        return subprocess.Popen(
            [sys.executable, "-P", "-s", "-m", "agent_board.cli_lifecycle"],
            cwd=paths.state.resolve(), env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def _ensure_listener(paths: Paths) -> None:
    deadline = monotonic() + OWNER_READY_SECONDS
    probe = Client(paths.socket)
    if _reachable(probe, deadline):
        return
    child = _spawn(paths)
    while monotonic() < deadline:
        if _reachable(probe, deadline):
            return
        # A concurrent starter may have won the locks but not yet opened its socket.
        status = child.poll()
        if status is not None:
            try:
                reason = WebStartupReason(status)
            except ValueError:
                pass
            else:
                raise WebRuntimeStartFailed(reason)
        sleep(_CHECK_SECONDS)
    raise Unreachable()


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


def _detached() -> int:
    paths = Paths()
    try:
        paths.prepare_home()
        serve(paths.db, detached=True)
    except WebRuntimeStartFailed as error:
        print(f"{error.code}: {error.reason.code}", file=sys.stderr)
        return error.reason.value
    except BoardError as error:
        print(error.code, file=sys.stderr)
        return 3
    except OSError:
        print("local_files", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(_detached())
