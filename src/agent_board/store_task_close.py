"""Retire active work on a closed task without rewriting its history."""

from typing import TYPE_CHECKING

from .store_wake_cancel import cancel_task_reserved

if TYPE_CHECKING:
    from .store import Store


def close_obligations(store: "Store", task_id: int, now: float) -> None:
    """Close pickups and their queued wakes inside the caller's cancellation transaction."""
    db = store._db
    cancel_task_reserved(db, task_id)
    # The existing pickup schema uses "done" for a terminal task, including cancellation.
    db.execute(
        """UPDATE pickups SET closed_at=?,closed_reason='done',next_due=NULL,wake_due=NULL
           WHERE thread_id=? AND closed_at IS NULL""",
        (now, task_id),
    )
