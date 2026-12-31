"""Reconcile outstanding obligations inside the originating write."""

from collections.abc import Sequence
import json
import sqlite3

from .board_policy import BoardPolicy, BoardPolicyContext, resolve_board_policy
from .states import is_closed
from .store_pickup_read import copy_to_parent, open_pickups as open_pickups, target_for
from .store_wake_cancel import cancel_task_reserved

Written = tuple[int, int] | tuple[int, int, bool]

_REVIEW = "review.request"
_QUESTION = "question.ask"
_DECISION = "decision.answer"
_RETARGET_REVIEW = frozenset({"task.assign", "review.pool"})


def _close(db: sqlite3.Connection, row: sqlite3.Row, now: float, reason: str, receipt: int | None = None) -> None:
    db.execute(
        "UPDATE pickups SET closed_at=?,closed_reason=?,pickup_event_id=?,next_due=NULL,wake_due=NULL "
        "WHERE id=? AND closed_at IS NULL", (now, reason, receipt, row["id"])
    )


def _arm(
    db: sqlite3.Connection, thread: sqlite3.Row, request: int, kind: str, key: str, now: float,
    policy: BoardPolicy, prior: sqlite3.Row | None = None,
) -> None:
    wake = now + policy.wake_after_seconds
    deadlines = (now, None, 0.0, 0, min(wake, now + policy.escalation_seconds[0]), wake)
    values = deadlines if prior is None else tuple(
        prior[k] for k in ("armed_at", "paused_at", "paused_s", "stage", "next_due", "wake_due")
    )
    db.execute(
        "INSERT INTO pickups(request_id,thread_id,kind,key,armed_at,paused_at,paused_s,stage,next_due,wake_due) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)", (request, thread["id"], kind, key, *values)
    )


def _review(
    db: sqlite3.Connection, thread: sqlite3.Row, event: sqlite3.Row, now: float, policy: BoardPolicy
) -> None:
    request = thread["review_request_id"]
    if event["type"] == _REVIEW and request == event["id"]:
        old = db.execute(
            "SELECT * FROM pickups WHERE thread_id=? AND closed_at IS NULL AND kind='review'",
            (thread["id"],)
        ).fetchall()
        prior = None
        for row in old:
            if row["slot"] == 0:
                prior = row
            _close(db, row, now, "superseded")
        _arm(db, thread, request, "review", thread["review_commit"], now, policy, prior)
    # A reviewer pool that names a new primary retargets the request exactly like an assignment.
    elif event["type"] in _RETARGET_REVIEW and (
        thread["state"] == "in_review" or (thread["state"] == "blocked_owner" and thread["resume_state"] == "in_review")
    ):
        row = db.execute(
            "SELECT target,closed_reason FROM pickups WHERE request_id=? AND slot=0 ORDER BY id DESC LIMIT 1",
            (request,)
        ).fetchone()
        if row and row["closed_reason"] == "picked" and row["target"] != thread["reviewer"]:
            _arm(db, thread, request, "review", thread["review_commit"], now, policy)


def _replace(
    db: sqlite3.Connection, thread: sqlite3.Row, event: sqlite3.Row, now: float, policy: BoardPolicy
) -> None:
    decision = event["type"] == _DECISION
    if decision:
        key = json.loads(event["data"])["decision_id"]
        if not db.execute("SELECT 1 FROM decisions WHERE id=? AND task_id=? AND answer_event_id=?",
                          (int(key[2:]), thread["id"], event["id"])).fetchone():
            return
        kind, reason = "decision", "superseded"
    else:
        if thread["state"] != "ready":
            return
        key = f'T{thread["id"]}'
        kind, reason = "assignment", "retargeted"
    prior = db.execute(
        "SELECT * FROM pickups WHERE thread_id=? AND closed_at IS NULL AND kind=?",
        (thread["id"], kind)
    ).fetchone()
    if prior is not None:
        _close(db, prior, now, reason)
    if decision or thread["builder"] or thread["team"]:
        _arm(db, thread, event["id"], kind, key, now, policy)


def _evidence(row: sqlite3.Row, event: sqlite3.Row, target: str | None) -> str | None:
    kind = event["type"]
    holder = target is not None and event["author"] == target
    if row["kind"] == "question" and kind == "question.answer":
        if json.loads(event["data"])["question_id"] == row["key"]:
            return "picked" if holder else "answered"
    if row["kind"] == "assignment" and kind == "claim":
        return "picked"
    if row["kind"] == "decision" and holder:
        if kind == _REVIEW or (kind == _DECISION and event["id"] == row["request_id"]):
            return "picked"
    # A pool member's verdict or the lead's acceptance settles the request for its assigned reviewer too. A withdrawal ends it.
    if row["kind"] == "review" and kind in {"verdict", "review.accept", "review.withdraw"} and event["cause"] == row["request_id"]:
        return "picked" if holder else "answered"
    if not holder or event["cause"] != row["request_id"]:
        return None
    if (kind == "post" and row["kind"] != "assignment") or (kind == "claim" and row["kind"] == "decision"):
        return "picked"
    if row["kind"] == "review":
        if kind in {"doc.review.verdict", "pickup"} and row["key"].startswith("v"):
            if row["key"] == f"v{json.loads(event['data']).get('version')}":
                return "picked"
        if kind == _QUESTION:
            return "picked"
        if kind in {"verdict", "pickup"} and str(json.loads(event["data"]).get("commit", "")).lower() == row["key"].lower():
            return "picked"
    elif kind == "pickup":
        return "picked"
    return None


def _pause(db: sqlite3.Connection, row: sqlite3.Row, paused: bool, now: float, policy: BoardPolicy) -> None:
    if paused and row["paused_at"] is None:
        db.execute("UPDATE pickups SET paused_at=?,next_due=NULL WHERE id=?", (now, row["id"]))
    elif not paused and row["paused_at"] is not None:
        duration = max(0.0, now - row["paused_at"])
        elapsed = row["paused_s"] + duration
        wake = row["wake_due"] + duration if row["wake_due"] is not None else None
        due = None
        if row["stage"] < 3:
            due = row["armed_at"] + elapsed + policy.escalation_seconds[row["stage"]]
            if wake is not None:
                due = min(due, wake)
        db.execute(
            "UPDATE pickups SET paused_at=NULL,paused_s=?,wake_due=?,next_due=? WHERE id=?",
            (elapsed, wake, due, row["id"])
        )


def _thread(db: sqlite3.Connection, tid: int, events: list[sqlite3.Row], now: float, policy: BoardPolicy) -> None:
    thread = db.execute(
        "SELECT th.id,th.channel,t.state,t.resume_state,t.review_request_id,t.review_commit,t.reviewer,t.builder,t.team "
        "FROM threads th LEFT JOIN tasks t ON t.id=th.id WHERE th.id=?", (tid,)
    ).fetchone()
    if thread["state"] is not None and is_closed(thread["state"]):
        db.execute(
            """UPDATE pickups SET closed_at=?,closed_reason='done',next_due=NULL,wake_due=NULL
               WHERE thread_id=? AND closed_at IS NULL""",
            (now, tid),
        )
        return
    if thread["state"] == "backlog":
        if not any(event["type"] == "task.parked" for event in events):
            return
        cancel_task_reserved(db, tid)
        db.execute(
            """UPDATE inbox SET acked_at=? WHERE acked_at IS NULL
               AND event_id IN (SELECT id FROM events WHERE thread_id=? AND type<>'review.withdraw')""",
            (now, tid),
        )
        db.execute(
            """UPDATE pickups SET closed_at=?,closed_reason='superseded',next_due=NULL,wake_due=NULL
               WHERE thread_id=? AND closed_at IS NULL""", (now, tid),
        )
        return
    decision_relays = {event["id"]: event["author"] for event in events if event["type"] == _DECISION}
    for event in events:
        if event["type"] == "verdict" and thread["builder"] is not None:
            copy_to_parent(db, thread["channel"], event["id"], thread["builder"], policy, now=now, migrated_only=True)
        if event["type"] == "question.answer":
            asker = db.execute("SELECT asker FROM questions WHERE thread_id=? AND answer_event_id=?",
                               (tid, event["id"])).fetchone()
            if asker is not None:
                copy_to_parent(db, thread["channel"], event["id"], asker[0], policy, now=now, migrated_only=True)
        if event["type"] == _QUESTION:
            key = json.loads(event["data"])["question_id"]
            if db.execute("SELECT 1 FROM questions WHERE id=? AND thread_id=? AND ask_event_id=?",
                          (int(key[2:]), tid, event["id"])).fetchone():
                _arm(db, thread, event["id"], "question", key, now, policy)
        elif event["type"] == "doc.review.request":
            version = json.loads(event["data"])["version"]
            current = db.execute(
                """SELECT 1 FROM docs WHERE thread_id=? AND review_request_id=?
                   AND review_version=? AND current_version=? AND status='in_review'""",
                (tid, event["id"], version, version),
            ).fetchone()
            if current:
                _arm(db, thread, event["id"], "review", f"v{version}", now, policy)
        elif event["type"] in {"doc.update", "doc.restore"}:
            db.execute(
                """UPDATE pickups SET closed_at=?,closed_reason='superseded',next_due=NULL,wake_due=NULL
                   WHERE thread_id=? AND kind='review' AND closed_at IS NULL""", (now, tid),
            )
        elif event["type"] == _REVIEW or event["type"] in _RETARGET_REVIEW:
            _review(db, thread, event, now, policy)
        if event["type"] in {_DECISION, "task.create", "task.move", "task.promoted"} or event["assignment_changed"]:
            _replace(db, thread, event, now, policy)
    rows = db.execute(
        "SELECT * FROM pickups WHERE thread_id=? AND closed_at IS NULL", (tid,)
    ).fetchall()
    answered = any(e["type"] == "question.answer" for e in events)
    for row in rows:
        target = (target_for(db, row["id"], include_answered=True) if answered and row["kind"] == "question"
                  else target_for(db, row["id"]))
        if target != row["target"]:
            db.execute("UPDATE pickups SET target=? WHERE id=?", (target, row["id"]))
            if target is not None:
                request = row["request_id"]
                if row["kind"] == "decision" and request in decision_relays and target != decision_relays[request]:
                    db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?) ON CONFLICT DO NOTHING", (target, request))
                copy_to_parent(db, thread["channel"], request, target, policy, now=now)
        for event in events:
            reason = _evidence(row, event, target)
            if reason is not None:
                _close(db, row, now, reason, event["id"] if reason == "picked" else None)
                break
        else:
            _pause(db, row, thread["state"] == "blocked_owner", now, policy)


def reconcile(db: sqlite3.Connection, written: Sequence[Written], now: float) -> None:
    """Apply only this transaction's evidence against final task and question pointers."""
    if not written:
        return
    grouped: dict[int, list[sqlite3.Row]] = {}
    for entry in written:
        number, tid = entry[:2]
        changed = len(entry) == 3 and entry[2]
        event = db.execute("SELECT id,type,author,cause,data,? AS assignment_changed FROM events WHERE id=? AND thread_id=?",
                           (changed, number, tid)).fetchone()
        if event is not None and event["type"] != "pickup.nudge":
            grouped.setdefault(tid, []).append(event)
    policy = resolve_board_policy(BoardPolicyContext())
    for tid, events in grouped.items():
        _thread(db, tid, events, now, policy)
