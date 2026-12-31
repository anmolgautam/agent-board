"""Record that a bound Claude chat waits at a host permission prompt."""

import sqlite3

from .store_wake_dispatch import BindingKey, binding as current_binding, hold_for_permission, release_permission
from .wake_methods import matching

# Only the host that runs a connector reports its permission prompts.
_REPORTS_PROMPTS = matching(lambda method: method.needs_connector)


def _current(db: sqlite3.Connection, agent: str, handle: str, binding: str, now: float) -> BindingKey | None:
    # Only the caller's own live Claude channel binding at its current generation qualifies.
    row = db.execute(
        f"""SELECT generation FROM wake_targets WHERE agent=? AND session_handle=? AND thread_uuid=?
           AND method{_REPORTS_PROMPTS} AND generation>0""",
        (agent, handle, binding),
    ).fetchone()
    if row is None:
        return None
    key = BindingKey(agent, int(row[0]))
    return key if current_binding(db, key, now) is not None else None


def report(db: sqlite3.Connection, agent: str, handle: str, binding: str, now: float) -> bool:
    """Mark the caller's current Claude channel generation as waiting at a permission prompt."""
    key = _current(db, agent, handle, binding, now)
    return key is not None and hold_for_permission(db, key, now)


def clear(db: sqlite3.Connection, agent: str, handle: str, binding: str, now: float) -> bool:
    """Release the caller's own permission mark after its host turn ended."""
    key = _current(db, agent, handle, binding, now)
    if key is None:
        return False
    release_permission(db, key, now)
    return True
