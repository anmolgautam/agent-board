"""CLI for review verdicts, the lead's acceptance of a reviewed delta, and their event lines."""
from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cli import _Session


def review(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Send a verdict, the lead's acceptance of a delta reviewed in a post, or a withdrawal."""
    if args.action == "accept":
        return session.task_request("POST", args.task, "review/accept", commit=args.commit, reason=args.reason)
    if args.action == "withdraw":
        return session.task_request("POST", args.task, "review/withdraw", cause=args.cause, reason=args.reason,
                                    park=args.park)
    return session.task_request("POST", args.task, "review/verdict", commit=args.commit, result=args.result,
                                text=args.text, cause=args.cause, attach=args.attach)


def line(event: dict[str, object]) -> str:
    """Render pool and acceptance events; return an empty string for every other event."""
    from .cli import _line, _record, _text

    kind = event.get("type")
    if kind not in {"review.pool", "review.accept", "review.withdraw"}:
        return ""
    data = _record(event.get("data"))
    if kind == "review.pool":
        members = data.get("members")
        detail = "reviewer pool " + ", ".join(str(name) for name in members) if isinstance(members, list) else ""
    elif kind == "review.withdraw":
        end = "The task is in Backlog." if data.get("parked") else f"The task is {_text(event, 'state')}."
        detail = f"{_text(event, 'task_id')} Review withdrawn: {_text(data, 'reason')}. {end}"
    else:
        detail = f"accepted {_text(data, 'commit')} after {_text(data, 'review_post')} by {_text(data, 'reviewer')}: " \
                 f"{_text(data, 'reason')}"
    return _line(f"{_text(event, 'id')} {_text(event, 'author')} {kind} {detail}")
