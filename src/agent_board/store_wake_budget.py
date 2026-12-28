"""Charge potentially turn-starting sends in the caller's immediate SQLite transaction."""

import sqlite3
from typing import Literal

from .board_policy import BoardPolicyContext, resolve_board_policy

ChargeSource = Literal["dispatch_attempt_id", "legacy_attempt_id"]


def available_at(db: sqlite3.Connection, agent: str, now: float) -> float:
    """Find the earliest simultaneous opening in the agent's rolling send windows."""
    next_time = now
    policy = resolve_board_policy(BoardPolicyContext())
    for seconds, count in (
        (60.0, policy.wake_minute_budget),
        (3600.0, policy.wake_hourly_budget),
        (86400.0, policy.wake_daily_budget),
    ):
        row = db.execute(
            """SELECT at FROM wake_budget_charges WHERE agent=? AND at>?
               ORDER BY at DESC LIMIT 1 OFFSET ?""",
            (agent, now - seconds, count - 1),
        ).fetchone()
        if row is not None:
            next_time = max(next_time, float(row[0]) + seconds)
    return next_time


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
