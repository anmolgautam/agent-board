"""What the board records about a chat that must be looked at before each send.

The caller asks the host while it holds no lock, then calls ``decide`` in the transaction that would
lease the send. A hold makes no attempt and costs nothing. Its reason is not stored: the caller keeps
it, and finds it again with the next look.
"""

from dataclasses import dataclass, field
import sqlite3
from typing import TYPE_CHECKING, Literal

from . import store_wake_recovery as recovery
from .store_wake_budget import available_at
from .store_wake_cancel import cancel_reserved
from .store_wake_dispatch import READY_CAPACITY, Binding, BindingKey, binding, due_marks
from .wake_methods import capabilities, matching
from .wake_opencode import ChatLook

if TYPE_CHECKING:
    from .store import Store

INTERRUPTED, REVERT, UNKNOWN, QUEUED = "interrupted", "revert", "unknown", "queued"
# Somebody has written in the chat after the Stop, and that turn has not ended yet. The notice then goes out by itself.
RUNS_AGAIN = "interrupted_running"
# That turn has stopped at a question or a permission, so it does not end without the person.
ASKS = "interrupted_asks"
# These are no holds: the notice goes out, or is picked up, without anybody's help. So the wake works, and nobody is told or
# asked. A chat that a person has stopped is not one of them: it stays quiet until somebody writes in it.
SENT_BY_ITSELF = frozenset({QUEUED, RUNS_AGAIN})
TOLD_AFTER_SECONDS = 600.0
# Holds that only a person or the chat itself can end, so a long one is told to the coordinator.
TOLD = {
    INTERRUPTED: "its chat was interrupted and waits until somebody writes in it",
    ASKS: "its chat waits for an answer or a permission in OpenCode",
    REVERT: "a revert is open in its chat",
    UNKNOWN: "the last notice cannot be found in its chat",
}
_LOOKED_AT = matching(lambda method: method.stores_notice_id)
_OPEN = "('queued','sent','idle','uncertain')"


@dataclass(frozen=True, slots=True)
class Notice:
    """The newest notice that this binding may have received."""

    attempt_id: int
    event_id: int
    state: str
    notice_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Before:
    """What the board knows before it looks at the chat."""

    target: Binding
    earlier: Notice | None
    git_dir: str = field(repr=False)


Next = Literal["send", "wait", "hold"]


@dataclass(frozen=True, slots=True)
class Decision:
    """What follows from one look. Only a hold has a reason."""

    next: Next
    reason: str | None = None


def is_used(db: sqlite3.Connection) -> bool:
    """Whether any binding needs a look before its sends."""
    return db.execute(
        f"SELECT 1 FROM wake_targets WHERE method{_LOOKED_AT} AND generation>0 AND state='verified' LIMIT 1",
    ).fetchone() is not None


def unsettled(db: sqlite3.Connection, now: float) -> list[BindingKey]:
    """Return the bindings that wait on a hold or on a send whose result is not known."""
    rows = db.execute(
        f"""SELECT d.agent,d.generation FROM wake_targets w JOIN wake_dispatch d USING(agent,generation)
            WHERE w.method{_LOOKED_AT} AND w.state='verified' AND w.expires_at>? AND d.state IN ('deferred','uncertain')
            ORDER BY d.newest_event_id,d.agent LIMIT ?""",
        (now, READY_CAPACITY),
    )
    return [BindingKey(row["agent"], row["generation"]) for row in rows]


def is_over(db: sqlite3.Connection, key: BindingKey) -> bool:
    """Whether nothing waits on a hold of this binding any more. New work only queues a held binding again."""
    if key.generation == 0:
        # A confirmation has no dispatch row. Its reason is shown until the next request.
        return False
    row = _state(db, key)
    return row is None or row["state"] not in ("queued", "deferred", "uncertain", "dispatching")


def _state(db: sqlite3.Connection, key: BindingKey) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT state,received_event_id FROM wake_dispatch WHERE agent=? AND generation=?", (key.agent, key.generation),
    ).fetchone()
    return row


def _earlier(db: sqlite3.Connection, key: BindingKey) -> Notice | None:
    row = db.execute(
        """SELECT id,event_id,state,native_item_id FROM wake_dispatch_attempts
           WHERE agent=? AND generation=? AND native_item_id IS NOT NULL AND state IN ('sent','uncertain') ORDER BY id DESC LIMIT 1""",
        (key.agent, key.generation),
    ).fetchone()
    return None if row is None else Notice(row["id"], row["event_id"], row["state"], row["native_item_id"])


def _is_due(db: sqlite3.Connection, target: Binding, now: float) -> bool:
    key = target.key
    if available_at(db, key.agent, now) > now:
        return False
    return (due_marks(db, key, now) is not None
            or recovery.offer(db, key.agent, key.generation, target.channel, target.method, now) is not None)


def before_look(db: sqlite3.Connection, key: BindingKey, now: float, *, again: bool) -> Before | None:
    """Return what a look needs, or None when nothing would follow from it."""
    target, row = binding(db, key, now), _state(db, key)
    if target is None or row is None:
        return None
    if not (_is_due(db, target, now) or (again and row["state"] in ("deferred", "uncertain"))):
        return None
    project = db.execute("SELECT git_dir FROM channels WHERE channel=?", (target.channel,)).fetchone()
    return Before(target, _earlier(db, key), str(project["git_dir"]))


def blocked(look: ChatLook, *, moved: bool) -> str | None:
    """Say why nothing may enter this chat now.

    An interrupted chat holds everything, new work too, until somebody has written in it again. This is
    the only place that decides so.
    """
    if look.is_archived:
        return "opencode_archived"
    if moved:
        return "opencode_moved"
    if look.was_interrupted:
        if look.asks_person:
            return ASKS
        return RUNS_AGAIN if look.runs_again else INTERRUPTED
    return REVERT if look.has_open_revert else None


def decide(
    db: sqlite3.Connection, before: Before, look: ChatLook, now: float, *, moved: bool, used_since: bool = False,
) -> Decision:
    """Record what the look found and say whether a notice may go out now, in the caller's transaction.

    ``used_since`` says that the agent called the board after its last notice was found missing.
    """
    key, earlier = before.target.key, before.earlier
    row = _state(db, key)
    if row is None or binding(db, key, now) != before.target or _earlier(db, key) != earlier or row["state"] not in (
        "queued", "sent", "idle", "uncertain", "deferred",
    ):
        return Decision("wait")
    arrived = earlier is not None and look.notice in ("queued", "delivered")
    if earlier is not None and arrived and earlier.state == "uncertain":
        db.execute("UPDATE wake_dispatch_attempts SET state='sent' WHERE id=? AND state='uncertain'", (earlier.attempt_id,))
    if (reason := blocked(look, moved=moved)) is not None:
        return hold(db, key, reason, now)
    if earlier is not None and not arrived:
        if not used_since and not capabilities(before.target.method).sends_after_uncertain:
            return hold(db, key, UNKNOWN, now)
        # The agent is active under this binding, so the lost notice no longer matters.
        db.execute("UPDATE wake_dispatch_attempts SET native_item_id=NULL WHERE id=?", (earlier.attempt_id,))
    # Nothing holds the chat any more, so its work is due again.
    db.execute(
        """UPDATE wake_dispatch SET state='queued',retry_at=? WHERE agent=? AND generation=? AND state IN ('deferred','uncertain')""",
        (now, key.agent, key.generation),
    )
    target = before.target
    reminder = recovery.offer(db, key.agent, key.generation, target.channel, target.method, now)
    is_open = earlier is not None and arrived and (row["received_event_id"] or 0) < earlier.event_id
    if look.notice == "queued" and (reminder is not None or not is_open):
        return hold(db, key, QUEUED, now)
    if earlier is not None and is_open:
        # One notice is open. New work waits for the agent to read it, or for the next reminder.
        _await_pickup(db, key, earlier)
        return Decision("send" if reminder is not None else "wait")
    if reminder is not None:
        # The reminder covers the new work too, so there is one notice and not two.
        db.execute("UPDATE wake_dispatch SET state='idle',retry_at=NULL WHERE agent=? AND generation=? AND state='queued'",
                   (key.agent, key.generation))
    return Decision("send")


def hold(db: sqlite3.Connection, key: BindingKey, reason: str, now: float) -> Decision:
    """Keep the work without an attempt and without a charge."""
    db.execute(
        f"""UPDATE wake_dispatch SET state='deferred',attempt_count=0,
               retry_at=(SELECT max(expires_at,?) FROM wake_targets WHERE agent=wake_dispatch.agent)
           WHERE agent=? AND generation=? AND state IN {_OPEN}""",
        (now, key.agent, key.generation),
    )
    return Decision("hold", reason)


def _await_pickup(db: sqlite3.Connection, key: BindingKey, notice: Notice) -> None:
    db.execute(
        """UPDATE wake_dispatch SET state='sent',retry_at=NULL,attempt_count=0,notified_event_id=max(coalesce(notified_event_id,0),?),
             sent_at=(SELECT at FROM wake_dispatch_attempts WHERE id=?)
           WHERE agent=? AND generation=? AND state='queued'""",
        (notice.event_id, notice.attempt_id, key.agent, key.generation),
    )


def end_gone(db: sqlite3.Connection, target: Binding) -> bool:
    """End the binding of a chat that no longer exists, unless a newer one took its place."""
    ended = db.execute(
        """UPDATE wake_targets SET state='stale',nonce_hash=NULL,nonce_until=NULL
           WHERE agent=? AND generation=? AND thread_uuid=? AND state='verified'""",
        (target.key.agent, target.key.generation, target.thread),
    ).rowcount == 1
    if ended:
        cancel_reserved(db, target.key.agent)
        db.execute(
            """UPDATE wake_dispatch SET state='expired',retry_at=NULL,lease_until=NULL,permission_reported_at=NULL
               WHERE agent=? AND generation=?""", (target.key.agent, target.key.generation),
        )
    return ended


def tell_coordinator(store: "Store", key: BindingKey, reason: str, now: float) -> bool:
    """Tell the coordinator once about work that a long hold keeps back, and say whether such a notice exists.

    The caller holds a write transaction. False means that nobody could be told, or that no work waits.
    """
    # The duty projection imports the wake modules.
    from .store_actions import wake_duty_ids

    db, target = store._db, binding(store._db, key, now)
    oldest = wake_duty_ids(db, key.agent, target.channel, after=0, limit=1) if target is not None else []
    if target is None or not oldest or (recipient := coordinator_for(store, key.agent, target.channel)) is None:
        return False
    covering = db.execute(
        """SELECT id,coordinator_notice_id FROM wake_dispatch_attempts WHERE agent=? AND generation=? AND event_id>=?
           AND state IN ('sent','uncertain') ORDER BY coordinator_notice_id IS NULL,id LIMIT 1""",
        (key.agent, key.generation, oldest[0]),
    ).fetchone()
    thread_id, state = db.execute(
        "SELECT e.thread_id,coalesce(t.state,'') FROM events e LEFT JOIN tasks t ON t.id=e.thread_id WHERE e.id=?", (oldest[0],),
    ).fetchone()
    start = f"Wake for {key.agent} is on hold: "
    told = covering["coordinator_notice_id"] is not None if covering is not None else db.execute(
        """SELECT 1 FROM events WHERE thread_id=? AND cause=? AND author IS NULL AND type='post'
           AND substr(json_extract(data,'$.text'),1,?)=? LIMIT 1""", (thread_id, oldest[0], len(start), start),
    ).fetchone() is not None
    if told:
        return True
    event = store._write_event(
        thread_id, "post", None, state, now, {"text": f"{start}{TOLD[reason]}. Its work from e-{oldest[0]} waits."},
        {recipient}, cause=oldest[0],
    )
    if covering is not None:
        db.execute("UPDATE wake_dispatch_attempts SET coordinator_notice_id=? WHERE id=?", (int(event.id[2:]), covering["id"]))
    return True


def coordinator_for(store: "Store", agent: str, channel: str) -> str | None:
    """Name who hears about this agent's stuck wake: its team's coordinator, else the channel's lead."""
    holder = store._db.execute(
        """SELECT holder.agent FROM team_members m JOIN teams t ON t.channel=m.channel AND t.name=m.team
               JOIN team_members holder ON holder.channel=t.channel AND holder.agent=t.coordinator
               WHERE m.channel=? AND m.agent=? AND holder.agent<>m.agent""",
        (channel, agent),
    ).fetchone()
    recipient = (holder[0] if holder else None) or store._coordinator(channel)
    return None if recipient == agent else recipient
