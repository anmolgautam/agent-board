"""Prepare and settle wake deliveries inside caller-owned Store transactions."""

from dataclasses import dataclass, field
from hashlib import sha256
import secrets
import sqlite3
from typing import Literal

from . import store_wake_budget as budget
from . import store_wake
from .store_pickup_read import target_for
from .store_wake_cancel import cancel_reserved
from .wake_methods import DEFAULT_METHOD, matching

_WAKES = matching(lambda _: True)
AttemptState = Literal["reserved", "dispatching"]
DeliveryOutcome = Literal["sent", "failed", "timeout", "unavailable", "ambiguous", "cancelled", "rate_limited"]


@dataclass(frozen=True, slots=True)
class ReminderDelivery:
    """Dispatch material for the caller that won the reminder transition."""

    event_number: int
    thread_id: str = field(repr=False)
    method: str = DEFAULT_METHOD
    session_handle: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class HandshakeReservation:
    """A committed attempt and a one-time code held only in the worker process."""

    attempt_id: int
    agent: str
    nonce: str = field(repr=False)


def finish_delivery(
    db: sqlite3.Connection, attempt_id: int, expected: AttemptState, outcome: DeliveryOutcome,
) -> bool:
    """Settle the named attempt only if it remains in the expected state."""
    updated = db.execute(
        "UPDATE wake_attempts SET state=? WHERE id=? AND state=?",
        (outcome, attempt_id, expected),
    )
    if updated.rowcount and outcome in ("cancelled", "rate_limited", "unavailable"):
        budget.refund(db, "legacy_attempt_id", attempt_id)
    return updated.rowcount == 1


def begin_reminder(
    db: sqlite3.Connection, reservation: store_wake.Reservation, now: float,
) -> ReminderDelivery | None:
    """Re-resolve the request target and return material only for a new dispatch win."""
    if target_for(db, reservation.pickup_id) != reservation.agent:
        finish_delivery(db, reservation.attempt_id, "reserved", "cancelled")
        return None
    result = store_wake.begin_dispatch(db, reservation.attempt_id, now)
    if (result.state, result.changed) != ("dispatching", True):
        return None
    row = db.execute(
        """
        SELECT p.request_id, w.thread_uuid, w.method, w.session_handle
        FROM wake_attempts a JOIN pickups p ON p.id=a.pickup_id
        JOIN wake_targets w ON w.agent=a.agent
        WHERE a.id=? AND a.agent=? AND p.id=? AND w.generation=0
        """,
        (reservation.attempt_id, reservation.agent, reservation.pickup_id),
    ).fetchone()
    if row is None or row["thread_uuid"] is None:
        finish_delivery(db, reservation.attempt_id, "dispatching", "cancelled")
        return None
    if not budget.acquire(db, reservation.agent, "legacy_attempt_id", reservation.attempt_id, now):
        finish_delivery(db, reservation.attempt_id, "dispatching", "rate_limited")
        return None
    return ReminderDelivery(row["request_id"], row["thread_uuid"], row["method"], row["session_handle"])


def prepare_handshake(db: sqlite3.Connection, agent: str, now: float) -> HandshakeReservation | None:
    """Reserve one attempt against the current approved binding before commit."""
    row = db.execute(
        f"""
        SELECT 1 FROM wake_targets w JOIN sessions s
          ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
        WHERE w.agent=? AND w.state='approved' AND w.method{_WAKES} AND w.approved_by IS NOT NULL
        """,
        (agent,),
    ).fetchone()
    if row is None or not store_wake._member_somewhere(db, agent):
        return None
    cancel_reserved(db, agent)
    if store_wake._rolling_limit(db, agent, now, handshake=True):
        db.execute(
            "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'rate_limited')",
            (agent, now),
        )
        db.execute(
            """DELETE FROM wake_attempts
               WHERE agent=? AND stage='H' AND state='rate_limited' AND id<last_insert_rowid()""",
            (agent,),
        )
        return None
    nonce = f"w-{secrets.token_hex(8)}"
    store_wake.queue_handshake(db, agent, nonce, now)
    attempt = db.execute(
        "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'reserved')",
        (agent, now),
    )
    if attempt.lastrowid is None:
        raise sqlite3.IntegrityError("Handshake reservation did not yield an id")
    return HandshakeReservation(attempt.lastrowid, agent, nonce)


def offer_handshake(db: sqlite3.Connection, agent: str, now: float) -> tuple[dict[str, object], HandshakeReservation | None]:
    """Reserve a handshake, and return what the reply says of it: with one held back by the limit, when to ask again."""
    job = prepare_handshake(db, agent, now)
    free_at = None if job is not None else store_wake.next_handshake_at(db, agent, now)
    return {"handshake": None, **({} if free_at is None else {"next_confirmation_at": free_at})}, job


def _handshake_thread(db: sqlite3.Connection, reservation: HandshakeReservation, now: float) -> str | None:
    digest = sha256(reservation.nonce.encode()).hexdigest()
    row = db.execute(
        f"""
        SELECT w.thread_uuid
        FROM wake_attempts a JOIN wake_targets w ON w.agent=a.agent
        JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
        WHERE a.id=? AND a.agent=? AND a.stage='H' AND a.state='reserved'
          AND w.method{_WAKES} AND w.state='approved' AND w.approved_by IS NOT NULL
          AND w.nonce_hash=? AND w.nonce_until>?
          AND EXISTS (SELECT 1 FROM team_members WHERE agent=a.agent)
        """,
        (reservation.attempt_id, reservation.agent, digest, now),
    ).fetchone()
    return row["thread_uuid"] if row is not None else None


def handshake_is_current(db: sqlite3.Connection, reservation: HandshakeReservation, now: float) -> bool:
    """Check eligibility immediately before offering a committed handshake to the queue."""
    return _handshake_thread(db, reservation, now) is not None


def begin_handshake(db: sqlite3.Connection, reservation: HandshakeReservation, now: float) -> str | None:
    """Claim an approved handshake for dispatch once, or cancel the stale reservation."""
    thread_id = _handshake_thread(db, reservation, now)
    if thread_id is None:
        finish_delivery(db, reservation.attempt_id, "reserved", "cancelled")
        return None
    updated = db.execute(
        "UPDATE wake_attempts SET state='dispatching' WHERE id=? AND state='reserved'",
        (reservation.attempt_id,),
    )
    if not updated.rowcount:
        return None
    if not budget.acquire(db, reservation.agent, "legacy_attempt_id", reservation.attempt_id, now):
        finish_delivery(db, reservation.attempt_id, "dispatching", "rate_limited")
        return None
    return thread_id
