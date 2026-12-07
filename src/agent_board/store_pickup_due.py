"""Advance due pickup stages inside the caller's Store write transaction."""

from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
import sqlite3
from typing import TYPE_CHECKING, Literal

from .board_policy import BoardPolicy, BoardPolicyContext, resolve_board_policy
from .errors import BoardError, StalePickup
from .pickup_timing import PickupTiming, TimingDecision, evaluate_timing
from .states import is_closed
from .store_common import _id_number, _limit
from .store_pickup import _close
from .store_pickup_read import copy_to_parent, target_for
from .store_wake_audit import record_skipped_late

if TYPE_CHECKING:
    from .store import Store


_LOG = logging.getLogger(__name__)
_BATCH_LIMIT = 20
_RETRY_DELAY = 300

WakeStage = Literal["W", "1"]
# A reservation may write wake_attempts only. The caller owns transaction control.
Reserve = Callable[[sqlite3.Connection, int, WakeStage, str, float], object | None]


class _WakeReserveFailed(BoardError):
    code = "wake_reserve_failed"


class _WakeTransactionLost(BoardError):
    code = "wake_transaction_lost"


@dataclass(frozen=True, slots=True)
class DueBatch:
    """Rows visited, nudge events committed, and wake reservations to dispatch after commit."""

    processed: int
    nudges: int
    jobs: tuple[object, ...]


def _timing(row: sqlite3.Row, now: float, policy: BoardPolicy) -> tuple[TimingDecision, float]:
    retry_at = row["armed_at"] + row["paused_s"] + policy.wake_retry_after_seconds
    wake = row["wake_due"]
    # A deadline before the first escalation is W; the escalation deadline is
    # the one retry. A NULL deadline never arms a wake on a migrated pickup.
    timing = evaluate_timing(
        PickupTiming(
            armed_at=row["armed_at"], stage=row["stage"], paused_s=row["paused_s"],
            wake_due=wake if wake is not None and wake < retry_at else None,
            retry_pending=wake is not None,
            first_due_floor=row["next_due"] if row["stage"] == 0 and wake is None else None,
        ),
        now=now,
        policy=policy,
    )
    if row["stage"] == 1 and wake is not None:
        # A pending callback retry can fire before stage 2 without posting a nudge.
        if timing.due_stages:
            timing = replace(timing, wake="skipped_late")
        elif wake <= now:
            timing = replace(timing, wake="retry")
        else:
            next_due = timing.next_due
            timing = replace(timing, next_due=wake if next_due is None else min(next_due, wake))
    return timing, retry_at


def _recipients(db: sqlite3.Connection, channel: str, target: str | None, stages: tuple[int, ...]) -> set[str | None]:
    lead = db.execute(
        """
        SELECT m.agent FROM channels c JOIN team_members m ON m.channel=c.channel AND m.agent=c.lead
        WHERE c.channel=?
        """,
        (channel,),
    ).fetchone()
    lead_name = lead[0] if lead is not None else None
    recipients: set[str | None] = set()
    if 1 in stages:
        coordinator = db.execute(
            """
            SELECT holder.agent FROM team_members target
            JOIN teams t ON t.channel=target.channel AND t.name=target.team
            JOIN team_members holder ON holder.channel=t.channel AND holder.agent=t.coordinator
            WHERE target.channel=? AND target.agent=? AND holder.agent!=target.agent
            """,
            (channel, target),
        ).fetchone()
        recipients.add(coordinator[0] if coordinator is not None else lead_name)
    if 2 in stages or 3 in stages:
        recipients.add(lead_name)
    if 1 in stages or 2 in stages:
        recipients.add(target)
    return recipients - {None}


def _nudge(
    store: "Store", row: sqlite3.Row, target: str | None, now: float, policy: BoardPolicy,
    timing: TimingDecision, stage: int,
) -> None:
    request = row["request_id"]
    waited = int(max(0, now - row["armed_at"] - row["paused_s"]))
    recipients = _recipients(store._db, row["channel"], target, timing.due_stages)
    event = store._write_event(
        row["thread_id"], "pickup.nudge", None, row["thread_state"], now,
        {"request": f"e-{request}", "kind": row["kind"], "target": target,
         "stage": stage, "waited_s": waited, "late": timing.late},
        recipients, cause=request,
    )
    event_id = _id_number(event.id, "e-")
    store._db.execute(
        "INSERT INTO pickup_nudges(pickup_id,stage,event_id) VALUES(?,?,?)", (row["id"], stage, event_id),
    )
    if target is not None and target in recipients:
        copy_to_parent(store._db, row["channel"], event_id, target, policy)


def _reserve(
    db: sqlite3.Connection, pickup_id: int, stage: WakeStage, target: str, now: float, reserve: Reserve,
) -> object | None:
    db.execute("SAVEPOINT pickup_reservation")
    transaction_denied = False

    def authorize(action: int, *_: str | None) -> int:
        nonlocal transaction_denied
        if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
            transaction_denied = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    callback_failed = False
    db.set_authorizer(authorize)
    try:
        job = reserve(db, pickup_id, stage, target, now)
    except Exception:  # contain provider-specific failures only at the injected callback
        job = None
        callback_failed = True
    finally:
        # The Store owns this connection and normally runs without an authorizer.
        db.set_authorizer(None)
    if transaction_denied or not db.in_transaction:
        raise _WakeTransactionLost()
    if callback_failed:
        db.execute("ROLLBACK TO pickup_reservation")
        db.execute("RELEASE pickup_reservation")
        raise _WakeReserveFailed()
    db.execute("RELEASE pickup_reservation")
    return job


def _wake(
    db: sqlite3.Connection, row: sqlite3.Row, target: str | None, timing: TimingDecision,
    retry_at: float, now: float, reserve: Reserve | None,
) -> object | None:
    if target is None or timing.wake is None:
        return None
    if timing.wake == "skipped_late":
        pending_stage: WakeStage = "W" if row["stage"] == 0 and row["wake_due"] < retry_at else "1"
        record_skipped_late(db, row["id"], pending_stage, target, now)
        return None
    if reserve is None:
        return None
    stage: WakeStage = "W" if timing.wake == "initial" else "1"
    return _reserve(db, row["id"], stage, target, now, reserve)


def _advance(store: "Store", row: sqlite3.Row, now: float, policy: BoardPolicy, reserve: Reserve | None) -> tuple[bool, object | None]:
    db = store._db
    if is_closed(row["thread_state"]):
        _close(db, row, now, "done")
        return False, None
    target = target_for(db, row["id"])
    timing, retry_at = _timing(row, now, policy)
    stage = timing.stage
    wake_due = row["wake_due"]
    next_due = timing.next_due
    if timing.wake == "initial":
        wake_due = retry_at
    elif stage is not None or timing.wake == "retry":
        wake_due = None
    if target != row["target"]:
        db.execute("UPDATE pickups SET target=? WHERE id=?", (target, row["id"]))
    if stage is not None:
        _nudge(store, row, target, now, policy, timing, stage)
    # The reservation reads the current target and due deadline inside this savepoint.
    try:
        job = _wake(db, row, target, timing, retry_at, now, reserve)
    except _WakeReserveFailed as error:
        job = None
        _LOG.warning("pickup_reserve_failed pickup=%d code=%s", row["id"], error.code)
        # After the stage-1 nudge, permit one wake-only retry before stage 2.
        retry = now + _RETRY_DELAY
        if stage == 1 and next_due is not None and retry < next_due:
            wake_due = next_due = retry
    changed = db.execute(
        """
        UPDATE pickups SET stage=?,next_due=?,wake_due=?
        WHERE id=? AND stage=? AND closed_at IS NULL AND paused_at IS NULL
        """,
        (stage if stage is not None else row["stage"], next_due, wake_due, row["id"], row["stage"]),
    ).rowcount
    if not changed:
        raise StalePickup()
    return stage is not None, job


def tick(store: "Store", now: float, *, limit: int = _BATCH_LIMIT, reserve: Reserve | None = None) -> DueBatch:
    """Evaluate up to twenty due rows under the caller's BEGIN IMMEDIATE."""
    db = store._db
    rows = db.execute(
        """
        SELECT p.*, th.channel, CASE WHEN th.kind='doc' AND p.kind='review' THEN 'in_review' ELSE COALESCE(t.state,'') END AS thread_state
        FROM pickups p
        JOIN threads th ON th.id=p.thread_id LEFT JOIN tasks t ON t.id=p.thread_id
        WHERE p.closed_at IS NULL AND p.paused_at IS NULL AND p.next_due<=?
        ORDER BY p.next_due,p.id LIMIT ?
        """,
        (now, min(_limit(limit), _BATCH_LIMIT)),
    ).fetchall()
    policy = resolve_board_policy(BoardPolicyContext())
    nudges = 0
    jobs = []
    for row in rows:
        written = len(store._written)
        db.execute("SAVEPOINT pickup_due_row")
        try:
            nudged, job = _advance(store, row, now, policy, reserve)
        except _WakeTransactionLost:
            raise
        except (BoardError, sqlite3.Error) as error:
            db.execute("ROLLBACK TO pickup_due_row")
            del store._written[written:]
            db.execute("UPDATE pickups SET next_due=? WHERE id=?", (now + _RETRY_DELAY, row["id"]))
            code = error.code if isinstance(error, BoardError) else "storage_error"
            _LOG.warning("pickup_row_failed pickup=%d code=%s", row["id"], code)
        else:
            nudges += nudged
            if job is not None:
                jobs.append(job)
        finally:
            if db.in_transaction:
                db.execute("RELEASE pickup_due_row")
    return DueBatch(len(rows), nudges, tuple(jobs))
