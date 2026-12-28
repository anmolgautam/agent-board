"""Take an open review back, so a change of plan leaves no reviewer with a duty."""

import sqlite3
from typing import TYPE_CHECKING

from . import store_eligibility as eligibility
from .errors import CauseReused, InvalidTransition, NotAllowed
from .states import transition
from .store_common import _id_number
from .store_records import Event, EventValue
from .store_review import one_line_reason

if TYPE_CHECKING:
    from .store import Store


def _open_request(task: sqlite3.Row) -> int | None:
    """Return the request a reviewer still owes, including one paused for the owner."""
    reviewing = task["state"] == "in_review" or (task["state"] == "blocked_owner" and task["resume_state"] == "in_review")
    return task["review_request_id"] if reviewing else None


def _recorded(store: "Store", task: sqlite3.Row, request_id: int) -> Event | None:
    """Return the one withdrawal of this request, however many events followed it."""
    row = store._db.execute(
        "SELECT id FROM events WHERE thread_id=? AND id>? AND type='review.withdraw' AND cause=? LIMIT 1",
        (task["id"], request_id, request_id),
    ).fetchone()
    return store._event(row["id"]) if row is not None else None


def _not_open(store: "Store", task: sqlite3.Row, request_id: int, current: dict[str, str]) -> InvalidTransition:
    """Explain why this event is not the open request. An event outside this task looks like a missing one."""
    known = store._db.execute(
        "SELECT 1 FROM events WHERE id=? AND thread_id=? AND type='review.request'", (request_id, task["id"]),
    ).fetchone()
    if known:
        return InvalidTransition(why="withdraw_settled", **current)
    return InvalidTransition(why="withdraw_not_request", **current)


def _check_parking(store: "Store", task: sqlite3.Row, *, lead: bool) -> None:
    if not lead:
        raise NotAllowed(why="park_lead_only")
    if task["state"] == "blocked_owner":
        raise InvalidTransition(why="park_open_decision")
    if eligibility.has_open_questions(store._db, task):
        raise InvalidTransition(why="park_open_questions")


def withdraw(store: "Store", actor: str, task_id: str, cause: str, reason: str, *, park: bool = False) -> Event:
    """End the review that request ``cause`` opened, as the lead or its requester.

    A repeat by the same caller returns the first result, so a lost reply never ends a newer review.

    The task goes back to building with the grace period a findings verdict gives. With ``park``
    the lead retires the claim as well and moves the task to Backlog.
    """
    from .store import FINDINGS_GRACE_SECONDS

    payload: dict[str, EventValue] = {"reason": one_line_reason(reason, "Withdrawal"), "parked": park}
    request_id = _id_number(cause, "e-")
    with store._thread_write(actor, task_id) as (task, now):
        open_id = _open_request(task)
        current = {} if open_id is None else {"open_request": f"e-{open_id}"}
        saved = _recorded(store, task, request_id)
        if saved is not None:
            if saved.author != actor or saved.data != payload:
                raise CauseReused(why="withdraw_recorded", **current)
            return saved
        if request_id != open_id:
            raise _not_open(store, task, request_id, current)
        lead = store._coordinator(task["channel"])
        if actor not in {lead, store._event(request_id).author}:
            raise NotAllowed(why="withdraw_role")
        if park:
            _check_parking(store, task, lead=actor == lead)
        told = {lead, task["builder"], task["reviewer"], *eligibility.reviewer_pool(store._db, task)}
        # An old verdict must not land on the task, and the same commit may be requested again.
        store._db.execute("UPDATE tasks SET review_commit=NULL, review_request_id=NULL WHERE id=?", (task["id"],))
        if task["state"] == "blocked_owner":
            task = store._set_state(task, "blocked_owner", resume_state="building")
        else:
            task = store._set_state(task, transition(task["state"], "review_withdraw"))
            store._set_lease(task, now, seconds=FINDINGS_GRACE_SECONDS)
        event = store._append(
            task, "review.withdraw", actor, now, payload, cause=request_id,
            targets=sorted(name for name in told if name is not None),
        )
        if park:
            _park(store, task, actor, now, _id_number(event.id, "e-"))
        return event


def _park(store: "Store", task: sqlite3.Row, actor: str, now: float, cause: int) -> None:
    claim = store._current_claim(task)
    if claim is not None:
        store._retire_claim(task, claim, now)
    parked = store._set_state(task, "backlog")
    store._append(
        parked, "task.parked", actor, now,
        {"from_state": task["state"], "to_state": "backlog", "builder": task["builder"]}, cause=cause, targets=(),
    )
