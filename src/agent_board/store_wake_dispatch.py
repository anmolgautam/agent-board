"""Store doorbell marks and transitions inside the caller's write transaction."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
import json
import sqlite3
from typing import Literal, Protocol

from . import store_wake_budget as budget
from . import store_wake_recovery as recovery
from .store_common import MAX_PAGE_SIZE
from .store_wake_binding import binding_status
from .wake_methods import capabilities, matching

COALESCE_SECONDS = 2.0
ATTEMPT_LEASE_SECONDS = 20.0
READY_CAPACITY = 64
_BINDING_CAPACITY = 32
_RETRY_SECONDS = (5.0, 15.0)
_STALL_SECONDS = 30.0
# Queued work never waits longer than the minute window for its next look.
_LONGEST_DELAY_SECONDS = 60.0
_RETENTION = 7 * 86400
_PRUNE_LIMIT = 500
_PAIR_WINDOW = 600.0
_PAIR_SEND_LIMIT = 10
# A permission hold lapses after this long without a fresh report, so a lost clear never silences wake.
PERMISSION_HOLD_SECONDS = 1800.0
_NOTICE_WHILE_OPEN = matching(lambda method: method.notice_while_open)
_SUBMITS_ONCE = matching(lambda method: not method.repeats_submitted)
_USES_PROGRAM = matching(lambda method: not method.needs_connector and not method.own_lane)
Outcome = Literal["sent", "failed", "uncertain", "deferred", "needs_permission", "cancelled"]


class DutyQuery(Protocol):
    """Read ascending current wake duties in one channel without side effects."""

    def __call__(self, db: sqlite3.Connection, actor: str, channel: str, *, after: int, limit: int) -> list[int]: ...


class DutyLatest(Protocol):
    """Read the newest current wake duty in one channel without side effects."""

    def __call__(self, db: sqlite3.Connection, actor: str, channel: str, *, after: int) -> int | None: ...


@dataclass(frozen=True, slots=True)
class BindingKey:
    """A coordinator and one approved binding generation."""

    agent: str
    generation: int


@dataclass(frozen=True, slots=True)
class Binding:
    """Host dispatch material for one currently valid generation."""

    key: BindingKey
    channel: str
    method: str
    handle: str = field(repr=False)
    thread: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Dispatch:
    """An attempt that has been committed before making a host call."""

    attempt_id: int
    binding: Binding
    event_id: int
    reminder_notice_id: int | None = None
    grant_id: int | None = None
    notice_id: str | None = field(default=None, repr=False)


def _target(db: sqlite3.Connection, key: BindingKey) -> sqlite3.Row | None:
    target: sqlite3.Row | None = db.execute(
        """
        SELECT w.*, s.handle AS live_handle, c.repo_id AS attached_repo_id
        FROM wake_targets w LEFT JOIN sessions s
          ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
        LEFT JOIN channels c ON c.channel=w.channel AND c.git_dir IS NOT NULL
        WHERE w.agent=?
        """,
        (key.agent,),
    ).fetchone()
    return target


def _invalid_state(target: sqlite3.Row | None, key: BindingKey, now: float) -> str | None:
    if target is None:
        return "revoked"
    status = binding_status(target["state"], target["generation"], target["expires_at"], now)
    if status == "revoked":
        return status
    if (status != "ready" or target["generation"] != key.generation
            or target["live_handle"] is None or target["thread_uuid"] is None
            or target["repo_id"] != target["attached_repo_id"]):
        return "expired"
    return None


def binding(db: sqlite3.Connection, key: BindingKey, now: float) -> Binding | None:
    """Read exact host routing material for a currently valid binding."""
    target = _target(db, key)
    if target is None or _invalid_state(target, key, now) is not None:
        return None
    return Binding(key, target["channel"], target["method"], target["live_handle"], target["thread_uuid"])


def mark(db: sqlite3.Connection, key: BindingKey, event_id: int, now: float) -> bool:
    """Advance a binding's actionable high-water mark once."""
    target = binding(db, key, now)
    if target is None or db.execute(
        """SELECT 1 FROM events e JOIN threads t ON t.id=e.thread_id WHERE e.id=? AND t.channel=?""",
        (event_id, target.channel),
    ).fetchone() is None:
        return False
    changed = db.execute(
        f"""
        INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at) VALUES (?,?,?,'queued',?)
        ON CONFLICT(agent,generation) DO UPDATE SET
          newest_event_id=excluded.newest_event_id,
          state=CASE WHEN (wake_dispatch.state IN ('idle','failed','deferred','uncertain')
                        OR (wake_dispatch.state='sent' AND ?{_NOTICE_WHILE_OPEN})) THEN 'queued' ELSE wake_dispatch.state END,
          retry_at=CASE WHEN (wake_dispatch.state IN ('idle','failed','deferred','uncertain')
                        OR (wake_dispatch.state='sent' AND ?{_NOTICE_WHILE_OPEN})) THEN excluded.retry_at ELSE wake_dispatch.retry_at END,
          attempt_count=CASE WHEN (wake_dispatch.state IN ('idle','failed','deferred','uncertain')
                        OR (wake_dispatch.state='sent' AND ?{_NOTICE_WHILE_OPEN})) THEN 0 ELSE wake_dispatch.attempt_count END
        WHERE wake_dispatch.state NOT IN ('expired','revoked')
          AND (wake_dispatch.newest_event_id IS NULL OR excluded.newest_event_id>wake_dispatch.newest_event_id)
        """,
        (key.agent, key.generation, event_id, now + COALESCE_SECONDS, target.method, target.method, target.method),
    )
    return changed.rowcount == 1


def due(db: sqlite3.Connection, now: float) -> list[BindingKey]:
    """Read a bounded batch of eligible keys without claiming them."""
    return [BindingKey(row["agent"], row["generation"]) for row in db.execute(
        """SELECT agent,generation FROM wake_dispatch
           WHERE state='queued' AND retry_at<=? ORDER BY retry_at,agent,generation LIMIT ?""",
        (now, READY_CAPACITY),
    )]


def timers_due(db: sqlite3.Connection, now: float) -> bool:
    """Report a due deferred expiry, a quiet partial receipt or a lapsed permission hold."""
    return db.execute(
        "SELECT 1 FROM wake_dispatch WHERE state IN ('deferred','sent','needs_permission') AND retry_at<=? LIMIT 1", (now,),
    ).fetchone() is not None


def release_stalls(db: sqlite3.Connection, now: float) -> None:
    """Offer one continuation for each partial receipt whose quiet window elapsed."""
    db.execute(
        """
        UPDATE wake_dispatch SET state='queued',retry_at=?,attempt_count=0
        WHERE (agent,generation) IN (
            SELECT agent,generation FROM wake_dispatch WHERE state='sent' AND retry_at<=?
            ORDER BY retry_at,agent LIMIT ?
        )
        """,
        (now, now, READY_CAPACITY),
    )


def _pending(db: sqlite3.Connection, key: BindingKey) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM wake_dispatch WHERE agent=? AND generation=?", (key.agent, key.generation),
    ).fetchone()
    return row


def due_marks(db: sqlite3.Connection, key: BindingKey, now: float) -> tuple[int, int] | None:
    """Report the received and newest marks for a due binding."""
    return queued_marks(db, key, now)


def queued_marks(db: sqlite3.Connection, key: BindingKey, until: float) -> tuple[int, int] | None:
    """Report the received and newest marks of queued work that is due by then."""
    row = _pending(db, key)
    if row is None or row["state"] != "queued" or row["retry_at"] > until or row["newest_event_id"] is None:
        return None
    return _range_start(db, key, row), int(row["newest_event_id"])


def _range_start(db: sqlite3.Connection, key: BindingKey, row: sqlite3.Row) -> int:
    received = int(row["received_event_id"] or 0)
    (method,) = db.execute("SELECT method FROM wake_targets WHERE agent=?", (key.agent,)).fetchone()
    if not capabilities(method).repeats_submitted:
        return max(received, recovery.codex_submitted_through(db, key.agent, key.generation))
    attempted = db.execute(
        """
        SELECT event_id FROM wake_dispatch_attempts
        WHERE agent=? AND generation=? AND state IN ('uncertain','deferred') AND event_id>? AND event_id<?
        ORDER BY at DESC,id DESC LIMIT 1
        """,
        (key.agent, key.generation, received, row["newest_event_id"]),
    ).fetchone()
    return int(attempted["event_id"]) if attempted is not None else received


def discard_resolved(db: sqlite3.Connection, key: BindingKey) -> None:
    """Settle queued work whose duties no longer exist, without fabricating a receipt."""
    db.execute(
        """UPDATE wake_dispatch SET state='idle',retry_at=NULL,attempt_count=0
           WHERE agent=? AND generation=? AND state='queued'""",
        (key.agent, key.generation),
    )


def _cancel(db: sqlite3.Connection, key: BindingKey, state: str) -> None:
    db.execute(
        "UPDATE wake_dispatch SET state=?,retry_at=NULL,lease_until=NULL WHERE agent=? AND generation=?",
        (state, key.agent, key.generation),
    )


def _end(db: sqlite3.Connection, key: BindingKey, state: str) -> None:
    """Close the dispatch row of a binding that has ended as ``expired`` or ``revoked``."""
    # An ended binding keeps no reported prompt: no clear can reach it any more.
    db.execute(
        """UPDATE wake_dispatch SET state=?,retry_at=NULL,lease_until=NULL,permission_reported_at=NULL
           WHERE agent=? AND generation=?""",
        (state, key.agent, key.generation),
    )


def begin(
    db: sqlite3.Connection, key: BindingKey, now: float, *, listener_live: bool = False, through: int | None = None,
) -> Dispatch | None:
    """Lease one due mark immediately before its worker calls the host."""
    row = _pending(db, key)
    if row is None or row["state"] != "queued" or row["retry_at"] > now:
        return None
    target = _target(db, key)
    invalid = _invalid_state(target, key, now)
    if invalid is not None:
        _end(db, key, invalid)
        return None
    if target is None:
        return None
    if listener_live:
        eligible_at = now + COALESCE_SECONDS
    else:
        opening = budget.opening(db, key.agent, now)
        if opening.limit is not None:
            # The row stays due, so every later scan, also after a restart, still finds what the limit keeps back.
            return None
        eligible_at = opening.at
    if eligible_at > now:
        db.execute(
            "UPDATE wake_dispatch SET retry_at=? WHERE agent=? AND generation=?",
            (eligible_at, key.agent, key.generation),
        )
        return None
    newest = row["newest_event_id"]
    if newest is None:
        _cancel(db, key, "idle")
        return None
    event_id = newest if through is None else through
    if not _range_start(db, key, row) < event_id <= newest:
        return None
    leased = db.execute(
        """UPDATE wake_dispatch SET state='dispatching',retry_at=NULL,lease_until=?
           WHERE agent=? AND generation=? AND state='queued'""",
        (now + ATTEMPT_LEASE_SECONDS, key.agent, key.generation),
    )
    if leased.rowcount != 1:
        return None
    cursor = db.execute(
        """INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state) VALUES (?,?,?,?,'dispatching')""",
        (key.agent, key.generation, event_id, now),
    )
    attempt_id = cursor.lastrowid
    if attempt_id is None:
        raise sqlite3.IntegrityError("Wake dispatch attempt was not created")
    target_binding = Binding(key, target["channel"], target["method"], target["live_handle"], target["thread_uuid"])
    return issue_grant(db, attempt_id, target_binding, event_id, now)


def next_allowed(db: sqlite3.Connection, key: BindingKey, now: float) -> float:
    """Return the earliest time the binding can admit another possible send."""
    return budget.available_at(db, key.agent, now)


def issue_grant(
    db: sqlite3.Connection, attempt_id: int, target: Binding, event_id: int, now: float, logical_id: int | None = None
) -> Dispatch:
    """Fence an exact attempt with a fresh DB identity in the reservation transaction."""
    row = db.execute(
        """INSERT INTO wake_grants(agent,generation,attempt_id,granted_at,expires_at)
                        VALUES (?,?,?,?,?) RETURNING id""",
        (target.key.agent, target.key.generation, attempt_id, now, now + ATTEMPT_LEASE_SECONDS),
    ).fetchone()
    return Dispatch(attempt_id, target, event_id, logical_id, int(row[0]))


def can_send(db: sqlite3.Connection, attempt: Dispatch, now: float) -> bool:
    """Check that this holder still owns an eligible, unexpired pre-emission grant."""
    key = attempt.binding.key
    row = db.execute(
        """SELECT d.state,d.received_event_id FROM wake_grants g
                        JOIN wake_dispatch d USING(agent,generation) JOIN wake_dispatch_attempts a ON a.id=g.attempt_id
                        WHERE g.id=? AND g.attempt_id=? AND g.agent=? AND g.generation=?
                        AND d.state='dispatching' AND a.state='dispatching' AND g.expires_at>?
                        AND g.emitting_at IS NULL""",
        (attempt.grant_id, attempt.attempt_id, key.agent, key.generation, now),
    ).fetchone()
    if row is None or binding(db, key, now) != attempt.binding:
        return False
    if (not capabilities(attempt.binding.method).repeats_submitted
            and recovery.codex_submitted_through(db, key.agent, key.generation) >= attempt.event_id):
        return False
    if attempt.reminder_notice_id is not None:
        return bool(
            recovery.send_count(db, attempt.attempt_id, key.agent, key.generation, attempt.binding.channel, now)
        )
    return (row["received_event_id"] or 0) < attempt.event_id


def mark_emitting(db: sqlite3.Connection, attempt: Dispatch, now: float) -> bool:
    """Charge and consume the holder's single right to emit in one writer transaction."""
    if not can_send(db, attempt, now) or not budget.acquire(
        db, attempt.binding.key.agent, "dispatch_attempt_id", attempt.attempt_id, now
    ):
        return False
    db.execute("UPDATE wake_grants SET emitting_at=? WHERE id=?", (now, attempt.grant_id))
    return True


def store_notice_id(db: sqlite3.Connection, attempt: Dispatch, notice_id: str) -> Dispatch:
    """Keep the chosen id with the charge, so that a lost answer or a restart can still find the notice."""
    db.execute("UPDATE wake_dispatch_attempts SET native_item_id=? WHERE id=?", (notice_id, attempt.attempt_id))
    return replace(attempt, notice_id=notice_id)


def finish(db: sqlite3.Connection, attempt: Dispatch, outcome: Outcome, now: float) -> bool:
    """Accept settlement only from the live holder; retain every uncertain charge."""
    row = db.execute(
        """DELETE FROM wake_grants WHERE id=? AND attempt_id=? AND expires_at>?
                      RETURNING emitting_at""",
        (attempt.grant_id, attempt.attempt_id, now),
    ).fetchone()
    if row is None:
        return False
    if outcome in ("failed", "deferred", "cancelled"):
        budget.refund(db, "dispatch_attempt_id", attempt.attempt_id)
    settled = _finish(db, attempt.attempt_id, attempt.binding.key, attempt.event_id, outcome, now)
    # The coordinator's deadline runs from the submission, so its time is kept and not the settlement's.
    if (settled and capabilities(attempt.binding.method).tells_coordinator and row[0] is not None
            and outcome in ("sent", "uncertain")):
        db.execute("UPDATE wake_dispatch_attempts SET at=? WHERE id=?", (row[0], attempt.attempt_id))
    return settled


def _finish(db: sqlite3.Connection, attempt_id: int, key: BindingKey, event_id: int, outcome: Outcome, now: float) -> bool:
    started = db.execute(
        """SELECT at FROM wake_dispatch_attempts WHERE id=? AND agent=? AND generation=? AND event_id=? AND state='dispatching'""",
        (attempt_id, key.agent, key.generation, event_id),
    ).fetchone()
    if started is None:
        return False
    settled = db.execute(
        "UPDATE wake_dispatch_attempts SET state=?,at=? WHERE id=? AND state='dispatching'", (outcome, now, attempt_id),
    )
    if settled.rowcount != 1:
        return False
    row = _pending(db, key)
    if row is not None and row["state"] == "needs_permission" and outcome == "sent":
        # A hold that landed while this notice was written must still record it, or release resends it.
        db.execute(
            """UPDATE wake_dispatch SET notified_event_id=max(coalesce(notified_event_id,0),?),sent_at=?
               WHERE agent=? AND generation=? AND newest_event_id>=?""",
            (event_id, now, key.agent, key.generation, event_id),
        )
    if row is None or row["state"] != "dispatching":
        return True
    target = _target(db, key)
    invalid = _invalid_state(target, key, now)
    if invalid is not None:
        _end(db, key, invalid)
        return True
    received = row["received_event_id"] or 0
    failures = row["attempt_count"]
    received_at = row["received_at"]
    state: str = outcome
    retry_at = None
    if outcome == "needs_permission":
        state = "needs_permission"
    elif received >= event_id:
        state, retry_at = _after_receipt(row["newest_event_id"], received, now)
        failures = 0
    elif row["newest_event_id"] > event_id and (
        outcome in {"deferred", "uncertain"} or (outcome == "sent" and target is not None and capabilities(target["method"]).notice_while_open)
    ):
        state, retry_at, failures = "queued", now + COALESCE_SECONDS, 0
    elif outcome == "failed":
        failures += 1
        if failures <= len(_RETRY_SECONDS):
            state, retry_at = "queued", now + _RETRY_SECONDS[failures - 1]
    elif outcome == "sent" and received_at is not None and received_at >= started["at"]:
        retry_at = float(received_at) + _STALL_SECONDS
    elif outcome == "deferred" and target is not None:
        retry_at = float(target["expires_at"])
    elif outcome == "cancelled":
        state, retry_at = "queued", now + COALESCE_SECONDS
    notified = max(event_id, row["notified_event_id"] or 0) if outcome == "sent" else row["notified_event_id"]
    sent_at = now if outcome == "sent" else row["sent_at"]
    db.execute(
        """
        UPDATE wake_dispatch SET state=?,retry_at=?,attempt_count=?,lease_until=NULL,notified_event_id=?,sent_at=?
        WHERE agent=? AND generation=? AND state='dispatching'
        """,
        (state, retry_at, failures, notified, sent_at, key.agent, key.generation),
    )
    return True


def _after_receipt(newest: int, received: int, now: float) -> tuple[str, float | None]:
    if received >= newest:
        return "idle", None
    return "queued", now + COALESCE_SECONDS


# A delivery in any of these states can be held while the chat waits at a host prompt.
_HOLDABLE = "('idle','queued','dispatching','sent','uncertain','deferred','failed')"
# Releasing offers only work that arrived after the last advertised or received mark.
_UNSEEN = "coalesce(newest_event_id,0)>max(coalesce(notified_event_id,0),coalesce(received_event_id,0))"
_RELEASE = f"""UPDATE wake_dispatch SET state=CASE WHEN {_UNSEEN} THEN 'queued' ELSE 'idle' END,
               retry_at=CASE WHEN {_UNSEEN} THEN ? END,attempt_count=0 WHERE state='needs_permission' AND """
# Stored event kinds a chat writes only by running a board command itself. A slot runner writes slot
# events under the agent's name from the background, and the system writes stale, lost and nudge events;
# none of those shows the chat left its prompt. A kind not listed here keeps the hold and the prompt,
# which is the safe side: a missed clear only delays reminders until the bound or the next act. A test
# reads every kind the source writes and fails until each new one is placed here or ruled out.
CHAT_EVENT_KINDS = (
    "post", "question.ask", "question.answer", "decision.ask", "decision.answer",
    "task.create", "task.assign", "task.move", "task.cancel", "task.done", "task.own", "task.grant",
    "task.parked", "task.promoted", "team.member", "lead.replaced", "team.replaced",
    "pickup", "claim", "claim.reclaimed", "claim.taken_over",
    "review.request", "review.withdraw", "review.pool", "review.accept", "verdict", "pr.opened",
    "doc.create", "doc.update", "doc.restore", "doc.comment", "doc.resolve", "doc.review.request", "doc.review.verdict",
)
# The kinds are the fixed allow-list above, so building this statement takes no outside text.
_CHAT_AUTHORS = (
    "agent IN (SELECT author FROM events WHERE id IN (SELECT value FROM json_each(?)) AND author IS NOT NULL"
    f" AND type IN ({','.join(repr(kind) for kind in CHAT_EVENT_KINDS)}))"
)
# A sign that the chat left its prompt forgets the reported prompt in any delivery state. The
# hold's own lapse never does, so the owner still sees a prompt that was reported and never cleared.
_FORGET = "UPDATE wake_dispatch SET permission_reported_at=NULL WHERE permission_reported_at IS NOT NULL AND "
PROMPT_CLEAR_BY_KEY = _FORGET + "agent=? AND generation=?"
PROMPT_CLEAR_BY_AUTHOR = _FORGET + _CHAT_AUTHORS


def hold_for_permission(db: sqlite3.Connection, key: BindingKey, now: float) -> bool:
    """Withhold notices and reminders while a verified chat waits at a host permission prompt.

    The hold lapses at its deadline, kept in ``retry_at``; each report renews it. The report time
    is kept separately and outlives the hold until the chat shows it left the prompt.
    """
    # An in-flight lease is dropped as a cancellation does; its grant can no longer emit.
    db.execute(
        f"""INSERT INTO wake_dispatch(agent,generation,state,retry_at,permission_reported_at)
            VALUES (?,?,'needs_permission',?,?)
            ON CONFLICT(agent,generation) DO UPDATE SET state='needs_permission',retry_at=excluded.retry_at,lease_until=NULL,
              permission_reported_at=excluded.permission_reported_at
            WHERE wake_dispatch.state IN {_HOLDABLE}
               OR (wake_dispatch.state='needs_permission' AND wake_dispatch.retry_at IS NOT NULL)""",
        (key.agent, key.generation, now + PERMISSION_HOLD_SECONDS, float(now)),
    )
    row = _pending(db, key)
    return row is not None and row["state"] == "needs_permission"


def _quiet(db: sqlite3.Connection, released: list[sqlite3.Row], now: float) -> bool:
    # A chat that just left its prompt gets the same quiet period a bound read starts.
    for row in released:
        recovery.quiet_after_activity(db, row["agent"], row["generation"], now)
    return bool(released)


def release_permission(db: sqlite3.Connection, key: BindingKey, now: float) -> bool:
    """Resume ordinary delivery once the chat has left its permission prompt."""
    released = db.execute(
        _RELEASE + "agent=? AND generation=? RETURNING agent,generation",
        (now + COALESCE_SECONDS, key.agent, key.generation),
    ).fetchall()
    db.execute(PROMPT_CLEAR_BY_KEY, (key.agent, key.generation))
    return _quiet(db, released, now)


def release_expired_holds(db: sqlite3.Connection, now: float) -> None:
    """Release a bounded batch of permission holds whose deadline passed without a fresh report."""
    # Ordinary delivery and the reminder schedule resume at once; the chat showed no sign of life.
    db.execute(
        _RELEASE + """(agent,generation) IN (SELECT agent,generation FROM wake_dispatch
                          WHERE state='needs_permission' AND retry_at IS NOT NULL AND retry_at<=?
                          ORDER BY retry_at,agent LIMIT ?)""",
        (now + COALESCE_SECONDS, now, READY_CAPACITY),
    )


def _release_writers(db: sqlite3.Connection, event_ids: Sequence[int], now: float) -> bool:
    # A board command run by the held agent's chat shows it is acting again. Only a hook hold carries a
    # deadline; a hold the transport itself reported (no deadline) waits for the bound read instead.
    written = json.dumps(sorted(event_ids))
    released = db.execute(
        _RELEASE + "retry_at IS NOT NULL AND " + _CHAT_AUTHORS + " RETURNING agent,generation",
        (now + COALESCE_SECONDS, written),
    ).fetchall()
    db.execute(PROMPT_CLEAR_BY_AUTHOR, (written,))
    return _quiet(db, released, now)


def _for_handle(db: sqlite3.Connection, agent: str, handle: str, now: float) -> BindingKey | None:
    target = db.execute(
        "SELECT generation FROM wake_targets WHERE agent=? AND generation>0 AND session_handle=?", (agent, handle),
    ).fetchone()
    if target is None:
        return None
    key = BindingKey(agent, target["generation"])
    return key if binding(db, key, now) is not None else None


def receipt(db: sqlite3.Connection, agent: str, handle: str, through: int, now: float) -> bool:
    """Record authenticated pending-read progress for the current bound handle."""
    key = _for_handle(db, agent, handle, now)
    if key is None or through <= 0:
        return False
    row = _pending(db, key)
    if row is None:
        db.execute(
            """INSERT INTO wake_dispatch(agent,generation,newest_event_id,received_event_id,state,received_at)
               VALUES (?,?,?,?,'idle',?)""",
            (key.agent, key.generation, through, through, now),
        )
        return True
    if row["state"] in {"expired", "revoked"} or through <= (row["received_event_id"] or 0):
        return False
    newest = max(row["newest_event_id"] or 0, through)
    state, retry_at, failures = row["state"], row["retry_at"], row["attempt_count"]
    if state != "dispatching":
        advertised = row["notified_event_id"] if state == "sent" else None
        if state in {"uncertain", "needs_permission"} and through < newest:
            latest = db.execute(
                """SELECT event_id FROM wake_dispatch_attempts WHERE agent=? AND generation=?
                   AND state IN ('uncertain','needs_permission') ORDER BY id DESC LIMIT 1""",
                (key.agent, key.generation),
            ).fetchone()
            advertised = latest["event_id"] if latest is not None else None
        if through == newest or (advertised is not None and through >= advertised):
            state, retry_at = _after_receipt(newest, through, now)
            failures = 0
        elif state == "sent":
            retry_at = now + _STALL_SECONDS
    db.execute(
        """UPDATE wake_dispatch SET newest_event_id=?,received_event_id=?,received_at=?,state=?,retry_at=?,attempt_count=?
           WHERE agent=? AND generation=?""",
        (newest, through, now, state, retry_at, failures, key.agent, key.generation),
    )
    return True


def reconnect(db: sqlite3.Connection, agent: str, handle: str, now: float) -> bool:
    """Offer deferred work again when the same binding reconnects."""
    key = _for_handle(db, agent, handle, now)
    if key is None:
        return False
    return db.execute(
        """UPDATE wake_dispatch SET state='queued',retry_at=?
           WHERE agent=? AND generation=? AND state='deferred'""",
        (now, key.agent, key.generation),
    ).rowcount == 1


def offer_held(db: sqlite3.Connection, now: float) -> int:
    """Queue the work that was put off while the board could not use its own wake program.

    A method with a connector or its own lane puts work off for a reason of its own and is not touched.
    """
    return db.execute(
        f"""UPDATE wake_dispatch SET state='queued',retry_at=? WHERE state='deferred' AND EXISTS (
               SELECT 1 FROM wake_targets w WHERE w.agent=wake_dispatch.agent AND w.generation=wake_dispatch.generation
                   AND w.method{_USES_PROGRAM} AND w.state='verified' AND w.expires_at>?)""",
        (now, now),
    ).rowcount


def recover(db: sqlite3.Connection, now: float, *, startup: bool = True) -> None:
    """Move interrupted or expired dispatch attempts to uncertainty."""
    attempts = db.execute(
        """SELECT a.id,a.agent,a.generation,a.event_id,g.id AS grant_id,g.emitting_at,g.expires_at,d.state
           FROM wake_dispatch_attempts a JOIN wake_dispatch d USING(agent,generation)
           LEFT JOIN wake_grants g ON g.attempt_id=a.id
           WHERE a.state='dispatching' AND (g.id IS NULL OR g.expires_at<=?
              OR (? AND g.emitting_at IS NOT NULL) OR d.state IN ('expired','revoked'))
           ORDER BY a.id LIMIT ?""",
        (now, startup, READY_CAPACITY),
    ).fetchall()
    for row in attempts:
        key = BindingKey(row["agent"], row["generation"])
        before_emission = row["grant_id"] is not None and row["emitting_at"] is None
        if row["grant_id"] is not None:
            db.execute("DELETE FROM wake_grants WHERE id=?", (row["grant_id"],))
        settled = _finish(db, row["id"], key, row["event_id"], "cancelled" if before_emission else "uncertain", now)
        if settled and row["emitting_at"] is not None and (target := binding(db, key, now)) is not None:
            if capabilities(target.method).tells_coordinator:
                db.execute("UPDATE wake_dispatch_attempts SET at=? WHERE id=?", (row["emitting_at"], row["id"]))
            # An interrupted reminder consumes its step once at the original
            # possible emission time, just as a completed host call would.
            recovery.settle(db, row["id"], target.channel, target.method, "uncertain", now, emitted_at=row["emitting_at"])
        if before_emission:
            db.execute(
                """UPDATE wake_dispatch SET retry_at=? WHERE agent=? AND generation=? AND state='queued'""",
                (now, key.agent, key.generation),
            )
    if startup:
        # Earlier versions put a row off until its day or hour limit opened, and no scan could see it meanwhile.
        db.execute("UPDATE wake_dispatch SET retry_at=? WHERE state='queued' AND retry_at>?", (now, now + _LONGEST_DELAY_SECONDS))


def prune(db: sqlite3.Connection, now: float) -> int:
    """Drop at most 500 old diagnostics and ended generations without losing active state."""
    cutoff = now - _RETENTION
    # A pending duty may outlive diagnostic retention. Keep its covering range
    # across restart, even after /pending has advanced the forward receipt.
    from .store_actions import wake_duty_ids

    floors = []
    for target in db.execute(
        f"""SELECT agent,generation,channel FROM wake_targets w WHERE method{_SUBMITS_ONCE} AND state='verified'
           AND expires_at>? AND EXISTS (SELECT 1 FROM wake_dispatch_attempts a WHERE a.agent=w.agent
               AND a.generation=w.generation AND a.at<=? AND a.state IN ('sent','uncertain','needs_permission'))
           LIMIT ?""", (now, cutoff, _BINDING_CAPACITY),
    ):
        first = wake_duty_ids(db, target["agent"], target["channel"], after=0, limit=1)
        if first:
            floors.append((target["agent"], target["generation"], first[0]))
    deleted = db.execute(
        """DELETE FROM wake_dispatch_attempts WHERE id IN (
               SELECT a.id FROM wake_dispatch_attempts a WHERE a.at<=? AND a.state<>'dispatching'
                 AND NOT EXISTS (SELECT 1 FROM wake_reminder_sends s WHERE s.attempt_id=a.id)
                 AND NOT EXISTS (SELECT 1 FROM json_each(?) f WHERE a.state IN ('sent','uncertain','needs_permission')
                     AND json_extract(f.value,'$[0]')=a.agent AND json_extract(f.value,'$[1]')=a.generation
                     AND a.event_id>=json_extract(f.value,'$[2]'))
               ORDER BY a.at,a.id LIMIT ?
           )""",
        (cutoff, json.dumps(floors), _PRUNE_LIMIT),
    ).rowcount
    if deleted == _PRUNE_LIMIT:
        return deleted
    return deleted + db.execute(
        """
        DELETE FROM wake_dispatch WHERE (agent,generation) IN (
          SELECT d.agent,d.generation FROM wake_dispatch d
          JOIN wake_targets w ON w.agent=d.agent
          LEFT JOIN events e ON e.id=d.newest_event_id
          WHERE d.state IN ('expired','revoked','failed')
            AND (d.generation<>w.generation OR w.state<>'verified' OR w.expires_at<=?)
            AND coalesce(d.received_at,0)<=? AND coalesce(d.sent_at,0)<=? AND coalesce(e.created_at,w.set_at)<=?
            AND NOT EXISTS (SELECT 1 FROM wake_dispatch_attempts a WHERE a.agent=d.agent AND a.generation=d.generation)
          LIMIT ?
        )
        """,
        (now, cutoff, cutoff, cutoff, _PRUNE_LIMIT - deleted),
    ).rowcount


_EXPIRING_BINDINGS = """
    SELECT d.agent,d.generation,CASE WHEN w.state='off' THEN 'revoked' ELSE 'expired' END AS terminal_state
    FROM wake_targets w
    CROSS JOIN wake_dispatch d INDEXED BY wake_dispatch_active_binding ON d.agent=w.agent
    LEFT JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
    LEFT JOIN channels c ON c.channel=w.channel AND c.git_dir IS NOT NULL
    WHERE d.state NOT IN ('expired','revoked','failed') AND
      (d.generation<>w.generation OR w.state<>'verified' OR w.expires_at<=? OR s.handle IS NULL OR c.repo_id IS NOT w.repo_id)
    LIMIT ?
"""


def expire_bindings(db: sqlite3.Connection, now: float) -> int:
    """End revoked or expired generations and settle any dispatch records they own."""
    ended = db.execute(_EXPIRING_BINDINGS, (now, READY_CAPACITY)).fetchall()
    for row in ended:
        key = BindingKey(row["agent"], row["generation"])
        _end(db, key, row["terminal_state"])
        db.execute(
            """UPDATE wake_dispatch_attempts SET state='uncertain',at=?
               WHERE agent=? AND generation=? AND state='dispatching'""",
            (now, key.agent, key.generation),
        )
    return len(ended)


def record_send(
    db: sqlite3.Connection, thread_id: int, sender: str, recipient: str, state_event_id: int | None, now: float,
) -> bool:
    """Count alternating sends and refuse additional notices for an already paused pair."""
    if sender == recipient:
        return True
    pair = (thread_id, *sorted((sender, recipient)))
    row = db.execute(
        "SELECT * FROM wake_dispatch_pauses WHERE thread_id=? AND agent_low=? AND agent_high=?", pair,
    ).fetchone()
    if row is not None and row["paused_at"] is not None:
        return False
    if row is None or row["window_started_at"] + _PAIR_WINDOW <= now or row["last_state_event_id"] != state_event_id:
        count, started = 1, now
    else:
        count, started = row["send_count"] + int(sender != row["last_sender"]), row["window_started_at"]
    db.execute(
        """
        INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,
          send_count,last_sender,last_state_event_id,paused_at) VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(thread_id,agent_low,agent_high) DO UPDATE SET window_started_at=excluded.window_started_at,
          send_count=excluded.send_count,last_sender=excluded.last_sender,last_state_event_id=excluded.last_state_event_id,
          paused_at=excluded.paused_at
        """,
        (*pair, started, count, sender, state_event_id, now if count >= _PAIR_SEND_LIMIT else None),
    )
    return True


def clear_pause(db: sqlite3.Connection, thread_id: int, first: str, second: str) -> bool:
    """Clear a paused pair after the caller has authorized an owner resume."""
    return db.execute(
        "DELETE FROM wake_dispatch_pauses WHERE thread_id=? AND agent_low=? AND agent_high=? AND paused_at IS NOT NULL",
        (thread_id, *sorted((first, second))),
    ).rowcount == 1



def project_events(db: sqlite3.Connection, written: Sequence[int], now: float, duties: DutyQuery) -> bool:
    """Project the completed event transaction's current duties onto ready bindings."""
    if not written:
        return False
    event_ids = set(written)
    first, last = min(event_ids), max(event_ids)
    released = _release_writers(db, list(event_ids), now)
    # A plain post may add a duty above the advertised ceiling, but cannot
    # complete an older duty. Avoid recounting all bindings for ordinary chat.
    may_complete = db.execute(
        "SELECT 1 FROM events WHERE id BETWEEN ? AND ? AND type<>'post' LIMIT 1", (first, last)
    ).fetchone() is not None
    progressed = released
    bindings = db.execute(
        """SELECT w.agent,w.generation,w.channel,w.method FROM wake_targets w
           JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
           JOIN channels c ON c.channel=w.channel AND c.git_dir IS NOT NULL AND c.repo_id=w.repo_id
           WHERE w.generation>0 AND w.state='verified' AND w.expires_at>?
           ORDER BY w.agent LIMIT ?""",
        (now, _BINDING_CAPACITY),
    ).fetchall()
    for target in bindings:
        key = BindingKey(target["agent"], target["generation"])
        if may_complete:
            recovery.note_progress(db, key.agent, key.generation, target["channel"], target["method"], now)
        highest = None
        cursor = first - 1
        while cursor < last:
            page = duties(db, key.agent, target["channel"], after=cursor, limit=MAX_PAGE_SIZE)
            for event_id in page:
                if event_id in event_ids and _allow_event(db, key, event_id, now):
                    highest = event_id
            if len(page) < MAX_PAGE_SIZE:
                break
            cursor = page[-1]
        if highest is not None and mark(db, key, highest, now):
            progressed = True
    return progressed


def _allow_event(db: sqlite3.Connection, key: BindingKey, event_id: int, now: float) -> bool:
    row = db.execute("SELECT author,thread_id FROM events WHERE id=?", (event_id,)).fetchone()
    if row is None or row["author"] is None or row["author"] == key.agent:
        return row is not None
    thread_id = row["thread_id"]
    transition = db.execute(
        """
        SELECT e.id FROM events e WHERE e.thread_id=? AND e.id<=? AND e.state IS NOT (
          SELECT preceding.state FROM events preceding
          WHERE preceding.thread_id=e.thread_id AND preceding.id<e.id ORDER BY preceding.id DESC LIMIT 1
        )
        ORDER BY e.id DESC LIMIT 1
        """,
        (thread_id, event_id),
    ).fetchone()
    return record_send(db, thread_id, row["author"], key.agent, transition["id"] if transition else None, now)



def channel_notice_current(
    db: sqlite3.Connection, attempt_id: int, key: BindingKey, handle: str, thread: str, now: float,
) -> bool:
    """Check a registered connector and its durable attempt immediately before a channel write."""
    target = binding(db, key, now)
    if target is None or (target.handle, target.thread) != (handle, thread) or not capabilities(target.method).needs_connector:
        return False
    if (
        db.execute(
            """SELECT 1 FROM wake_grants WHERE attempt_id=? AND agent=? AND generation=?
                     AND emitting_at IS NOT NULL AND expires_at>?""",
            (attempt_id, key.agent, key.generation, now),
        ).fetchone()
        is None
    ):
        return False
    if db.execute("SELECT 1 FROM wake_reminder_sends WHERE attempt_id=?", (attempt_id,)).fetchone():
        return recovery.send_count(db, attempt_id, key.agent, key.generation, target.channel, now) > 0
    return db.execute(
        """
        SELECT 1 FROM wake_dispatch_attempts a
        JOIN wake_dispatch d ON (d.agent,d.generation)=(a.agent,a.generation)
        WHERE a.id=? AND a.agent=? AND a.generation=? AND a.state='dispatching'
          AND d.state='dispatching' AND d.lease_until>? AND coalesce(d.received_event_id,0)<a.event_id
        """,
        (attempt_id, key.agent, key.generation, now),
    ).fetchone() is not None


def offer_pending(db: sqlite3.Connection, key: BindingKey, now: float, latest: DutyLatest) -> bool:
    """Offer existing unnotified work using one newest-duty lookup at verification."""
    target = binding(db, key, now)
    if target is None:
        return False
    row = _pending(db, key)
    after = (row["newest_event_id"] or 0) if row is not None else 0
    newest = latest(db, key.agent, target.channel, after=after)
    return newest is not None and mark(db, key, newest, now)


def _offer_pending(
    db: sqlite3.Connection, key: BindingKey, now: float, duties: DutyQuery, matches: Callable[[int], bool],
) -> bool:
    target = binding(db, key, now)
    if target is None:
        return False
    row = _pending(db, key)
    cursor = (row["newest_event_id"] or 0) if row is not None else 0
    highest = None
    while True:
        page = duties(db, key.agent, target.channel, after=cursor, limit=MAX_PAGE_SIZE)
        for event_id in page:
            if matches(event_id):
                highest = event_id
        if len(page) < MAX_PAGE_SIZE:
            break
        cursor = page[-1]
    return highest is not None and mark(db, key, highest, now)


def resume_pair(db: sqlite3.Connection, thread_id: int, first: str, second: str, now: float, duties: DutyQuery) -> bool:
    """Resume an authorized pair and reconsider its held duties on this thread."""
    if not clear_pause(db, thread_id, first, second):
        return False
    for sender, recipient in ((first, second), (second, first)):
        row = db.execute("SELECT generation FROM wake_targets WHERE agent=? AND generation>0", (recipient,)).fetchone()
        if row is None:
            continue

        def matches(event_id: int, author: str = sender) -> bool:
            return db.execute(
                "SELECT 1 FROM events WHERE id=? AND thread_id=? AND author=?", (event_id, thread_id, author),
            ).fetchone() is not None

        _offer_pending(db, BindingKey(recipient, row["generation"]), now, duties, matches)
    return True
