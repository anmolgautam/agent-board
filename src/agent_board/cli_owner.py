"""Terminal-only owner commands."""

import argparse
from collections.abc import Callable
import re
import subprocess
import termios
from urllib.parse import urlsplit

from . import cli_lifecycle, program_rights
from .auth import Unauthorized
from .client import Client, InvalidResponse
from .errors import BoardError, NotFound
from .next_steps import codex_wake_off
from .paths import Paths

_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?")
_CODE = re.compile(r"[A-Za-z0-9_-]{16,128}")
_MAX_ANSWER = 256


class OwnerTerminalOnly(BoardError):
    """The owner command needs an interactive terminal outside agent harnesses."""

    code = "owner_terminal_only"


class OwnerRefused(BoardError):
    """The listener could not authorize an owner-terminal request."""

    code = "owner_refused"


class BrowserOpenFailed(BoardError):
    """The local browser could not be launched."""

    code = "browser_open_failed"


def require_terminal(selected: str | None) -> None:
    """Refuse owner operations while a window is selected or an agent marker is set."""
    if selected is not None or not cli_lifecycle.owner_terminal():
        raise OwnerTerminalOnly()


def owner_operation(
    paths: Paths, selected: str | None, action: Callable[[Client], dict[str, object]],
) -> dict[str, object]:
    """Run an owner operation and recover one explicitly refused stale proof."""
    require_terminal(selected)
    pending = paths.pending_owner()
    token = paths.owner_token()
    if not token:
        raise OwnerRefused()
    try:
        return action(Client(paths.socket, owner_token=token))
    except Unauthorized:
        # Only a staged generation observed before the request can justify a retry.
        if pending and pending != token and paths.owner_token() == pending:
            try:
                return action(Client(paths.socket, owner_token=pending))
            except Unauthorized:
                pass
        raise OwnerRefused() from None


def run(args: argparse.Namespace, paths: Paths, selected: str | None) -> tuple[dict[str, object], str] | None:
    """Run a command sent with the owner's credential and return its reply and text; None for any other command."""
    match args.command:
        case "wake" if args.action == "move":
            from . import cli_chat_move

            return cli_chat_move.move_as_owner(args, paths, selected)
        case "wake" if args.action == "resume" or (args.action == "approve" and selected is None):
            from . import cli_pickup  # It imports this module for the terminal check and the question.

            if args.action == "resume":
                return cli_pickup.resume_as_owner(args, paths, selected)
            return cli_pickup.approve_as_owner(paths, args.name)
        case "slot" if args.action == "who" and selected is None and cli_lifecycle.owner_terminal():
            from . import cli_slots

            page = owner_operation(paths, selected, lambda client: cli_slots.who(args, client))
            return page, cli_slots.render_page(page)
        case "slot" if args.action == "release" and args.force:
            result = owner_operation(paths, selected, lambda client: client.request("POST", "/slots/force-release", name=args.name))
            return result, f"Released {args.name}."
        case "attachments":
            from . import cli_show

            result = owner_operation(paths, selected, lambda client: client.request(
                "POST", "/attachments/prune", task=args.task, cursor=args.cursor, confirm=args.confirm,
            ))
            return result, cli_show.prune_plan(result, task=args.task, confirmed=args.confirm is not None, cursor=args.cursor)
    return None


def typed_answer(text: str) -> str | None:
    """Ask as ``typed_line`` does, and take Ctrl-C as no answer."""
    try:
        return typed_line(text)
    except KeyboardInterrupt:
        return None


def typed_line(text: str) -> str | None:
    """Show ``text`` on the controlling terminal and return the line typed after it.

    Standard input, output and arguments are never used, so neither a pipe nor keys typed before
    the question can answer it. End of input or an overlong line returns None. Ctrl-C ends the line and passes through.
    """
    try:
        with open("/dev/tty", "w", encoding="utf-8", errors="replace") as screen, \
                open("/dev/tty", encoding="utf-8", errors="replace") as keys:
            termios.tcflush(keys, termios.TCIFLUSH)
            screen.write(text)
            screen.flush()
            try:
                line = keys.readline(_MAX_ANSWER)
            except KeyboardInterrupt:
                screen.write("\n")
                raise
            if line.endswith("\n"):
                return line[:-1]
            screen.write("\n")
            return None
    except (OSError, termios.error):
        raise OwnerTerminalOnly() from None


def format_attachment_quota(quota: int) -> str:
    """Format the server's byte quota with decimal units."""
    for scale, unit in ((10**9, "GB"), (10**6, "MB"), (10**3, "KB")):
        if quota >= scale:
            return f"Attachment quota: {quota / scale:.1f} {unit}"
    return f"Attachment quota: {quota} B"


def open_board(paths: Paths, selected: str | None, *, rotate: bool = False) -> dict[str, object]:
    """Open one local sign-in and return the facts that the board told about itself."""
    try:
        result = owner_operation(
            paths, selected, lambda client: client.request("POST", "/owner/open", rotate=True if rotate else None),
        )
    except NotFound:
        raise OwnerRefused() from None
    origin, code = result.get("origin"), result.get("code")
    if not isinstance(origin, str) or _ORIGIN.fullmatch(origin) is None:
        raise InvalidResponse()
    if not isinstance(code, str) or _CODE.fullmatch(code) is None:
        raise InvalidResponse()
    try:
        if urlsplit(origin).port == 0:
            raise InvalidResponse()
    except ValueError:
        raise InvalidResponse() from None

    # The system opener receives only the validated local URL, without a shell.
    try:
        subprocess.run(  # noqa: S603
            ["/usr/bin/open", f"{origin}/login?code={code}"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise BrowserOpenFailed() from None

    facts: dict[str, object] = {}
    quota = result.get("attachment_quota_bytes")
    if type(quota) is int and 0 < quota < 2**63:
        facts["attachment_quota_bytes"] = quota
    if codex_wake_off(result.get("codex_wake")) is not None:
        facts["codex_wake"] = result["codex_wake"]
        if result["codex_wake"] == "codex_not_allowed" and (command := program_rights.codex_repair(paths)) is not None:
            facts["codex_repair"] = command
    return facts


def format_opened(facts: dict[str, object]) -> str:
    """Say that the board is open, then one line for each fact the owner should know."""
    lines = ["Opened the board."]
    if isinstance(quota := facts.get("attachment_quota_bytes"), int):
        lines.append(format_attachment_quota(quota))
    if (off := codex_wake_off(facts.get("codex_wake"))) is not None:
        lines.append(f"{off} To repair it, run: {command}" if (command := facts.get("codex_repair")) is not None else off)
    return "\n".join(lines)
