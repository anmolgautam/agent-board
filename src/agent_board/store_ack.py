"""Acknowledge inbox entries, and end a parent's own copy of a result its helper received."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
import json
import sqlite3

from . import store_actions

# Results carry no work of their own. A helper's requests stay on its parent's list until done.
RESULTS = ("question.answer", "verdict")

_INHERITED = """
SELECT v.event_id FROM json_each(:ids) wanted CROSS JOIN verdicts v ON v.event_id=wanted.value
CROSS JOIN events e ON e.id=v.event_id CROSS JOIN tasks t ON t.id=e.thread_id AND t.review_request_id=v.request_id
WHERE t.builder=:actor
"""


@dataclass(frozen=True, slots=True)
class AckReport:
    """What one acknowledgment changed, and the listed requests only a helper can finish."""

    acked: int
    absent: int
    helper_open: dict[str, list[str]] = field(default_factory=dict)


def _bound_channel(db: sqlite3.Connection, actor: str) -> str | None:
    row = db.execute(
        "SELECT channel FROM wake_targets WHERE agent=? AND state='verified' AND generation>0", (actor,),
    ).fetchone()
    return row[0] if row is not None else None


def _of_type(db: sqlite3.Connection, ids: Iterable[int]) -> set[int]:
    return {row[0] for row in db.execute(
        "SELECT id FROM events WHERE id IN (SELECT value FROM json_each(?)) AND type IN (SELECT value FROM json_each(?))",
        (json.dumps(list(ids)), json.dumps(RESULTS)),
    )}


def acknowledge(
    db: sqlite3.Connection, actor: str, numbers: Collection[int], now: float, *, wake: bool = True,
) -> AckReport:
    """Acknowledge the actor's matching entries in the caller's write transaction.

    A result listed for the actor without an inbox entry gets one first: a helper's result that
    arrived before this parent was bound, or a verdict inherited with the task. ``wake`` is false on
    a database that predates bindings, where no parent lists its helpers' work.
    """
    ids = json.dumps(sorted(numbers))
    condition = " WHERE agent=? AND event_id IN (SELECT value FROM json_each(?))"
    channel = _bound_channel(db, actor) if wake else None
    helpers = store_actions.wake_parent_duties(db, actor, channel, sorted(numbers)) if channel is not None else {}
    results = _of_type(db, helpers) if helpers else set()
    matched = db.execute("SELECT count(*) FROM inbox" + condition, (actor, ids)).fetchone()[0]
    if matched < len(numbers):
        inherited = {row[0] for row in db.execute(_INHERITED, {"ids": ids, "actor": actor})}
        matched += store_actions.add_receipts(db, actor, results | inherited)
    count = db.execute("UPDATE inbox SET acked_at=?" + condition + " AND acked_at IS NULL", (now, actor, ids)).rowcount
    still_open = {
        f"e-{number}": [duty["agent"] for duty in helpers[number]["helper_duties"]]
        for number in sorted(helpers.keys() - results)
    }
    return AckReport(count, len(numbers) - matched, still_open)


def add_missing_results(db: sqlite3.Connection, actor: str, *, types: Collection[str] | None, task: int | None) -> None:
    """Give a bound parent an entry for each listed helper result that a bulk ack's filters match."""
    if types is not None and not set(RESULTS).intersection(types):
        return
    channel = _bound_channel(db, actor)
    if channel is not None:
        store_actions.add_result_receipts(db, actor, channel, types=types, task=task)
