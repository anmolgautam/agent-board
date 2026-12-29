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

from . import cli_identity, cli_opencode, cli_review, cli_worktrees
from .client import Client, InvalidResponse, Unreachable
from .errors import AlreadyClaimed, BoardError, CauseReused, InvalidInput, InvalidTransition, NotAllowed, WorktreeMismatch
from .paths import LocalFiles, Paths
from .store_identity import Session, canonical_name, window
from .store_common import MAX_PAGE_SIZE, _id_number, worktree_contains

if TYPE_CHECKING:
    from .cli import _Output, _Session

_CLOSED = frozenset({"done", "cancelled"})
_CLAIM_ID = re.compile(r"c-[1-9][0-9]*")
_SECRET = re.compile(r"[0-9a-f]{64}")  # The format read_session accepts.


def claim(args: argparse.Namespace, session: _Session, output: _Output) -> int:
    """Run the one claim action the visible state allows, or refuse with its reason."""
    from .cli import _claim_line, _text

    handoff = cli_worktrees.read_handoff(session, args.task)
    actor = _text(session.identity(), "name")
    if args.new_worktree and handoff.get("state") == "ready" and handoff.get("claim_id") is None:
        # A named claim may have won since the first read. Route the newest snapshot before Git.
        handoff = cli_worktrees.read_handoff(session, args.task)
    state = _text(handoff, "state")
    mine = handoff.get("builder") == actor
    if state in _CLOSED:
        raise InvalidTransition()
    if state == "stale" and not mine:
        raise NotAllowed("Another builder's claim is stale", why="stale_other")
    held = handoff.get("claim_id")
    checkout = args.worktree is not None or args.new_worktree
    saved = True
    if held is not None and not mine:
        raise AlreadyClaimed()
    recorded = _replayed(args, session, handoff, actor)
    if recorded is not None:
        action = "claimed"
    elif state == "stale":
        return _reclaim(args, session, output, handoff)
    elif isinstance(held, str):
        recorded, action = _check(args, session, held), "checked"
    elif state != "ready":
        if checkout:
            # Nothing to claim or check (for example blocked on the owner), and no checkout is made.
            raise InvalidTransition()
        recorded, action = session.check_claim(args.task), "checked"
    elif not checkout:
        raise InvalidInput("A fresh claim needs a checkout", why="checkout_required")
    else:
        recorded, action = cli_worktrees.acquire(args, session, handoff=handoff), "claimed"
        saved = session.save(recorded)
    output.show({**recorded, "action": action}, f"{action} {_claim_line(recorded)}")
    if not saved:
        warn_unrecorded(output, args.task)
    return 0


def _acquisition_event(session: _Session, task: str, actor: str, cause: str) -> dict[str, object] | None:
    """Find the caller's acquisition receipt, paging back only as far as the cause."""
    from .cli import _records, _text

    cause_number = _id_number(cause, "e-")
    before = None
    while True:
        page = session.task_request("GET", task, "thread", limit=MAX_PAGE_SIZE, before=before)
        events = _records(page.get("events"))
        for event in reversed(events):
            if (event.get("author") == actor and event.get("cause") == cause
                    and event.get("type") in ("claim", "takeover", "claim.reclaimed")):
                return event
        if len(events) < MAX_PAGE_SIZE:
            return None
        cursor = _text(events[0], "id")
        number = _id_number(cursor, "e-")
        if before is not None and number >= _id_number(before, "e-"):
            raise InvalidResponse()
        if number <= cause_number:
            return None
        before = cursor


def _replayed(
    args: argparse.Namespace, session: _Session, handoff: dict[str, object], actor: str,
) -> dict[str, object] | None:
    """Return an exact fresh acquisition receipt, refuse a different use, or return None for an unused cause."""
    from .cli import _field, _record, _text

    if args.cause is None:
        return None
    event = _acquisition_event(session, args.task, actor, args.cause)
    if event is None:
        return None
    data = _record(event.get("data"))
    root = _text(data, "worktree")
    claim_id = _text(data, "claim_id")
    held = handoff.get("claim_id")
    same_checkout = (args.new_worktree if data.get("generated")
                     else args.worktree is not None and _same_directory(args.worktree, root))
    fresh = event.get("type") == "claim" and handoff.get("reclaimed_from") is None and handoff.get("previous_claim") is None
    if fresh and held in (None, claim_id) and same_checkout:
        return {"id": claim_id, "task_id": _text(event, "task_id"), "agent": _text(data, "agent"),
                "worktree": root, "lease_until": _field(data, "lease_until")}
    if held is not None and not worktree_contains(_text(handoff, "worktree"), Path.cwd()):
        raise WorktreeMismatch()
    raise CauseReused()


def _same_directory(path: str, root: str) -> bool:
    """Match the recorded root itself by file identity, so a case-only spelling difference still matches."""
    try:
        return os.path.samefile(path, root)
    except OSError:
        return False


def _check(args: argparse.Namespace, session: _Session, held: str) -> dict[str, object]:
    """Check and renew the caller's own claim without creating a checkout; restore a lost claim file."""
    from .cli import _text

    unsaved = session.saved_claim(args.task) is None
    if unsaved or args.worktree is not None:
        status = session.task_request("POST", args.task, "claim/status", claim_id=held)
        named = [Path(args.worktree).absolute()] if args.worktree is not None else []
        if not all(worktree_contains(_text(status, "worktree"), path) for path in [Path.cwd(), *named]):
            raise WorktreeMismatch()
        if unsaved:
            session.save(status)
    return session.check_claim(args.task)


def _recovery_root(args: argparse.Namespace, handoff: dict[str, object]) -> str:
    """Return the old checkout's root when the caller recovers from inside it, else refuse."""
    worktree = handoff.get("worktree")
    # The caller's own directory decides; a supplied --worktree must name the same checkout too.
    starts = [Path.cwd()] + ([Path(args.worktree).absolute()] if args.worktree is not None else [])
    if (not args.new_worktree and isinstance(worktree, str)
            and all(worktree_contains(worktree, start) for start in starts)):
        return worktree
    raise NotAllowed("Recover from the checkout you used", why="reclaim_same_checkout")


def _reclaim(args: argparse.Namespace, session: _Session, output: _Output, handoff: dict[str, object]) -> int:
    """Recover the observed stale claim once, install its new window and rebind the host window.

    Once the new session is saved, its selector is printed and the window rebound before the claim
    file is written, so a failed claim save never hides the only working selector.
    """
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
        claimed = {key: recorded.get(key) for key in ("id", "task_id", "agent", "worktree", "lease_until")}
        if (replacement.name != actor or replacement.handle == _text(identity, "handle")
                or not _SECRET.fullmatch(replacement.secret) or claimed["agent"] != actor
                or claimed["task_id"] != args.task or claimed["worktree"] != root or claimed["id"] == previous
                or not _CLAIM_ID.fullmatch(_text(claimed, "id"))
                or type(claimed["lease_until"]) not in (float, int)):
            raise InvalidResponse()
        paths.save_session(replacement)
    except BoardError as error:
        error.details["reclaim_lost"] = True
        raise
    except OSError as error:
        raise LocalFiles(reclaim_lost=True) from error
    prefix = f"board --as {selector}"
    public = {"name": actor, "handle": replacement.handle, "prefix": prefix}
    output.show({"action": "reclaimed", "claim": claimed, "session": public},
                f"reclaimed {_claim_line(claimed)}\n{prefix}")
    client = Client(paths.socket, replacement)
    warn_wake_ended(output, client, prefix)
    rebind(output, paths, old, replacement)
    try:
        code = None if _Session(client, paths).save(claimed) else "claim_unrecorded"
    except (BoardError, OSError) as error:
        code = error.code if isinstance(error, BoardError) else LocalFiles.code
    if code is not None:
        output.show({"error": code, "claim_saved": False},
                    f"{code}: The claim is yours, but its local file was not saved. "
                    f"Fix: Run {prefix} task claim {args.task} from the worktree, and once more if it reports claim_lost.", stream=sys.stderr)
        return 3
    return 0


def warn_unrecorded(output: _Output, task: str, command: str = "board") -> None:
    """After a recorded claim whose local record was left alone, say how to put the record right."""
    warning = ("The claim is yours, but its local record could not be updated. "
               f"Run {command} task claim {task} from the worktree, and once more if it reports claim_lost.")
    output.show({"warning": warning, "code": "claim_unrecorded"}, f"Warning: {warning}", stream=sys.stderr)


def warn_wake_ended(output: _Output, client: Client, prefix: str) -> None:
    """After a recovery changed the handle, warn on stderr when that ended this terminal's Claude wake."""
    if _claude_wake_ended(client):
        warning = wake_ended_warning(prefix)
        output.show({"warning": warning, "code": "wake_ended"}, f"Warning: {warning}", stream=sys.stderr)


def _claude_wake_ended(client: Client) -> bool:
    """Read, with the new window, whether this agent's Claude channel binding is left on the old handle.

    A handle change ends a Claude channel binding: one that was set up reads expired, one still
    awaiting approval can never become ready. A binding turned off, or a failed read, prints nothing.
    """
    try:
        wake = client.request("GET", "/wake")
    except BoardError:
        return False
    return wake.get("method") == "claude_channel" and wake.get("binding_state") in ("expired", "awaiting_verification")


def wake_ended_warning(prefix: str) -> str:
    """Say that this terminal's wake has ended and how to restore it with the new selector."""
    return (f"Wake has ended for this terminal. To restore it, run {prefix} wake channel-setup, "
            "launch Claude with the new line, and get the lead's approval for its enable command.")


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
        release_coordinator=True if args.release_coordinator else None,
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
    """Render the assignment result with the action first, then one line for each agent it moved to another team."""
    from .cli import _event, _records, _text

    body = {key: value for key, value in event.items() if key not in {"action", "membership"}}
    lines = [f"{event['action']} {cli_review.line(body) or _event(body)}"]
    for change in _records(event.get("membership", [])):
        agent, team = _text(change, "agent"), _text(change, "team")
        if "from_team" not in change:
            lines.append(f"{agent} added to team {team}")
            continue
        line = f"{agent} moved from team {_text(change, 'from_team')} to team {team}"
        if "released" in change:
            line += f", and left the coordinator seat of team {_text(change, 'released')} empty"
        lines.append(line)
    return "\n".join(lines)
