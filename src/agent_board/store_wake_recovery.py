"""Track bounded recovery of unfinished duties separately from the forward receipt."""

from collections.abc import Callable
from dataclasses import dataclass
import sqlite3
from typing import TYPE_CHECKING

from .wake_methods import capabilities

if TYPE_CHECKING:
    from .store_tx import Tx

RETRY_DELAYS = capabilities("claude_channel").reminder_delays
CODEX_RETRY_DELAYS = capabilities("codex_queue").reminder_delays
PICKUP_HOLD = 1800.0
READ_QUIET = 60.0
READ_DELAY_CAP = 300.0
STALL_AFTER = 3600.0
MAX_RETRIES = 2
RETENTION = 7 * 86400.0
DUE_QUERY = """SELECT id,agent,generation FROM wake_reminders WHERE state IN ('queued','sent')
               AND due_at<=? ORDER BY due_at,id LIMIT ?"""
_ACTIVE = """SELECT * FROM wake_reminders WHERE agent=? AND generation=? AND state IN ('queued','sent')"""


@dataclass(frozen=True)
class Offer:
    """An eligible reminder and the current count of duties it can cover."""

    reminder_id: int
    count: int
    through: int


def _counts(
    db: sqlite3.Connection, agent: str, channel: str, through: int, now: float
) -> tuple[int, int, int, float | None]:
    # store_actions imports store_identity, which reaches this module through store_wake_dispatch.
    from .store_actions import recovery_counts

    return recovery_counts(db, agent, channel, through, now - PICKUP_HOLD)


def delays(method: str) -> tuple[float, ...]:
    """Return the retry schedule for this binding's current transport."""
    return capabilities(method).reminder_delays


def release_resolved_send(db: sqlite3.Connection, agent: str, generation: int, through: int, now: float) -> None:
    """Release only the still-sent forward range whose last eligible duty has resolved."""
    # store_wake_dispatch imports store_wake_recovery. Keep this import local
    # until the shared coalescing policy moves below both modules.
    from .store_wake_dispatch import COALESCE_SECONDS

    db.execute(
        """UPDATE wake_dispatch SET
           state=CASE WHEN newest_event_id>? THEN 'queued' ELSE 'idle' END,
           retry_at=CASE WHEN newest_event_id>? THEN max(?, (SELECT created_at FROM events WHERE id=newest_event_id)+?) END,
           attempt_count=0 WHERE agent=? AND generation=? AND state='sent' AND notified_event_id<=?""",
        (through, through, now, COALESCE_SECONDS, agent, generation, through),
    )


def _attempt_watch(db: sqlite3.Connection, attempt: int) -> sqlite3.Row | None:
    owner: sqlite3.Row | None = db.execute(
        """SELECT r.* FROM wake_reminder_sends s JOIN wake_reminders r ON r.id=s.reminder_id
           WHERE s.attempt_id=?""", (attempt,),
    ).fetchone()
    return owner


def _continue_owned_watch(
    db: sqlite3.Connection, owner: sqlite3.Row, channel: str, method: str, through: int, now: float,
) -> bool:
    agent, generation = owner["agent"], owner["generation"]
    ceiling = owner["through_event_id"]
    through = max(through, ceiling)
    count, _, _, _ = _counts(db, agent, channel, through, now)
    if not count:
        return False
    covered = _counts(db, agent, channel, ceiling, now)[0] if through > ceiling else count
    if count > covered:
        # A newer read receives its own recovery schedule without attributing it
        # to the historical attempt or changing its recorded delivery.
        receipt = db.execute(
            "SELECT received_event_id,received_at FROM wake_dispatch WHERE agent=? AND generation=?",
            (agent, generation),
        ).fetchone()
        if receipt is not None and (receipt["received_event_id"] or 0) >= through and receipt["received_at"] is not None:
            now = receipt["received_at"]
        return watch(db, agent, generation, channel, method, None, through, now)
    # The original range remains open despite its reminder ending. Continue its
    # existing schedule without reusing the attempt or giving it another budget.
    db.execute(
        """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,
                                     baseline_at,due_at,step,state,sent_at,transport_retries)
           VALUES (?,?,?,?,?,?,?,'queued',?,?)""",
        (agent, generation, ceiling, count, owner["baseline_at"], owner["due_at"], owner["step"],
         owner["sent_at"], owner["transport_retries"]),
    )
    return True


def watch(
    db: sqlite3.Connection,
    agent: str,
    generation: int,
    channel: str,
    method: str,
    attempt_id: int | None,
    through: int,
    now: float,
) -> bool:
    """Watch the range after an initial emission or successful authenticated read."""
    if db.execute(_ACTIVE, (agent, generation)).fetchone():
        return True
    if attempt_id is not None:
        owner = _attempt_watch(db, attempt_id)
        if owner is not None:
            # Attempt ownership is permanent, even if its reminder has ended.
            if (owner["agent"], owner["generation"]) != (agent, generation):
                return False
            return _continue_owned_watch(db, owner, channel, method, through, now)
    count, _, _, _ = _counts(db, agent, channel, through, now)
    if not count:
        return False
    state = "sent" if attempt_id is not None else "queued"
    row = db.execute(
        """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,
                        baseline_at,due_at,step,state,sent_at)
                        VALUES (?,?,?,?,?,?,0,?,?) RETURNING id""",
        (
            agent,
            generation,
            through,
            count,
            now,
            now + delays(method)[0],
            state,
            now if attempt_id is not None else None,
        ),
    ).fetchone()
    if attempt_id is not None:
        db.execute("INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES (?,?,?,?)", (agent, generation, row[0], attempt_id))
    return True


def read_snapshot(db: sqlite3.Connection, agent: str, generation: int) -> int | None:
    """Pin the latest possible emission visible when the authenticated response starts."""
    row = db.execute(
        """SELECT s.attempt_id FROM wake_reminders r
           JOIN wake_reminder_sends s ON s.reminder_id=r.id
           JOIN wake_dispatch_attempts a ON a.id=s.attempt_id
           LEFT JOIN wake_grants g ON g.agent=s.agent AND g.generation=s.generation AND g.attempt_id=a.id
           WHERE r.agent=? AND r.generation=? AND r.state IN ('queued','sent')
             AND (a.state IN ('sent','uncertain','needs_permission') OR g.emitting_at IS NOT NULL)
           ORDER BY s.attempt_id DESC LIMIT 1""",
        (agent, generation),
    ).fetchone()
    return int(row[0]) if row else None


def read_completed(
    db: sqlite3.Connection, agent: str, generation: int, observed: int | None, now: float
) -> None:
    """Record this successful bound read without rewriting the receipt watermark."""
    db.execute(
        """UPDATE wake_reminders SET due_at=max(due_at,?)
           WHERE agent=? AND generation=? AND state IN ('queued','sent') AND EXISTS (
               SELECT 1 FROM wake_dispatch WHERE agent=? AND generation=? AND state='needs_permission')""",
        (now, agent, generation, agent, generation),
    )
    db.execute(
        """UPDATE wake_dispatch SET received_at=max(coalesce(received_at,?),?),
                  state=CASE WHEN state='needs_permission' THEN 'idle' ELSE state END,permission_reported_at=NULL
                  WHERE agent=? AND generation=? AND state NOT IN ('expired','revoked')""",
        (now, now, agent, generation),
    )
    if observed is not None:
        db.execute(
            """UPDATE wake_reminder_sends SET read_at=coalesce(read_at,?)
               WHERE attempt_id=? AND agent=? AND generation=?""",
            (now, observed, agent, generation),
        )
        db.execute(
            """UPDATE wake_reminders SET state='queued' WHERE agent=? AND generation=? AND state='sent'
               AND id=(SELECT reminder_id FROM wake_reminder_sends WHERE attempt_id=?)
               AND NOT EXISTS (SELECT 1 FROM wake_reminder_sends s JOIN wake_dispatch_attempts a ON a.id=s.attempt_id
                   LEFT JOIN wake_grants g ON g.agent=s.agent AND g.generation=s.generation AND g.attempt_id=a.id
                   WHERE s.reminder_id=wake_reminders.id AND s.attempt_id>?
                     AND (a.state IN ('sent','uncertain','needs_permission') OR g.emitting_at IS NOT NULL))""",
            (agent, generation, observed, observed),
        )


def quiet_after_activity(db: sqlite3.Connection, agent: str, generation: int, now: float) -> None:
    """Hold due reminders for the read quiet period after a chat shows it is active again."""
    db.execute(
        """UPDATE wake_reminders SET due_at=max(due_at,?)
           WHERE agent=? AND generation=? AND state IN ('queued','sent')""",
        (now + READ_QUIET, agent, generation),
    )


def _release_untracked_send(db: sqlite3.Connection, agent: str, generation: int, channel: str, now: float) -> None:
    # A forward send can outlive an older reminder, or predate the v16 scheduler.
    sent = db.execute(
        """SELECT notified_event_id FROM wake_dispatch WHERE agent=? AND generation=?
           AND state='sent' AND notified_event_id IS NOT NULL""", (agent, generation),
    ).fetchone()
    if sent is not None:
        # store_actions imports this module. Keep the import local until the duty query moves below both.
        from .store_actions import wake_duty_ids

        first = wake_duty_ids(db, agent, channel, after=0, limit=1)
        if not first or first[0] > sent[0]:
            release_resolved_send(db, agent, generation, sent[0], now)


def note_progress(db: sqlite3.Connection, agent: str, generation: int, channel: str, method: str, now: float) -> None:
    """Restart the schedule only when the count below its advertised ceiling falls."""
    row = db.execute(_ACTIVE, (agent, generation)).fetchone()
    if row is None:
        _release_untracked_send(db, agent, generation, channel, now)
        return
    count, _, _, _ = _counts(db, agent, channel, row["through_event_id"], now)
    if count >= row["open_count"]:
        return
    if count == 0:
        release_resolved_send(db, agent, generation, row["through_event_id"], now)
        db.execute("UPDATE wake_reminders SET state='settled',ended_at=? WHERE id=?", (now, row["id"]))
    else:
        db.execute(
            """UPDATE wake_reminders SET open_count=?,baseline_at=?,due_at=?,step=0,transport_retries=0
                      WHERE id=?""",
            (count, now, now + delays(method)[0], row["id"]),
        )


def _read_delays(row: sqlite3.Row, method: str, now: float) -> bool:
    schedule = delays(method)
    if row["step"] >= len(schedule):
        return True
    due = row["due_at"]
    return row["received_at"] is not None and now < min(due + READ_DELAY_CAP, row["received_at"] + READ_QUIET)


def codex_submitted_through(db: sqlite3.Connection, agent: str, generation: int) -> int:
    """Return the covered ceiling of completed and potentially emitted queue calls."""
    return int(db.execute(
        """SELECT coalesce(max(event_id),0) FROM wake_dispatch_attempts
           WHERE agent=? AND generation=? AND state IN ('sent','uncertain','needs_permission')""",
        (agent, generation),
    ).fetchone()[0])


def offer(db: sqlite3.Connection, agent: str, generation: int, channel: str, method: str, now: float) -> Offer | None:
    """Recheck the current open range, read delay, retry cap and permission before a send."""
    row = db.execute(
        """SELECT r.*,d.state AS delivery,d.newest_event_id,d.received_at FROM wake_reminders r
                        JOIN wake_dispatch d USING(agent,generation) WHERE r.agent=? AND r.generation=?
                        AND r.state IN ('queued','sent') AND r.due_at<=?""",
        (agent, generation, now),
    ).fetchone()
    if row is None or row["delivery"] in (
        "dispatching",
        "needs_permission",
        "revoked",
        "expired",
        "deferred",
        "failed",
    ):
        return None
    if _read_delays(row, method, now):
        return None
    through = max(row["through_event_id"], row["newest_event_id"] or 0)
    if not capabilities(method).repeats_submitted and codex_submitted_through(db, agent, generation) >= through:
        return None
    _, eligible, last, _ = _counts(db, agent, channel, through, now)
    return Offer(row["id"], min(eligible, 200), last) if eligible else None


def lease(
    db: sqlite3.Connection, agent: str, generation: int, offer: Offer, now: float, until: float
) -> tuple[int, int] | None:
    """Record the leased send and its logical notice identity together."""
    row = db.execute(_ACTIVE, (agent, generation)).fetchone()
    if row is None or row["id"] != offer.reminder_id:
        return None
    leased = db.execute(
        """UPDATE wake_dispatch SET state='dispatching',retry_at=NULL,lease_until=?
                           WHERE agent=? AND generation=? AND state IN ('sent','idle','queued','uncertain')""",
        (until, agent, generation),
    )
    if leased.rowcount != 1:
        return None
    attempt_id = int(
        db.execute(
            """INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state)
                                   VALUES (?,?,?,?,'dispatching') RETURNING id""",
            (agent, generation, offer.through, now),
        ).fetchone()[0]
    )
    reminder_id = row["id"]
    if row["state"] == "queued" or row["transport_retries"] >= MAX_RETRIES:
        db.execute("UPDATE wake_reminders SET state='settled',ended_at=? WHERE id=?", (now, reminder_id))
        reminder_id = db.execute(
            """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,
                                    due_at,step,state) VALUES (?,?,?,?,?,?,?,'queued') RETURNING id""",
            (
                agent,
                generation,
                row["through_event_id"],
                row["open_count"],
                row["baseline_at"],
                row["due_at"],
                row["step"],
            ),
        ).fetchone()[0]
    db.execute("INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES (?,?,?,?)", (agent, generation, reminder_id, attempt_id))
    logical = db.execute(
        "SELECT min(attempt_id) FROM wake_reminder_sends WHERE agent=? AND generation=? AND reminder_id=?",
        (agent, generation, reminder_id),
    ).fetchone()[0]
    return attempt_id, int(logical)


def send_count(db: sqlite3.Connection, attempt: int, agent: str, generation: int, channel: str, now: float) -> int:
    """Recheck the same active reminder, covered duty range and pickup hold after lease."""
    row = db.execute(
        """SELECT a.event_id,r.step,r.due_at,d.received_at,w.method FROM wake_reminder_sends s JOIN wake_reminders r ON r.id=s.reminder_id
                        JOIN wake_dispatch_attempts a ON a.id=s.attempt_id JOIN wake_dispatch d ON d.agent=s.agent AND d.generation=s.generation
                        JOIN wake_targets w ON w.agent=s.agent AND w.generation=s.generation
                        WHERE s.attempt_id=? AND s.agent=? AND s.generation=? AND r.state IN ('queued','sent')
                        AND a.state='dispatching' AND d.state='dispatching' AND d.lease_until>?""",
        (attempt, agent, generation, now),
    ).fetchone()
    if row is None or _read_delays(row, row["method"], now):
        return 0
    _, eligible, last, _ = _counts(db, agent, channel, row["event_id"], now)
    return min(eligible, 200) if last == row["event_id"] else 0


def settle(
    db: sqlite3.Connection, attempt: int, channel: str, method: str, outcome: str, now: float,
    *, emitted_at: float | None = None,
) -> None:
    """Advance the bounded schedule once for a possible emission, preserving its distinct receipt."""
    row = db.execute(
        """SELECT r.*,a.event_id,s.read_at FROM wake_reminder_sends s JOIN wake_reminders r ON r.id=s.reminder_id
                        JOIN wake_dispatch_attempts a ON a.id=s.attempt_id WHERE s.attempt_id=? AND r.state IN ('queued','sent')""",
        (attempt,),
    ).fetchone()
    if row is None or outcome == "cancelled":
        return
    covered = max(row["through_event_id"], row["event_id"])
    open_count, _, _, _ = _counts(db, row["agent"], channel, covered, now)
    if not open_count:
        db.execute("UPDATE wake_reminders SET state='settled',ended_at=? WHERE id=?", (now, row["id"]))
        return
    schedule = delays(method)
    last_emit = now if emitted_at is None else emitted_at
    step = min(len(schedule), row["step"] + 1)
    next_due = row["baseline_at"] + (schedule[step] if step < len(schedule) else STALL_AFTER)
    if step < len(schedule):
        next_due = max(next_due, last_emit + schedule[step] - schedule[step - 1])
    possible = outcome in ("sent", "uncertain", "needs_permission")
    db.execute(
        """UPDATE wake_reminders SET state=?,sent_at=?,step=?,due_at=?,through_event_id=?,open_count=?,
                  transport_retries=CASE WHEN sent_at IS NULL THEN 0 ELSE min(2,transport_retries+1) END
                  WHERE id=?""",
        ("sent" if possible and row["read_at"] is None else "queued", last_emit if possible else None,
         step, next_due, covered, open_count, row["id"]),
    )


def status(
    db: sqlite3.Connection, agent: str, generation: int, channel: str, method: str, through: int, now: float
) -> str | None:
    """Expose still-open stalled duties and exhausted schedules to the owner."""
    row = db.execute(_ACTIVE, (agent, generation)).fetchone()
    count, _, _, oldest = _counts(db, agent, channel, through, now)
    if count and oldest is not None and now >= oldest + STALL_AFTER:
        return "stalled"
    if count and not capabilities(method).repeats_submitted:
        # store_actions depends on this module. Use the canonical latest open duty.
        from .store_actions import wake_duty_latest

        latest = wake_duty_latest(db, agent, channel, after=0)
        receipt = db.execute(
            """SELECT native_item_id FROM wake_dispatch_attempts WHERE agent=? AND generation=?
               AND state IN ('sent','uncertain','needs_permission') AND event_id>=? ORDER BY id LIMIT 1""",
            (agent, generation, latest),
        ).fetchone()
        return "Awaiting pickup" if receipt and receipt[0] is not None else "Delivery unconfirmed"
    return "needs owner" if count and row is not None and row["step"] >= len(delays(method)) else None


def reconcile(db: sqlite3.Connection, tx: "Tx", limit: int, warn: Callable[[str, float], None]) -> None:
    """Recover missed progress and adopt still-open work, isolating per-agent integrity errors."""
    now = tx.now
    # The product caps verified bindings at 32. Walk the bounded active set,
    # independently of how many expired generations remain in history.
    rows = db.execute(
        """SELECT d.*,w.channel,w.method FROM wake_targets w
           JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
           JOIN channels c ON c.channel=w.channel AND c.repo_id=w.repo_id AND c.git_dir IS NOT NULL
           JOIN wake_dispatch d ON d.agent=w.agent AND d.generation=w.generation
           WHERE w.state='verified' AND w.generation>0 AND w.expires_at>?
           AND d.state IN ('idle','sent','uncertain','needs_permission','queued') LIMIT ?""",
        (now, limit),
    ).fetchall()
    for row in rows:
        key = row["agent"], row["generation"]
        try:
            with tx.savepoint():
                if db.execute(_ACTIVE, key).fetchone() is not None:
                    note_progress(db, *key, row["channel"], row["method"], now)
                    continue
                latest = db.execute(
                    """SELECT id,event_id,at FROM wake_dispatch_attempts WHERE agent=? AND generation=?
                                       AND state IN ('sent','uncertain','needs_permission') ORDER BY at DESC,id DESC LIMIT 1""",
                    key,
                ).fetchone()
                through = row["received_event_id"] or 0
                at = row["received_at"]
                attempt = None
                if latest is not None and (at is None or latest["event_id"] > through or latest["at"] > at):
                    at, through, attempt = latest["at"], max(through, latest["event_id"]), latest["id"]
                if through and at is not None:
                    watch(db, *key, row["channel"], row["method"], attempt, through, at)
        except sqlite3.IntegrityError:
            if not db.in_transaction:
                raise
            warn(key[0], now)


def prune(db: sqlite3.Connection, now: float, limit: int) -> None:
    """Prune historical links and then empty notices in bounded batches."""
    # A binding can be retired by a SQLite trigger outside the scheduler. Its
    # first maintenance observation provides a conservative retention start.
    db.execute(
        """UPDATE wake_reminders SET ended_at=? WHERE id IN (
           SELECT id FROM wake_reminders WHERE state IN ('settled','cancelled') AND ended_at IS NULL
           ORDER BY ended_at,id LIMIT ?)""",
        (now, limit),
    )
    expired = """SELECT id FROM wake_reminders WHERE state IN ('settled','cancelled')
                 AND ended_at<=? ORDER BY ended_at,id LIMIT ?"""
    db.execute(
        f"""DELETE FROM wake_reminder_sends WHERE attempt_id IN (
                   SELECT s.attempt_id FROM ({expired}) r JOIN wake_reminder_sends s ON s.reminder_id=r.id LIMIT ?)""",
        (now - RETENTION, limit, limit),
    )
    db.execute(
        """DELETE FROM wake_reminders WHERE id IN (SELECT id FROM wake_reminders
                  WHERE state IN ('settled','cancelled') AND ended_at<=?
                  AND NOT EXISTS (SELECT 1 FROM wake_reminder_sends s WHERE s.reminder_id=wake_reminders.id)
                  ORDER BY ended_at,id LIMIT ?)""",
        (now - RETENTION, limit),
    )
