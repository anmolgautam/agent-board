"""Read an addressed-work snapshot independently of the Store writer."""

from collections.abc import Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path

from . import store_actions
from .store import Store, open_read_connection
from .store_common import MAX_PAGE_SIZE, _id_number, _translate_busy
from .store_records import read_events


@dataclass(slots=True)
class Snapshot:
    """The selected page and any bounded maintenance required on the writer."""

    page: store_actions.ClassifiedPage
    due: bool
    missing_receipts: list[int]


def read(
    path: Path, actor: str, channels: Sequence[str], shown: Collection[str], reports: Collection[str],
    *, show_once: bool, now: float,
) -> Snapshot:
    """Open a query-only WAL connection for one check, closing it before the waiter parks."""
    reported = {_id_number(value, "e-") for value in reports}
    hidden = reported.union(_id_number(value, "e-") for value in shown)
    params: dict[str, str | int] = {
        "actor": actor, "channels": json.dumps(channels), "size": MAX_PAGE_SIZE, "include_answered": 0,
    }
    with _translate_busy(), closing(open_read_connection(path)) as db, db:
        db.execute("BEGIN")
        due = db.execute(
            "SELECT 1 FROM claims c JOIN tasks t ON t.id=c.task_id WHERE c.agent=? AND c.superseded=0 "
            "AND c.lease_until<=? AND t.state IN ('building','fixing') LIMIT 1", (actor, now),
        ).fetchone() is not None
        _, ids, confirmed, count = store_actions.select_actions(
            db, params, hidden, reported, show_once=show_once, directed=True,
        )
        events = read_events(db, ids)
        verdicts = [number for number, event in zip(ids, events, strict=True) if event.type == "verdict"]
        missing = [row[0] for row in db.execute(
            "SELECT value FROM json_each(?) WHERE NOT EXISTS "
            "(SELECT 1 FROM inbox WHERE agent=? AND event_id=value)", (json.dumps(verdicts), actor),
        )] if verdicts else []
    entries = [store_actions.Delivery(event, "action") for event in events]
    return Snapshot(store_actions.ClassifiedPage(entries, [f"e-{n}" for n in sorted(confirmed)], count), due, missing)


def page_visible(store: Store, actor: str, channels: Sequence[str], page: store_actions.ClassifiedPage) -> bool:
    """Fence a completed snapshot against membership loss with at most one page of primary-key lookups."""
    if not page.entries:
        return True
    ids = [_id_number(entry.event.id, "e-") for entry in page.entries]
    hidden = store._db.execute(
        """SELECT 1 FROM json_each(:ids) item CROSS JOIN events e ON e.id=item.value
           CROSS JOIN threads th ON th.id=e.thread_id
           WHERE th.channel NOT IN (SELECT value FROM json_each(:channels))
              OR (:actor!='owner' AND NOT EXISTS (
                  SELECT 1 FROM team_members WHERE channel=th.channel AND agent=:actor))
           LIMIT 1""",
        {"actor": actor, "channels": json.dumps(channels), "ids": json.dumps(ids)},
    ).fetchone()
    return hidden is None


def record_verdict_receipts(store: Store, actor: str, ids: Sequence[int]) -> None:
    """Allow the current builder to acknowledge a verdict originally delivered to its predecessor."""
    with store._write():
        store._db.execute(
            """INSERT INTO inbox(agent,event_id,handover)
               SELECT :actor,e.id,1 FROM json_each(:ids) item JOIN events e ON e.id=item.value
               JOIN tasks t ON t.id=e.thread_id JOIN verdicts v ON v.request_id=t.review_request_id AND v.event_id=e.id
               WHERE t.builder=:actor AND EXISTS (SELECT 1 FROM team_members WHERE channel=t.channel AND agent=:actor)
               ON CONFLICT DO NOTHING""",
            {"actor": actor, "ids": json.dumps(ids)},
        )
