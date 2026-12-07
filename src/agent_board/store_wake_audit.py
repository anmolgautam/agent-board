"""Wake attempt audit records that require no dispatch."""

import sqlite3


def record_skipped_late(
    db: sqlite3.Connection, pickup_id: int, stage: str, agent: str, now: float,
) -> None:
    """Record a skipped wake for a Codex target in the caller's transaction."""
    db.execute(
        """
        INSERT INTO wake_attempts(pickup_id,stage,agent,at,state)
        SELECT ?,?,name,?,'skipped_late' FROM agents WHERE name=? AND kind='codex'
        ON CONFLICT(pickup_id,stage) DO NOTHING
        """,
        (pickup_id, stage, now, agent),
    )
