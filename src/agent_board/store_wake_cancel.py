"""Cancellation shared by wake binding and routing changes."""

import sqlite3


def cancel_reserved(db: sqlite3.Connection, agent: str) -> None:
    """Retire this agent's open reservations when its binding changes at the same clock time."""
    db.execute(
        "UPDATE wake_attempts SET state='cancelled' WHERE agent=? AND state='reserved'", (agent,)
    )


def cancel_task_reserved(db: sqlite3.Connection, task_id: int) -> None:
    """Retire only reserved reminders belonging to the task, including superseded requests."""
    db.execute(
        """UPDATE wake_attempts SET state='cancelled'
           WHERE state='reserved' AND pickup_id IN (SELECT id FROM pickups WHERE thread_id=?)""",
        (task_id,),
    )
