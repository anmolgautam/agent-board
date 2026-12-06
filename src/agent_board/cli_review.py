"""CLI for reviewer pools, verdicts and the lead's acceptance of a reviewed delta."""
from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from .store_identity import canonical_name

if TYPE_CHECKING:
    from .cli import _Session


def assign(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Set a reviewer pool on its own, or send an ordinary assignment."""
    if args.reviewer_pool is None:
        return session.task_request("POST", args.task, "assign", builder=args.builder, reviewer=args.reviewer,
                                    team=args.team, claim_id=args.claim)
    members = [canonical_name(name.strip()) for name in args.reviewer_pool.split(",") if name.strip()]
    return session.task_request("POST", args.task, "reviewer-pool", members=members)


def review(session: _Session, args: argparse.Namespace) -> dict[str, object]:
    """Send a verdict, or the lead's acceptance of a delta reviewed in a post."""
    if args.action == "accept":
        return session.task_request("POST", args.task, "review/accept", commit=args.commit, reason=args.reason)
    return session.task_request("POST", args.task, "review/verdict", commit=args.commit, result=args.result,
                                text=args.text, cause=args.cause)


def line(event: dict[str, object]) -> str:
    """Render pool and acceptance events; return an empty string for every other event."""
    from .cli import _line, _record, _text

    kind = event.get("type")
    if kind not in {"review.pool", "review.accept"}:
        return ""
    data = _record(event.get("data"))
    if kind == "review.pool":
        members = data.get("members")
        detail = "reviewer pool " + ", ".join(str(name) for name in members) if isinstance(members, list) else ""
    else:
        detail = f"accepted {_text(data, 'commit')} after {_text(data, 'review_post')} by {_text(data, 'reviewer')}: " \
                 f"{_text(data, 'reason')}"
    return _line(f"{_text(event, 'id')} {_text(event, 'author')} {kind} {detail}")
