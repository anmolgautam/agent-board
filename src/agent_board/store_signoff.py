"""Recognize an explicit sign-off ask and validate its recorded owner answer."""

from collections.abc import Mapping
import re
import sqlite3
from typing import Literal, TYPE_CHECKING

from . import store_archive, store_eligibility
from .board_policy import BoardPolicyContext, resolve_board_policy
from .errors import InvalidInput, InvalidTransition, NotAllowed
from .store_common import _id_number
from .store_identity import canonical_name
from .store_records import Event
from .store_stale_close import signoff_needs_no_reviewer

if TYPE_CHECKING:
    from .store import Store
    from .store_presence import PresenceActivity


_SIGNOFF = re.compile(r"Sign off on commit ([a-f0-9]{40}|[a-f0-9]{64})\?", re.IGNORECASE | re.ASCII)


def signoff_commit(question: str) -> str | None:
    """Only a question explicitly authorizing closure can create a sign-off."""
    match = _SIGNOFF.fullmatch(question.strip())
    return match[1].lower() if match else None


def blocking_reviewer(code: object, details: Mapping[str, object]) -> str | None:
    """Return only a canonical agent name attached to an independent-reviewer refusal."""
    if code != NotAllowed.code or details.get("why") != "independent_reviewer_available":
        return None
    name = details.get("reviewer")
    if not isinstance(name, str) or len(name) > 32:
        return None
    try:
        return name if name == canonical_name(name) else None
    except (InvalidInput, NotAllowed):
        return None


def _independent_reviewer(
    db: sqlite3.Connection, task: sqlite3.Row, now: float, activity: "PresenceActivity | None",
) -> str | None:
    """Find the first eligible channel member who would be active or waiting in board who."""
    from .store_presence import _status

    policy = resolve_board_policy(BoardPolicyContext())
    candidates = db.execute(
        f"""SELECT m.agent, s.handle, s.last_seen FROM team_members m JOIN sessions s ON s.name=m.agent AND s.ended_at IS NULL
            JOIN agents reviewer ON reviewer.name=m.agent JOIN agents builder ON builder.name=:builder
            WHERE m.channel=:channel AND NOT ({store_eligibility._same_model(db, 'builder', 'reviewer')})
            AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.task_id=:task AND c.agent=m.agent)
            AND NOT {store_eligibility.started_by_builder("m.agent", ":builder", ":task")}
            AND NOT {store_archive.archived_sql("m.agent")} ORDER BY m.agent""",
        {"builder": task["builder"], "channel": task["channel"], "task": task["id"],
         **store_archive.archived_params(now, policy.helper_archive_after_seconds)},
    )
    for row in candidates:
        name: str = row["agent"]
        _, status, *_ = _status(name, row["handle"], None, row["last_seen"], now, policy.quiet_after_seconds, activity)
        if status in {"active", "waiting"}:
            return name
    return None


def check_answer(
    store: "Store", actor: str, task: sqlite3.Row, cause: str, commit: str, activity: "PresenceActivity | None",
) -> Literal["owner_signoff"] | Event | None:
    """Return the authorized basis or the original close on replay. Other causes use the verdict path."""
    answer_id = _id_number(cause, "e-")
    db = store._db
    row = db.execute(
        """SELECT e.type FROM events e JOIN threads t ON t.id=e.thread_id WHERE e.id=?
           AND e.type IN ('decision.answer','question.answer')
           AND EXISTS (SELECT 1 FROM team_members m WHERE m.channel=t.channel AND m.agent=?)""",
        (answer_id, actor),
    ).fetchone()
    if row is None:
        return None
    _, saved = store._cause(task, actor, "task.done", cause, {"merged_commit": commit})
    if saved is not None:
        return saved
    if row["type"] != "decision.answer":
        raise NotAllowed("signoff_not_owner", why="signoff_not_owner")
    # The decision writer authenticates the relaying lead. Only its linked owner-sourced
    # answer authorizes closure, never a post, a verdict, or a similarly worded agent answer.
    decision = db.execute(
        """SELECT d.answer, ask.id AS ask_id, json_extract(ask.data,'$.signoff_commit') AS signed,
                  json_extract(a.data,'$.source') AS source, json_extract(a.data,'$.answer') AS relayed
           FROM events a JOIN events ask ON ask.id=a.cause AND ask.thread_id=a.thread_id AND ask.type='decision.ask'
           JOIN decisions d ON d.ask_event_id=ask.id AND d.answer_event_id=a.id AND d.task_id=a.thread_id
           AND json_extract(ask.data,'$.decision_id')='D-' || d.id AND json_extract(a.data,'$.decision_id')='D-' || d.id
           WHERE a.id=? AND a.thread_id=?""", (answer_id, task["id"]),
    ).fetchone()
    if decision is None or decision["source"] != "owner":
        raise NotAllowed("signoff_not_owner", why="signoff_not_owner")
    if decision["relayed"] != decision["answer"] or str(decision["answer"]).strip().lower() != "yes":
        raise InvalidTransition("signoff_not_yes", why="signoff_not_yes")
    if decision["signed"] != commit:
        raise InvalidInput("signoff_commit_mismatch", why="signoff_commit_mismatch")
    if task["state"] not in {"ready", "building", "in_review", "fixing", "stale"}:
        raise InvalidTransition(state=task["state"], action="owner_signoff")
    if db.execute(
        """SELECT 1 FROM events WHERE thread_id=? AND id>? AND
           (type='review.request' OR (type='decision.ask' AND json_extract(data,'$.signoff_commit') IS NOT NULL))
           LIMIT 1""", (task["id"], decision["ask_id"]),
    ).fetchone():
        raise InvalidTransition("signoff_superseded", why="signoff_superseded")
    if task["builder"] is None:
        raise InvalidTransition("signoff_needs_builder", why="signoff_needs_builder")
    if not db.execute("SELECT 1 FROM claims WHERE task_id=? LIMIT 1", (task["id"],)).fetchone():
        raise InvalidTransition("signoff_never_claimed", why="signoff_never_claimed")
    now = store._clock.now()
    if signoff_needs_no_reviewer(store, task, now):
        return "owner_signoff"
    if reviewer := _independent_reviewer(db, task, now, activity):
        raise NotAllowed(f"Independent reviewer available: {reviewer}", why="independent_reviewer_available", reviewer=reviewer)
    return "owner_signoff"
