"""Charge potentially turn-starting sends in the caller's immediate SQLite transaction."""

from dataclasses import dataclass
import sqlite3
from typing import Literal

from .board_policy import BoardPolicyContext, resolve_board_policy

ChargeSource = Literal["dispatch_attempt_id", "legacy_attempt_id"]
Limit = Literal["hour", "day"]


@dataclass(frozen=True, slots=True)
class Opening:
    """When every window has a free slot. ``limit`` names the closed one that opens last."""

    at: float
    # The minute window is never named: it passes by itself.
    limit: Limit | None


def available_at(db: sqlite3.Connection, agent: str, now: float) -> float:
    """Find the earliest simultaneous opening in the agent's rolling send windows."""
    return opening(db, agent, now).at


def opening(db: sqlite3.Connection, agent: str, now: float) -> Opening:
    """Find the earliest simultaneous opening, and the hour or day limit behind it."""
    next_time = limit_time = now
    named: Limit | None = None
    policy = resolve_board_policy(BoardPolicyContext())
    windows: tuple[tuple[float, int, Limit | None], ...] = (
        (60.0, policy.wake_minute_budget, None),
        (3600.0, policy.wake_hourly_budget, "hour"),
        (86400.0, policy.wake_daily_budget, "day"),
    )
    for seconds, count, limit in windows:
        row = db.execute(
            """SELECT at FROM wake_budget_charges WHERE agent=? AND at>?
               ORDER BY at DESC LIMIT 1 OFFSET ?""",
            (agent, now - seconds, count - 1),
        ).fetchone()
        if row is not None:
            free_at = float(row[0]) + seconds
            next_time = max(next_time, free_at)
            if limit is not None and free_at > now and free_at >= limit_time:
                limit_time, named = free_at, limit
    return Opening(next_time, named)


def acquire(db: sqlite3.Connection, agent: str, source: ChargeSource, attempt: int, now: float) -> bool:
    """Consume one available slot for an exact source attempt before it may emit."""
    if available_at(db, agent, now) > now:
        return False
    return (
        db.execute(
            f"INSERT INTO wake_budget_charges(agent,at,{source}) VALUES (?,?,?) ON CONFLICT({source}) DO NOTHING",
            (agent, now, attempt),
        ).rowcount
        == 1
    )


def refund(db: sqlite3.Connection, source: ChargeSource, attempt: int) -> None:
    """Undo a charge only after the caller establishes that it did not emit."""
    db.execute(f"DELETE FROM wake_budget_charges WHERE {source}=? AND channel_taken=0", (attempt,))


def take_channel(db: sqlite3.Connection, source: ChargeSource, attempt: int) -> bool:
    """Authorize at most one transport write for the already charged emission."""
    return (
        db.execute(
            f"UPDATE wake_budget_charges SET channel_taken=1 WHERE {source}=? AND channel_taken=0", (attempt,)
        ).rowcount
        == 1
    )


def prune(db: sqlite3.Connection, now: float, limit: int = 500) -> None:
    """Retire at most one bounded batch outside the longest rolling window."""
    db.execute(
        """DELETE FROM wake_budget_charges WHERE id IN (
               SELECT id FROM wake_budget_charges WHERE at<=? ORDER BY at,id LIMIT ?)""",
        (now - 86400.0, limit),
    )
