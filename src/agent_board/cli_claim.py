"""CLI for `task claim` and `task assign`: each reads the handoff, then picks one action by state.

`task claim` (spec 3.2) claims a ready task, checks and renews the caller's own claim, or recovers
the caller's own stale claim from the same checkout. `task assign` (spec 3.1) sends what the
caller saw as a compare-and-set and lets the store route ready, stale and team changes. Every
success line starts with the action taken.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from . import cli_identity, cli_review, cli_worktrees
from .client import Client, InvalidResponse, Unreachable
from .errors import AlreadyClaimed, BoardError, InvalidInput, InvalidTransition, NotAllowed
from .paths import LocalFiles, Paths
from .store_identity import Session, canonical_name, window
from .store_common import worktree_contains

if TYPE_CHECKING:
    from .cli import _Output, _Session

_CLOSED = frozenset({"done", "cancelled"})
_CLAIM_ID = re.compile(r"c-[1-9][0-9]*")


def claim(args: argparse.Namespace, session: _Session, output: _Output) -> int:
    """Run the one claim action the visible state allows, or refuse with its reason."""
    from .cli import _claim_line, _text

    handoff = session.task_request("GET", args.task, "handoff", claim_id=session.claim_id(args.task))
    if handoff.get("task_id") != args.task:
        raise InvalidResponse()
    state = _text(handoff, "state")
    mine = handoff.get("builder") == _text(session.identity(), "name")
    if state in _CLOSED:
        raise InvalidTransition()
    if state == "stale":
        if not mine:
            raise NotAllowed("Another builder's claim is stale", why="stale_other")
        _reclaim(args, session, output, handoff)
        return 0
    held = handoff.get("claim_id")
    if args.worktree is not None or args.new_worktree:
        # A replay with the same cause returns the claim it made the first time, so it reads the same.
        recorded, action = cli_worktrees.acquire(args, session), "claimed"
        session.save(recorded)
    elif state == "ready":
        raise InvalidInput("A fresh claim needs a checkout", why="checkout_required")
    elif held is not None and not mine:
        raise AlreadyClaimed()
    else:
        recorded, action = session.check_claim(args.task), "checked"
    output.show({**recorded, "action": action}, f"{action} {_claim_line(recorded)}")
    return 0


def _recovery_root(args: argparse.Namespace, handoff: dict[str, object]) -> str:
    """Return the old checkout's root when the caller recovers from inside it, else refuse."""
    worktree = handoff.get("worktree")
    start = Path(args.worktree) if args.worktree is not None else Path.cwd()
    if not args.new_worktree and isinstance(worktree, str) and worktree_contains(worktree, start):
        return worktree
    raise NotAllowed("Recover from the checkout you used", why="reclaim_same_checkout")


def _reclaim(args: argparse.Namespace, session: _Session, output: _Output, handoff: dict[str, object]) -> None:
    """Recover the observed stale claim once, install its new window and rebind the host window."""
    from .cli import _Session, _claim_line, _record, _text

    previous = handoff.get("claim_id")
    if not isinstance(previous, str):
        raise InvalidResponse()
    root = _recovery_root(args, handoff)
    if not getattr(args, "explicit_selector", False):
        raise cli_identity.ExplicitIdentity(reason="reclaim_requires_selector")
    identity = session.identity()
    actor = _text(identity, "name")
    old = f"{actor}@{_text(identity, 'handle')}"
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
        claimed = {key: recorded.get(key) for key in ("id", "task_id", "agent", "worktree", "lease_until")}
        if (replacement.name != actor or not replacement.secret or claimed["agent"] != actor
                or claimed["task_id"] != args.task or claimed["worktree"] != root or claimed["id"] == previous
                or not _CLAIM_ID.fullmatch(_text(claimed, "id"))
                or type(claimed["lease_until"]) not in (float, int)):
            raise InvalidResponse()
        paths.save_session(replacement)
        _Session(Client(paths.socket, replacement), paths).save(claimed)
    except BoardError as error:
        error.details["reclaim_lost"] = True
        raise
    except OSError as error:
        raise LocalFiles(reclaim_lost=True) from error
    prefix = f"board --as {selector}"
    public = {"name": actor, "handle": replacement.handle, "prefix": prefix}
    output.show({"action": "reclaimed", "claim": claimed, "session": public},
                f"reclaimed {_claim_line(claimed)}\n{prefix}")
    rebind(output, paths, old, replacement)


def rebind(output: _Output, paths: Paths, old: str, new: Session) -> None:
    """Point this host window's entry at the new session; warn with the stable code when skipped."""
    code = cli_identity.rebind_window(os.environ, paths, old, new)
    if code is not None:
        warning = f"Window rebinding skipped ({code}). Save the selector printed above."
        output.show({"warning": warning, "code": code}, f"Warning: {warning}", stream=sys.stderr)


def assign(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Route the task by the state the caller saw, and return the event with the action named."""
    from .cli import _text

    if args.reviewer is not None and "," in args.reviewer:
        if args.cause is not None:
            # The pool route does not replay causes yet, so a retry would write a second pool.
            raise InvalidInput("A reviewer pool takes no cause", why="pool_cause")
        members = [canonical_name(name.strip()) for name in args.reviewer.split(",") if name.strip()]
        return {**session.task_request("POST", args.task, "reviewer-pool", members=members), "action": "assigned"}
    if args.restart and args.team is not None:
        raise InvalidInput("--restart keeps the team", why="restart_with_team")
    if args.restart and args.builder is None:
        raise InvalidInput("--restart needs the builder", why="restart_needs_builder")
    if args.team is not None and args.cause is None:
        raise InvalidInput("A team change needs a cause", why="cause_required")
    observed = session.task_request("GET", args.task, "handoff")
    if observed.get("task_id") != args.task:
        raise InvalidResponse()
    held = observed.get("claim_id")
    # The client drops None fields, so expected_claim is sent only when the handoff showed a claim.
    event = session.task_request(
        "POST", args.task, "assign", builder=args.builder, reviewer=args.reviewer, team=args.team, cause=args.cause,
        restart=True if args.restart else None, expected_state=_text(observed, "state"),
        expected_claim=_text(observed, "claim_id") if held is not None else None,
    )
    return {**event, "action": _assign_action(event, args)}


def _assign_action(event: dict[str, object], args: argparse.Namespace) -> str:
    """Name what the store did: a move off a stale claim, a recovery reset, or an assignment."""
    if event.get("type") == "task.move":
        if args.team is not None:
            return "moved"
        return "restarted" if args.restart else "handed over"
    data = event.get("data")
    if isinstance(data, dict) and data.get("recovery") == "reset":
        return "recovery reset"
    return "assigned"


def assign_line(event: dict[str, object]) -> str:
    """Render the assignment result with the action first."""
    from .cli import _event

    body = {key: value for key, value in event.items() if key != "action"}
    return f"{event['action']} {cli_review.line(body) or _event(body)}"
