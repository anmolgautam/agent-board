"""Reviewer pools and the lead's record of an accepted delta review."""

from collections.abc import Sequence
import json
from typing import TYPE_CHECKING
from unicodedata import category

from . import store_eligibility as eligibility
from .errors import InvalidInput, InvalidTransition, NotAllowed, NotFound, NotInTeam, StaleVerdict, TooLarge
from .states import is_closed, transition
from .store_common import REVIEW_COMMIT_SHA, _check_sequence, _check_text, _id_number
from .store_identity import canonical_name
from .store_records import Event, EventValue, same_commit
from .store_roles import membership

if TYPE_CHECKING:
    from sqlite3 import Row

    from .store import Store

_MAX_REASON = 500
# Control, format (including bidi overrides) and line or paragraph separators.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _members(names: Sequence[str]) -> list[str]:
    if len(names) > eligibility.MAX_REVIEWER_POOL:
        raise TooLarge("Reviewer pool is too large", limit=eligibility.MAX_REVIEWER_POOL)
    _check_sequence(names)
    members = [canonical_name(name) for name in names]
    if not members or len(set(members)) != len(members):
        raise InvalidInput("Name one or more distinct reviewers")
    return members


def set_pool(store: "Store", actor: str, task_id: str, names: Sequence[str]) -> Event:
    """Name the agents who may review the task; the first becomes its assigned reviewer."""
    members = _members(names)
    with store._thread_write(actor, task_id) as (task, now):
        eligibility.review_authority(store._db, actor, task)
        if is_closed(task["state"]):
            raise InvalidTransition(state=task["state"], action="review.pool")
        for name in members:
            if membership(store._db, task["channel"], store._agent(name).name) is None:
                raise NotInTeam()
        primary = members[0]
        refusal = eligibility.reviewer_refusal(store._db, primary, task) if task["builder"] is not None else None
        if refusal is not None:
            raise NotAllowed("The first reviewer cannot review this builder's work", reason=refusal)
        store._db.execute("UPDATE tasks SET reviewer=? WHERE id=?", (primary, task["id"]))
        if task["review_request_id"] is not None and (
            task["state"] == "in_review" or (task["state"] == "blocked_owner" and task["resume_state"] == "in_review")
        ):
            store._db.executemany(
                "INSERT INTO inbox(agent,event_id,handover) VALUES(?,?,1) ON CONFLICT(agent,event_id) DO NOTHING",
                ((name, task["review_request_id"]) for name in members if name != task["builder"]),
            )
            if primary != task["reviewer"]:
                # A new primary owes the request again, as after an assignment.
                store._db.execute(
                    "UPDATE inbox SET acked_at=NULL WHERE agent=? AND event_id=?", (primary, task["review_request_id"]),
                )
        updated = store._task(task["id"])
        payload: dict[str, EventValue] = {"reviewer": primary, "members": list(members)}
        targets = store._recipients(updated, "review.pool") | set(members)
        return store._append(updated, "review.pool", actor, now, payload,
                             targets=sorted(name for name in targets if name is not None))


def _reason(text: str) -> str:
    reason = text.strip()
    if len(reason) > _MAX_REASON:
        raise TooLarge(f"Acceptance reason exceeds {_MAX_REASON} characters", limit=_MAX_REASON)
    if not reason or any(category(char) in _REFUSED_CATEGORIES for char in reason):
        raise InvalidInput("Give a one-line reason without control characters")
    _check_text(reason)
    return reason


def _review_post(store: "Store", task: "Row", request_id: int) -> "Row | None":
    """Find the newest post after the request by a member who may review this task."""
    members = eligibility.reviewer_pool(store._db, task) or (task["reviewer"],)
    rows = store._db.execute(
        """SELECT author, max(id) AS id FROM events
           WHERE thread_id=? AND type='post' AND id>? AND author IN (SELECT value FROM json_each(?))
           GROUP BY author ORDER BY id DESC""",
        (task["id"], request_id, json.dumps(members)),
    )
    return next((row for row in rows if eligibility.reviewer_refusal(store._db, row["author"], task) is None), None)


def accept(store: "Store", actor: str, task_id: str, commit: str, reason: str) -> Event:
    """Record the lead's acceptance of the current request, reviewed only in a pool member's post.

    The acceptance is its own ``review.accept`` event, never a verdict. It settles the request
    exactly as a passing verdict would, so only one outcome is ever recorded per request.
    """
    if REVIEW_COMMIT_SHA.fullmatch(commit) is None:
        raise InvalidInput("Expected a 7–64 character hexadecimal commit SHA", why="bad_commit")
    commit = commit.lower()
    payload: dict[str, EventValue] = {"commit": commit, "reason": _reason(reason)}
    with store._thread_write(actor, task_id) as (task, now):
        eligibility.review_authority(store._db, actor, task)
        request_id = task["review_request_id"]
        saved = store._saved_result(actor, "review.accept", request_id) if request_id is not None else None
        if saved is not None and same_commit(saved.data["commit"], commit):
            store._check_replay(saved, payload)
            return saved
        if task["state"] == "cancelled":
            raise InvalidTransition("Review is closed for this task")
        if task["state"] != "in_review" or request_id is None or not same_commit(task["review_commit"], commit):
            raise StaleVerdict()
        post = _review_post(store, task, request_id)
        if post is None:
            raise NotFound("No review post from an eligible reviewer after the current request")
        task = store._set_state(task, transition(task["state"], "pass"))
        store._set_lease(task, now)
        payload.update(result="pass", review_post=f"e-{post['id']}", reviewer=post["author"])
        event = store._append(task, "review.accept", actor, now, payload, cause=request_id)
        store._db.execute(
            "INSERT INTO verdicts(request_id, event_id, commit_sha, result) VALUES (?, ?, ?, 'pass')",
            (request_id, _id_number(event.id, "e-"), commit),
        )
        return store._record_result(actor, event, request_id)
