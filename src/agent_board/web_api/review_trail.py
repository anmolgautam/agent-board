"""Project review rounds and causal landing evidence from task events."""

import json
import sqlite3
from typing import Literal

from pydantic import BaseModel

from ..store_common import _optional_event_id
from .review_landing import LandingEvidence


_ROUND_LIMIT = 12
_EXCERPT_LIMIT = 240


class ReviewTrailRound(BaseModel):
    """One review request, its outcome and any submitted follow-up to findings."""

    request_event_id: str
    requested_commit: str
    reviewer: str | None
    outcome: Literal["pending", "superseded", "findings", "pass", "accepted"]
    outcome_event_id: str | None
    findings_excerpt: str | None
    fix_request_event_id: str | None
    fix_commit: str | None


class ReviewTrailLanding(BaseModel):
    """Recorded close and the strength of its link to a passing review."""

    status: Literal["exact", "equivalent", "unknown", "not_recorded"]
    pass_event_id: str | None
    close_event_id: str | None
    reviewed_commit: str | None
    merged_commit: str | None


class ReviewTrail(BaseModel):
    """The newest review rounds in chronological order and their task's recorded landing."""

    rounds: list[ReviewTrailRound]
    truncated: bool
    landing: ReviewTrailLanding


_REQUESTS_SQL = """
    WITH newest AS MATERIALIZED (
        SELECT id, thread_id, data FROM events WHERE thread_id=? AND type='review.request'
        ORDER BY id DESC LIMIT ?
    )
    SELECT req.id, req.data AS request_data, outcome.id AS outcome_id, outcome.type AS outcome_type,
           outcome.author, outcome.data AS outcome_data, v.result
    FROM newest AS req
    LEFT JOIN verdicts AS v ON v.request_id=req.id
    LEFT JOIN events AS outcome ON outcome.id=v.event_id AND outcome.thread_id=req.thread_id
         AND outcome.cause=req.id AND outcome.id>req.id
         AND (outcome.type='verdict' OR (outcome.type='review.accept' AND v.result='pass'))
    ORDER BY req.id DESC
"""

_LANDING_SQL = """
    WITH latest_close AS MATERIALIZED (
        SELECT id, thread_id, cause, data FROM events WHERE thread_id=? AND type='task.done'
        ORDER BY id DESC LIMIT 1
    )
    SELECT c.id AS close_id, c.data AS close_data, passed.id AS pass_id, passed.data AS pass_data,
           req.id AS request_id, req.data AS request_data, v.commit_sha
    FROM latest_close AS c
    LEFT JOIN verdicts AS v ON v.event_id=c.cause AND v.result='pass'
    LEFT JOIN events AS passed ON passed.id=v.event_id AND passed.thread_id=c.thread_id
         AND passed.type IN ('verdict', 'review.accept') AND passed.cause=v.request_id AND passed.id<c.id
    LEFT JOIN events AS req ON req.id=passed.cause AND req.thread_id=c.thread_id
         AND req.type='review.request' AND req.id<passed.id
"""


def _payload(data: str | None) -> dict[str, object]:
    if data is None:
        return {}
    try:
        fields = json.loads(data)
    except (json.JSONDecodeError, RecursionError):
        return {}
    return fields if isinstance(fields, dict) else {}


def _text(fields: dict[str, object], key: str) -> str | None:
    value = fields.get(key)
    return value if isinstance(value, str) else None


def _rounds(rows: list[sqlite3.Row], pending_request: int | None, reviewer: str | None) -> list[ReviewTrailRound]:
    requests = [(row, _text(_payload(row["request_data"]), "commit") or "") for row in reversed(rows[:_ROUND_LIMIT])]
    rounds: list[ReviewTrailRound] = []
    for index, (row, requested_commit) in enumerate(requests):
        outcome: Literal["pending", "superseded", "findings", "pass", "accepted"]
        outcome_id = row["outcome_id"]
        excerpt = fix_id = fix_commit = None
        if outcome_id is None:
            outcome = "pending" if row["id"] == pending_request else "superseded"
            actual_reviewer = reviewer if outcome == "pending" else None
        else:
            actual_reviewer = row["author"]
            if row["outcome_type"] == "review.accept":
                outcome = "accepted"
                actual_reviewer = _text(_payload(row["outcome_data"]), "reviewer")
            elif row["result"] == "findings":
                outcome = "findings"
                lines = (_text(_payload(row["outcome_data"]), "text") or "").splitlines()
                excerpt = (lines[0].strip()[:_EXCERPT_LIMIT] or None) if lines else None
                if index + 1 < len(requests):
                    next_row, next_commit = requests[index + 1]
                    if next_row["id"] > outcome_id and next_commit:
                        fix_id, fix_commit = _optional_event_id(next_row["id"]), next_commit
            else:
                outcome = "pass"
        rounds.append(ReviewTrailRound(
            request_event_id=f"e-{row['id']}", requested_commit=requested_commit, reviewer=actual_reviewer, outcome=outcome,
            outcome_event_id=_optional_event_id(outcome_id), findings_excerpt=excerpt, fix_request_event_id=fix_id, fix_commit=fix_commit,
        ))
    return rounds


def _landing(
    db: sqlite3.Connection, task: int, *, done: bool, git_dir: str | None, branch: str | None,
) -> tuple[ReviewTrailLanding, LandingEvidence | None]:
    row = db.execute(_LANDING_SQL, (task,)).fetchone() if done else None
    if row is None:
        return ReviewTrailLanding(status="not_recorded", pass_event_id=None, close_event_id=None, reviewed_commit=None, merged_commit=None), None

    close = _payload(row["close_data"])
    merged = _text(close, "merged_commit") or None
    pass_id = _optional_event_id(row["pass_id"]) if row["request_id"] is not None and merged is not None else None
    passed = _payload(row["pass_data"]) if pass_id is not None else {}
    reviewed = _text(passed, "commit")
    landing = ReviewTrailLanding(
        status="unknown" if merged is not None else "not_recorded", pass_event_id=pass_id,
        close_event_id=_optional_event_id(row["close_id"]), reviewed_commit=reviewed, merged_commit=merged,
    )
    if not reviewed or not git_dir or _text(passed, "result") != "pass":
        return landing, None
    requested = _text(_payload(row["request_data"]), "commit")
    indexed = row["commit_sha"]
    if not requested or not isinstance(indexed, str) or not requested.lower() == reviewed.lower() == indexed.lower():
        return landing, None
    return landing, LandingEvidence(
        git_dir=git_dir, branch=branch, verified_close=_text(close, "close_basis") == "merge_verified",
        reviewed_commit=reviewed, merged_commit=merged,
    )


def read_review_trail(
    db: sqlite3.Connection, task: int, *, pending_request: int | None, reviewer: str | None,
    done: bool, git_dir: str | None, branch: str | None,
) -> tuple[ReviewTrail | None, LandingEvidence | None]:
    """Read the trail and any private proof inputs for an already authorized task."""
    rows = db.execute(_REQUESTS_SQL, (task, _ROUND_LIMIT + 1)).fetchall()
    if not rows:
        return None, None
    landing, evidence = _landing(db, task, done=done, git_dir=git_dir, branch=branch)
    return ReviewTrail(rounds=_rounds(rows, pending_request, reviewer), truncated=len(rows) > _ROUND_LIMIT, landing=landing), evidence
