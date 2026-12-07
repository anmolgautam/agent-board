"""CLI task mutations and display helpers."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
from typing import TYPE_CHECKING

from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, ClaimChanged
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


def reclaim(session: _Session, args: argparse.Namespace, output: _Output) -> None:
    """Recover the observed stale claim once and install its replacement window."""
    from .cli import _Session, _claim_line, _record, _text

    actor = _text(session.identity(), "name")
    handoff = session.task_request("GET", args.task, "handoff")
    previous = handoff.get("claim_id")
    if handoff.get("state") != "stale" or not isinstance(previous, str):
        raise ClaimChanged()
    root = str(Path.cwd().resolve())
    paths = session.paths
    paths.prepare_sessions()
    try:
        result = session.task_request("POST", args.task, "reclaim", worktree=root, from_claim=previous,
                                      cause=args.cause)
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
        active = _Session(Client(paths.socket, replacement), paths)
        active.save(claim)
        active.check_claim(args.task)
    except BoardError as error:
        error.details["reclaim_lost"] = True
        raise
    except OSError as error:
        raise LocalFiles(reclaim_lost=True) from error
    prefix = f"board --as {selector}"
    public = {"name": actor, "handle": replacement.handle, "prefix": prefix}
    output.show({"claim": claim, "session": public}, f"{_claim_line(claim)}\n{prefix}")


def findings_rounds(record: dict[str, object]) -> int | None:
    """Read and validate the optional count of findings rounds."""
    if "findings_rounds" not in record:
        return None
    count = record["findings_rounds"]
    if type(count) is not int or count < 0:
        raise InvalidResponse()
    return count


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
