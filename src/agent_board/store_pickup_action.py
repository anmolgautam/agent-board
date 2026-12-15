"""Store entry points for scoped pickup receipts and bounded due batches."""

import json
import sqlite3
from typing import TYPE_CHECKING

from . import store_pickup, store_pickup_due, store_pickup_read, store_roles, store_threads
from .errors import InvalidInput, NotAllowed, NotFound, StalePickup
from .store_common import thread_subject, MAX_PAGE_SIZE, _id_number, _optional_event_id
from .store_records import Event, EventValue, PickupRow, same_commit

if TYPE_CHECKING:
    from .store import Store


_OWNER = "owner"
_REQUEST_KINDS = {
    "review.request": "review",
    "doc.review.request": "review",
    "question.ask": "question",
    "decision.answer": "decision",
    "task.create": "assignment",
    "task.assign": "assignment",
    "task.move": "assignment",
    "task.promoted": "assignment",
}


def open_pickups(store: "Store", actor: str, channel: str, limit: int = MAX_PAGE_SIZE) -> list[PickupRow]:
    """Read a bounded page of open obligations in the caller's channel."""
    with store._read():
        if store_roles.membership(store._db, channel, actor) is None:
            raise NotAllowed()
        return store_pickup_read.open_pickups(store._db, channel, limit)

def pickup_due(
    store: "Store", limit: int = store_pickup_due._BATCH_LIMIT, *, reserve: store_pickup_due.Reserve | None = None,
) -> store_pickup_due.DueBatch:
    """Advance one bounded batch of due pickups and return post-commit wake jobs."""
    with store._write() as now:
        return store_pickup_due.tick(store, now, limit=limit, reserve=reserve)

def _check_review(task: sqlite3.Row, actor: str, request_id: int, state: str, commit: str | None) -> None:
    if task["reviewer"] != actor:
        raise NotAllowed()
    if (
        state != "in_review" or task["review_request_id"] != request_id
        or (commit is not None and not same_commit(task["review_commit"], commit.lower()))
    ):
        raise StalePickup()


def _current_obligation(db: sqlite3.Connection, actor: str, request_id: int, kind: str) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        "SELECT id FROM pickups WHERE request_id=? AND kind=? AND slot=0 AND closed_at IS NULL",
        (request_id, kind),
    ).fetchone()
    if row is None:
        raise StalePickup()
    if store_pickup_read.target_for(db, row["id"]) != actor:
        raise NotAllowed()
    return row


def _receipt_recipients(
    db: sqlite3.Connection, channel: str, pickup_id: int, author: str | None,
) -> set[str]:
    candidates = {author}
    candidates.update(row["agent"] for row in db.execute(
        """SELECT inbox.agent FROM pickup_nudges JOIN inbox USING(event_id) WHERE pickup_id=?""",
        (pickup_id,),
    ))
    return store_threads.task_recipients(db, channel, candidates) - {_OWNER}


def _reuse_review_receipt(
    store: "Store", source: sqlite3.Row, actor: str, request_id: int, saved: Event, now: float,
) -> None:
    commit = saved.data.get("commit")
    if not isinstance(commit, str):
        return
    task = store._task(source["thread_id"])
    try:
        _check_review(task, actor, request_id, store._visible_state(task, now), commit)
        obligation = _current_obligation(store._db, actor, request_id, "review")
    except (StalePickup, NotAllowed):
        return
    receipt = _id_number(saved.id, "e-")
    store_pickup._close(store._db, obligation, now, "picked", receipt)
    recipients = _receipt_recipients(store._db, source["channel"], obligation["id"], source["author"])
    # These later inbox deliveries leave the saved event's original recipients intact.
    store._db.executemany(
        "INSERT INTO inbox(agent,event_id,handover) VALUES (?,?,1) ON CONFLICT DO NOTHING",
        ((recipient, receipt) for recipient in recipients - {actor}),
    )


def pickup(store: "Store", actor: str, request: str, *, commit: str | None = None) -> Event:
    """Record an explicit receipt for the current target of an obligation."""
    receipt, _ = _pickup(store, actor, request, commit=commit, hide_nonmember=False)
    return receipt


def pickup_with_request(
    store: "Store", actor: str, request: str, *, commit: str | None = None,
) -> tuple[Event, Event]:
    """Record or replay a receipt and return its authorized source without inbox recipients."""
    return _pickup(store, actor, request, commit=commit, hide_nonmember=True)


def _source_event(source: sqlite3.Row, request: str) -> Event:
    is_task = source["kind"] == "task"
    subject = thread_subject(source["kind"], source["thread_id"])
    return Event(
        request, subject if is_task else None, source["type"], source["author"], source["state"],
        source["created_at"], _optional_event_id(source["cause"]), json.loads(source["data"]), (), subject,
    )


def _pickup(
    store: "Store", actor: str, request: str, *, commit: str | None, hide_nonmember: bool,
) -> tuple[Event, Event]:
    request_id = _id_number(request, "e-")
    with store._write() as now:
        source = store._db.execute(
            """SELECT e.thread_id,e.type,e.author,e.state,e.created_at,e.cause,e.data,t.channel,t.kind
               FROM events e JOIN threads t ON t.id=e.thread_id WHERE e.id=?""",
            (request_id,),
        ).fetchone()
        if source is None:
            raise NotFound("Unknown pickup request")
        channel = source["channel"]
        if actor == _OWNER:
            raise NotAllowed()
        if store_roles.membership(store._db, channel, actor) is None:
            if hide_nonmember:
                raise NotFound("Unknown pickup request")
            raise NotAllowed()
        kind = _REQUEST_KINDS.get(source["type"])
        if kind is None:
            raise InvalidInput("Expected a review request, question, owner answer, or assignment")
        if source["type"] != "review.request" and commit is not None:
            raise InvalidInput("Only review pickups accept a commit")
        original = _source_event(source, request)
        saved = store._saved_result(actor, "pickup", request_id)
        if saved is not None:
            if commit is not None and not same_commit(saved.data.get("commit"), commit.lower()):
                raise StalePickup()
            if kind == "review":
                _reuse_review_receipt(store, source, actor, request_id, saved, now)
            return saved, original

        data: dict[str, EventValue] = {"request": request}
        state = ""
        if source["kind"] == "task":
            task = store._task(source["thread_id"])
            state = store._visible_state(task, now)
            if kind == "review":
                _check_review(task, actor, request_id, state, commit)
                data["commit"] = task["review_commit"]
        elif source["kind"] == "doc":
            current = store._db.execute(
                """SELECT review_version,reviewer FROM docs WHERE thread_id=? AND review_request_id=?
                   AND current_version=review_version AND status='in_review'""", (source["thread_id"], request_id),
            ).fetchone()
            if current is None or current["review_version"] != original.data.get("version"):
                raise StalePickup()
            if current["reviewer"] != actor:
                raise NotAllowed()
            state = "in_review"
            data["version"] = current["review_version"]
        obligation = _current_obligation(store._db, actor, request_id, kind)
        targets: set[str | None] = set(_receipt_recipients(store._db, channel, obligation["id"], source["author"]))
        event = store._write_event(
            source["thread_id"], "pickup", actor, state, now, data, targets, cause=request_id,
        )
        return store._record_result(actor, event, request_id), original
