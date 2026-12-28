"""Work that a wake limit keeps back: what is due, and until when."""

from dataclasses import dataclass
import sqlite3

from . import store_wake_budget as budget, store_wake_dispatch as dispatch, store_wake_recovery as recovery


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
