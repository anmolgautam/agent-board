"""Work that a wake limit keeps back: what is due, until when, and the one message about it.

``hold`` is the only place that says a limit holds a wake. ``wake show``, the coordinator's message and
the owner page all use it, so they never disagree about what counts.
"""

from dataclasses import dataclass
import sqlite3
from time import localtime, strftime
from typing import TYPE_CHECKING

from . import store_wake_budget as budget, store_wake_dispatch as dispatch, store_wake_recovery as recovery
from .board_policy import BoardPolicyContext, resolve_board_policy

if TYPE_CHECKING:
    from .store import Store

# The limit is rolling. After a day every wake behind an earlier message has left the window, so a limit
# that is reached then is a new hold.
TELL_AGAIN_SECONDS = 86400.0


@dataclass(frozen=True, slots=True)
class LimitHold:
    """Due work that no wake may announce before ``opens_at``."""

    limit: budget.Limit
    opens_at: float
    waiting: int
    oldest_event_id: int


def hold(db: sqlite3.Connection, target: dispatch.Binding, now: float) -> LimitHold | None:
    """Return what the day or hour limit keeps back from this binding now, or None when nothing is due."""
    # The duty projection imports the wake modules.
    from .store_actions import wake_duty_count, wake_duty_ids

    key = target.key
    opening = budget.opening(db, key.agent, now)
    if opening.limit is None:
        return None
    marks = dispatch.queued_marks(db, key, opening.at)
    after, waiting = 0, 0
    if marks is not None:
        after = marks[0]
        waiting = wake_duty_count(db, key.agent, target.channel, after=after, through=marks[1])
    if not waiting:
        reminder = recovery.offer(db, key.agent, key.generation, target.channel, target.method, now)
        after, waiting = 0, reminder.count if reminder is not None else 0
    oldest = wake_duty_ids(db, key.agent, target.channel, after=after, limit=1) if waiting else []
    return LimitHold(opening.limit, opening.at, waiting, oldest[0]) if oldest else None


def coordinator_for(store: "Store", agent: str, channel: str) -> str | None:
    """Name who hears about this agent's stuck wake: its team's coordinator, else the channel's lead."""
    holder = store._db.execute(
        """SELECT holder.agent FROM team_members m JOIN teams t ON t.channel=m.channel AND t.name=m.team
               JOIN team_members holder ON holder.channel=t.channel AND holder.agent=t.coordinator
               WHERE m.channel=? AND m.agent=? AND holder.agent<>m.agent""",
        (channel, agent),
    ).fetchone()
    name = (holder[0] if holder else None) or store._coordinator(channel)
    return None if name == agent else name


def recipient(store: "Store", agent: str, channel: str) -> str | None:
    """Name who hears about an agent's daily limit. A lead sees its own on the owner page."""
    return None if store._coordinator(channel) == agent else coordinator_for(store, agent, channel)


def told_at(db: sqlite3.Connection, agent: str, now: float) -> float | None:
    """Return when the board last wrote about this agent's daily limit, within the time that counts as one hold.

    The message is the only record, so it also holds after a restart and in another process.
    """
    start = _start(agent)
    row = db.execute(
        """SELECT created_at FROM events WHERE id>(SELECT coalesce(max(id),0) FROM events WHERE created_at<=?)
           AND author IS NULL AND type='post' AND substr(json_extract(data,'$.text'),1,?)=? ORDER BY id DESC LIMIT 1""",
        (now - TELL_AGAIN_SECONDS, len(start), start),
    ).fetchone()
    return None if row is None else float(row["created_at"])


def tell(store: "Store", key: dispatch.BindingKey, now: float) -> float | None:
    """Tell the coordinator once about a reached daily limit, in the caller's write transaction, and return when."""
    db = store._db
    if (earlier := told_at(db, key.agent, now)) is not None:
        return earlier
    target = dispatch.binding(db, key, now)
    held = hold(db, target, now) if target is not None else None
    if target is None or held is None or held.limit != "day":
        return None
    if (to := recipient(store, key.agent, target.channel)) is None:
        return None
    thread_id, state = db.execute(
        "SELECT e.thread_id,coalesce(t.state,'') FROM events e LEFT JOIN tasks t ON t.id=e.thread_id WHERE e.id=?", (held.oldest_event_id,),
    ).fetchone()
    limit = resolve_board_policy(BoardPolicyContext()).wake_daily_budget
    waiting = "1 request waits" if held.waiting == 1 else f"{held.waiting} requests wait"
    store._write_event(
        thread_id, "post", None, state, now,
        {"text": f"{_start(key.agent)} of {limit}. {waiting}. The next wake is possible at {strftime('%H:%M', localtime(held.opens_at))}. "
                 "The owner can write in its chat to continue now."},
        {to}, cause=held.oldest_event_id,
    )
    return now


def _start(agent: str) -> str:
    return f"Wake for {agent} is at its daily limit"
