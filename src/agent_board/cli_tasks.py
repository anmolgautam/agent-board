"""CLI task mutations and display helpers."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from . import cli_opencode
from .cli_claim import warn_unrecorded, warn_wake_ended
from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, ClaimChanged, ClaimLost
from .paths import LocalFiles
from .store_identity import Session, window

if TYPE_CHECKING:
    from .cli import _Output, _Session


def move(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Move only the source assignment the lead just observed."""
    from .cli import _field, _record, _text

    observed = session.task_request("GET", args.task, "handoff")
    if _text(observed, "task_id") != args.task:
        raise InvalidResponse()
    last = observed.get("last_move")
    previous = _text(_record(last), "id") if last is not None else None
    return session.task_request(
        "POST", args.task, "move", team=args.team, cause=args.cause, builder=args.builder, reviewer=args.reviewer,
        expected_state=_text(observed, "state"), expected_move=previous,
        expected_claim=_text(observed, "claim_id") if _field(observed, "claim_id") is not None else None,
        expected_team=_text(observed, "team") if _field(observed, "team") is not None else None,
    )


def cancel(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Send the reason and return the recorded cancellation event."""
    return session.task_request("POST", args.task, "cancel", reason=args.reason, cause=args.cause)


def own(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Grant one path using the window's saved claim and the supplied cause."""
    return session.task_request("POST", args.task, "own", claim_id=session.require_claim_id(args.task), path=args.path, cause=args.cause)


def grant(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Record a channel-lead grant. The claim holder is not the actor."""
    return session.task_request("POST", args.task, "grant", path=args.path, cause=args.cause)


def merge(session: _Session, args: argparse.Namespace, output: _Output) -> None:
    """Record a pull request, verify its merge, or confirm a merge manually."""
    from .cli import _event
    from .cli_worktrees import cleanup_hint

    match args.action:
        case "pr":
            event = session.task_request("POST", args.task, "pr", url=args.url, head=args.head)
            output.show(event, _event(event))
        case "merged" | "done":
            fields = ({"merge_sha": args.merge_sha} if args.action == "merged"
                      else {"merged": args.merged, "cause": args.cause})
            event = session.task_request("POST", args.task, args.action, **fields)
            # The task is closed. A failed lookup must not report failure and invite a second close.
            try:
                hint = cleanup_hint(session.task_request("GET", args.task, "handoff"))
                note = hint
            except Exception:  # Nothing after a recorded write may fail the command.
                hint, note = None, f"Could not look up the task worktree. See board handoff {args.task}."
            output.show(event if not hint else {**event, "cleanup": hint},
                        _event(event) + ("\n" + note if note else ""))


def merge_error_hint(error: BoardError, args: argparse.Namespace | None) -> str | None:
    """Explain integration branch errors on the verified merge command."""
    if args is not None and args.command == "task" and args.action == "merged":
        if error.code == "branch_required":
            return "Cannot resolve an integration branch from origin/HEAD, main, or master in the attached repository."
        if error.code == "wrong_branch":
            return "Cannot verify the merge commit is reachable from the integration branch."
    return None


def claim_error_hint(error: BoardError) -> str | None:
    """Say who gives a channel its working branch, when a generated checkout needs one."""
    from .cli import _line

    if error.code == "branch_required" and isinstance(channel := error.details.get("channel"), str):
        return ("This channel has no working branch yet. "
                f"The owner runs board init --channel {_line(channel)} --branch B in their own terminal.")
    return None


def merge_line(kind: str, data: dict[str, object]) -> str:
    """Format the link and head or the merge SHA on the event line."""
    from .cli import _text

    if kind == "task.done":
        return f"merged {_text(data, 'merged_commit')}"
    return f"{_text(data, 'url')} at {_text(data, 'head')}"


def reclaim(session: _Session, args: argparse.Namespace, output: _Output) -> None:
    """Recover the observed stale claim once and install its replacement window."""
    from .cli import _Session, _claim_line, _record, _text

    identity = session.identity()
    actor = _text(identity, "name")
    handoff = session.task_request("GET", args.task, "handoff")
    previous = handoff.get("claim_id")
    if handoff.get("state") != "stale" or not isinstance(previous, str):
        raise ClaimChanged()
    root = str(Path.cwd().resolve())
    paths = session.paths
    paths.prepare_sessions()
    try:
        result = session.task_request("POST", args.task, "reclaim", worktree=root, from_claim=previous,
                                      cause=args.cause, opencode_chat=cli_opencode.chat_for(identity.get("kind"), os.environ))
    except (InvalidResponse, Unreachable) as error:
        error.details["reclaim_lost"] = True
        raise
    try:
        receipt = _record(result.get("session"))
        replacement = Session(_text(receipt, "name"), _text(receipt, "handle"), _text(receipt, "secret"))
        output.hide(replacement.secret)
        selector = f"{replacement.name}@{replacement.handle}"
        window(selector)
        recorded = _record(result.get("claim"))
        claim = {key: recorded.get(key) for key in ("id", "task_id", "agent", "worktree", "lease_until")}
        if (replacement.name != actor or not replacement.secret or claim["agent"] != actor
                or claim["task_id"] != args.task or claim["worktree"] != root or claim["id"] == previous
                or not re.fullmatch(r"c-[1-9][0-9]*", _text(claim, "id"))
                or type(claim["lease_until"]) not in (float, int)):
            raise InvalidResponse()
        paths.save_session(replacement)
    except BoardError as error:
        error.details["reclaim_lost"] = True
        raise
    except OSError as error:
        raise LocalFiles(reclaim_lost=True) from error
    prefix = f"board --as {selector}"
    public = {"name": actor, "handle": replacement.handle, "prefix": prefix}
    active = _Session(Client(paths.socket, replacement), paths)
    # The claim and the new window are recorded. Only a lost claim may still fail the command.
    saved, unchecked = False, None
    try:
        saved = active.save(claim)
        if saved:  # Otherwise the file holds another claim, which a check would test and could forget.
            active.check_claim(args.task)
    except ClaimLost as error:
        error.details["reclaim_lost"] = True
        raise
    except BoardError as error:
        unchecked = error.code
    except OSError:
        unchecked = LocalFiles.code
    output.show({"claim": claim, "session": public}, f"{_claim_line(claim)}\n{prefix}")
    if not saved:
        warn_unrecorded(output, args.task, prefix)
    elif unchecked:
        warning = f"The claim is yours and recorded, but it could not be checked ({unchecked})."
        output.show({"warning": warning, "code": unchecked}, f"Warning: {warning}", stream=sys.stderr)
    warn_wake_ended(output, active.client, prefix)


def findings_rounds(record: dict[str, object]) -> int | None:
    """Read and validate the optional count of findings rounds."""
    if "findings_rounds" not in record:
        return None
    count = record["findings_rounds"]
    if type(count) is not int or count < 0:
        raise InvalidResponse()
    return count


def open_review_line(handoff: dict[str, object]) -> str | None:
    """Name the review request that still waits for a verdict."""
    request = handoff.get("review_request_id")
    waiting = handoff.get("current_verdict") is None and handoff.get("state") in {"in_review", "blocked_owner"}
    return f"Open review request {request}" if waiting and isinstance(request, str) else None


def move_line(data: dict[str, object]) -> str:
    """Show the destination and continuation in one line."""
    from .cli import _line, _text

    text = (f"{_line(data.get('old_team') or '-')} -> {_line(_text(data, 'team'))} | "
            f"builder {_line(data.get('builder') or '-')} | reviewer {_line(data.get('reviewer') or '-')}")
    if data.get("retired_claim"):
        text += f" | retired {_line(data['retired_claim'])}"
    if data.get("head"):
        text += f" | continuation {_line(data['head'])}"
    return text
