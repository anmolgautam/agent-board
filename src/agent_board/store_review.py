"""Task review workflow, reviewer pools, and accepted delta reviews."""

from collections.abc import Iterable, Sequence
from contextlib import suppress
import json
from typing import TYPE_CHECKING
from unicodedata import category

from . import store_attachments, store_commit, store_eligibility as eligibility
from .errors import CauseReused, ClaimChanged, InvalidInput, InvalidTransition, NoReviewer, NotAllowed, NotFound, NotInTeam, StaleVerdict, TooLarge
from .states import is_closed, transition
from .store_common import _check_sequence, _check_text, _id_number
from .store_identity import canonical_name
from .store_records import Event, EventValue, current_provenance, same_commit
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


def review_request(
    store: "Store", actor: str, task_id: str, claim_id: str, commit: str, *, cause: str | None = None,
) -> Event:
    """Request review for a commit with the current builder claim."""
    commit = commit.lower()
    payload: dict[str, EventValue] = {"commit": commit}

    def check(task: "Row") -> tuple[int | None, str, int | None] | Event:
        return _review_request_basis(store, task, actor, claim_id, commit, cause, payload)

    prepared = store_commit.prepare_task_commit(store, actor, task_id, commit, check)
    with store._thread_write(actor, task_id) as (task, now):
        basis = check(task)
        if isinstance(basis, Event):
            return basis
        if prepared is None or prepared.basis != basis:
            raise ClaimChanged()
        prepared.require_binding(store._db, task["channel"])
        cause_number, state, _ = basis
        task = store._set_state(task, state)
        store._set_lease(task, now)
        event = store._append(task, "review.request", actor, now, payload, cause=cause_number)
        store._db.execute(
            "UPDATE tasks SET review_commit = ?, review_request_id = ? WHERE id = ?",
            (commit, _id_number(event.id, "e-"), task["id"]),
        )
        return store._record_result(actor, event, cause_number)


def _review_request_basis(
    store: "Store", task: "Row", actor: str, claim_id: str, commit: str, cause: str | None, payload: dict[str, EventValue],
) -> tuple[int | None, str, int | None] | Event:
    if task["state"] == "cancelled":
        raise InvalidTransition("Review is closed for this task")
    store._require_claim(task, actor=actor, claim_id=claim_id)
    cause_number, saved = store._cause(task, actor, "review.request", cause, payload)
    if saved is not None:
        return saved
    store_commit.normalize_commit(commit)
    if task["reviewer"] is None:
        raise NoReviewer()
    state = transition(task["state"], "review_request")
    if task["state"] in {"in_review", "fixing"} and same_commit(task["review_commit"], commit):
        raise InvalidInput("The new review request needs a different commit", why="same_commit")
    return cause_number, state, task["review_request_id"]


def verdict(
    store: "Store", actor: str, task_id: str, commit: str, result: str, text: str, *, cause: str | None = None,
    attachments: Sequence[store_attachments.Prepared] = (),
) -> Event:
    """Record a verdict from the assigned reviewer or an eligible pool member for the named request and SHA."""
    from .store import FINDINGS_GRACE_SECONDS, LEASE_SECONDS

    commit = commit.lower()
    payload: dict[str, EventValue] = {"commit": commit, "result": result, "text": text}

    def check(task: "Row") -> int | Event:
        return _verdict_basis(store, task, actor, commit, cause, payload)

    prepared = store_commit.prepare_task_commit(store, actor, task_id, commit, check)
    with store._thread_write(actor, task_id) as (task, now):
        request_id = check(task)
        if isinstance(request_id, Event):
            return store_attachments.replay(store, request_id, attachments)
        if prepared is None or prepared.basis != request_id:
            raise StaleVerdict()
        prepared.require_binding(store._db, task["channel"])
        if result not in {"pass", "findings"}:
            raise InvalidInput("Verdict must be pass or findings", why="bad_verdict")
        _check_text(text)
        task = store._set_state(task, transition(task["state"], result))
        store._set_lease(task, now, seconds=FINDINGS_GRACE_SECONDS if result == "findings" else LEASE_SECONDS)
        # The record is added here, after the replay comparison, so a retry never has to supply it.
        record = _pair_record(store, task, actor, current_provenance(actor).connection)
        event = store._append(
            task, "verdict", actor, now, {**payload, **record},
            cause=request_id, text=(text,),
        )
        store._db.execute(
            "INSERT INTO verdicts(request_id, event_id, commit_sha, result) VALUES (?, ?, ?, ?)",
            (request_id, _id_number(event.id, "e-"), commit, result),
        )
        store_attachments.attach(store, task, event, attachments)
        return store._record_result(actor, event, request_id)


def _verdict_basis(
    store: "Store", task: "Row", actor: str, commit: str, cause: str | None, payload: dict[str, EventValue],
) -> int | Event:
    request_id = None
    if cause is not None:
        with suppress(InvalidInput):  # A malformed cause is refused as stale below, after the reviewer checks.
            request_id = _id_number(cause, "e-")
    saved = store._saved_result(actor, "verdict", request_id) if request_id is not None else None
    if saved is not None and saved.task_id == f"T{task['id']}" and same_commit(saved.data.get("commit"), commit):
        try:
            store._check_replay(saved, payload)
        except CauseReused as error:
            raise CauseReused(why="verdict_recorded") from error
        return saved
    eligibility.require_reviewer(store._db, actor, task)
    if request_id is None:
        raise StaleVerdict()
    if task["state"] == "cancelled":
        raise InvalidTransition("Review is closed for this task")
    if task["state"] != "in_review" or task["review_request_id"] != request_id:
        raise _stale(store, task, request_id)
    store_commit.normalize_commit(commit)
    if not same_commit(task["review_commit"], commit):
        raise StaleVerdict()
    if eligibility.shared_connection(store._db, task, current_provenance(actor).connection):
        raise eligibility.refused("shared_connection")
    return request_id


def _stale(store: "Store", task: "Row", request_id: int) -> StaleVerdict:
    """Say that a request was withdrawn, answered or replaced only when the cause is such a request on this task."""
    if store._db.execute(
        "SELECT 1 FROM events WHERE thread_id=? AND type='review.withdraw' AND cause=? LIMIT 1", (task["id"], request_id),
    ).fetchone():
        return StaleVerdict(why="request_withdrawn")
    settled = store._db.execute(
        """SELECT 1 FROM events e WHERE e.id=:request AND e.thread_id=:task AND e.type='review.request'
           AND (e.id IS NOT :current OR EXISTS (SELECT 1 FROM verdicts WHERE request_id=e.id))""",
        {"request": request_id, "task": task["id"], "current": task["review_request_id"]},
    ).fetchone()
    return StaleVerdict(why="request_settled") if settled else StaleVerdict()


def _reviewer_set_by(store: "Store", task: "Row", reviewer: str) -> str | None:
    """Return who last changed the task's reviewer, or who set the pool for any other pool member."""
    if reviewer != task["reviewer"]:
        row = store._db.execute(
            "SELECT author FROM events WHERE thread_id=? AND type='review.pool' ORDER BY id DESC LIMIT 1", (task["id"],),
        ).fetchone()
    else:
        # Assignments repeat the reviewer when only the builder changes; those are not a change.
        row = store._db.execute(
            """SELECT author FROM (
                   SELECT id, author, json_extract(data,'$.reviewer') AS named,
                          lag(json_extract(data,'$.reviewer')) OVER (ORDER BY id) AS previous
                   FROM events WHERE thread_id=? AND type IN ('task.create','task.assign','task.move','review.pool')
               ) WHERE named IS NOT previous ORDER BY id DESC LIMIT 1""", (task["id"],),
        ).fetchone()
    return None if row is None else str(row["author"])


def _pair_record(store: "Store", task: "Row", reviewer: str, connection: str | None) -> dict[str, EventValue]:
    """Describe the reviewer and builder from the board's own rows, never from the request.

    Call it only after the connection check passed: no builder is then known to share the connection.
    """
    reviewing, building = store._agent(reviewer), store._agent(task["builder"])
    return {
        "reviewer_kind": reviewing.kind, "reviewer_tool": reviewing.tool_name,
        "builder": building.name, "builder_kind": building.kind, "builder_tool": building.tool_name,
        "reviewer_set_by": _reviewer_set_by(store, task, reviewing.name),
        "shared_parent": reviewing.joined_by is not None and reviewing.joined_by == building.joined_by,
        "basis": "different_tool",
        "connection_evidence": eligibility.connection_evidence(store._db, task, connection),
    }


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
        refusal = eligibility.reviewer_refusal(store._db, primary, task)
        if refusal is not None:
            raise eligibility.refused(refusal)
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


def one_line_reason(text: str, kind: str) -> str:
    """Clean a short reason that is shown on one line."""
    reason = text.strip()
    if len(reason) > _MAX_REASON:
        raise TooLarge(f"{kind} reason exceeds {_MAX_REASON} characters", limit=_MAX_REASON)
    if not reason or any(category(char) in _REFUSED_CATEGORIES for char in reason):
        raise InvalidInput("Give a one-line reason without control characters")
    _check_text(reason)
    return reason


def _review_post(store: "Store", task: "Row", request_id: int) -> "Row":
    """Find the newest post after the request by a member who may review this task.

    The connection compared is the one stored on the post, never the accepting lead's.
    """
    members = eligibility.reviewer_pool(store._db, task) or (task["reviewer"],)
    rows: Iterable[Row] = store._db.execute(
        f"""SELECT author, max(id) AS id, {'connection' if store._provenance else 'NULL AS connection'} FROM events
           WHERE thread_id=? AND type='post' AND id>? AND author IN (SELECT value FROM json_each(?))
           GROUP BY author ORDER BY id DESC""",
        (task["id"], request_id, json.dumps(members)),
    )
    refusal = None
    for row in rows:
        reason = eligibility.reviewer_refusal(store._db, row["author"], task)
        if reason is None:
            if not eligibility.shared_connection(store._db, task, row["connection"]):
                return row
            reason = "shared_connection"
        if refusal is None and reason in {"builder_helper", "shared_connection"}:
            refusal = reason
    # The lead reads these, so the text differs from the one a refused reviewer gets.
    if refusal == "shared_connection":
        raise NotAllowed("Identity cannot perform this action", reason=refusal, why="review_post_shared")
    if refusal == "builder_helper":
        raise NotAllowed("Identity cannot perform this action", reason=refusal, why="review_post_helper")
    raise NotFound("No review post from an eligible reviewer after the current request")


def accept(store: "Store", actor: str, task_id: str, commit: str, reason: str) -> Event:
    """Record the lead's acceptance of the current request, reviewed only in a pool member's post.

    The acceptance is its own ``review.accept`` event, never a verdict. It settles the request
    exactly as a passing verdict would, so only one outcome is ever recorded per request.
    """
    commit = commit.lower()
    payload: dict[str, EventValue] = {"commit": commit, "reason": one_line_reason(reason, "Acceptance")}

    def check(task: "Row") -> tuple[int, str, str, str | None] | Event:
        eligibility.review_authority(store._db, actor, task)
        request_id = task["review_request_id"]
        saved = store._saved_result(actor, "review.accept", request_id) if request_id is not None else None
        if saved is not None and same_commit(saved.data.get("commit"), commit):
            store._check_replay(saved, payload)
            return saved
        if task["state"] == "cancelled":
            raise InvalidTransition("Review is closed for this task")
        if task["state"] != "in_review" or request_id is None:
            raise StaleVerdict()
        store_commit.normalize_commit(commit)
        if not same_commit(task["review_commit"], commit):
            raise StaleVerdict()
        post = _review_post(store, task, request_id)
        return int(request_id), f"e-{post['id']}", str(post["author"]), post["connection"]

    prepared = store_commit.prepare_task_commit(store, actor, task_id, commit, check)
    with store._thread_write(actor, task_id) as (task, now):
        basis = check(task)
        if isinstance(basis, Event):
            return basis
        if prepared is None or prepared.basis != basis:
            raise StaleVerdict()
        prepared.require_binding(store._db, task["channel"])
        request_id, review_post, reviewer, connection = basis
        task = store._set_state(task, transition(task["state"], "pass"))
        store._set_lease(task, now)
        payload.update(result="pass", review_post=review_post, reviewer=reviewer,
                       **_pair_record(store, task, reviewer, connection))
        event = store._append(task, "review.accept", actor, now, payload, cause=request_id)
        store._db.execute(
            "INSERT INTO verdicts(request_id, event_id, commit_sha, result) VALUES (?, ?, ?, 'pass')",
            (request_id, _id_number(event.id, "e-"), commit),
        )
        return store._record_result(actor, event, request_id)
