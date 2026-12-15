"""Route wake opt-in approvals through the board's control leads room."""

import math
import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store


def approval_route(db: sqlite3.Connection) -> dict[str, str]:
    """Return the designated control channel and its lead if still a member."""
    row = db.execute(
        """SELECT c.channel, m.agent
           FROM board_control b JOIN channels c USING (channel)
           LEFT JOIN team_members m ON m.channel=c.channel AND m.agent=c.lead
           WHERE b.singleton=1"""
    ).fetchone()
    if row is None:
        return {}
    route = {"control_channel": str(row["channel"])}
    if row["agent"] is not None:
        route["approval_lead"] = str(row["agent"])
    return route


def _notice_text(agent: str) -> str:
    return f"Wake approval requested for {agent}. Run board wake approve {agent} with the owner's consent."


def pending_since(db: sqlite3.Connection, agent: str, now: float) -> float:
    """Start a fresh pending generation after any previous notice for this agent."""
    last = db.execute(
        """SELECT max(e.created_at)
           FROM board_control b JOIN threads t ON t.channel=b.channel AND t.kind='room' AND t.name='leads'
           JOIN events e ON e.thread_id=t.id
           WHERE b.singleton=1 AND e.type='post' AND e.author IS NULL AND json_extract(e.data,'$.text')=?""",
        (_notice_text(agent),),
    ).fetchone()[0]
    # A binding can be replaced within one clock tick. Keep the previous
    # generation's notices outside the new one, even on a fixed test clock.
    return now if last is None or last < now else math.nextafter(float(last), math.inf)


def post_pending_notice(store: "Store", agent: str, now: float, route: dict[str, str]) -> None:
    """Write at most one inbox entry and room post per pending generation and lead."""
    lead = route.get("approval_lead")
    if lead is None:
        return
    db = store._db
    row = db.execute(
        """SELECT t.id, w.set_at
           FROM threads t JOIN wake_targets w ON w.agent=? AND w.state='pending'
           WHERE t.channel=? AND t.kind='room' AND t.name='leads'""",
        (agent, route["control_channel"]),
    ).fetchone()
    if row is None:
        return
    text = _notice_text(agent)
    if db.execute(
        """SELECT 1 FROM events e JOIN inbox i ON i.event_id=e.id AND i.agent=?
           WHERE e.thread_id=? AND e.type='post' AND e.author IS NULL
               AND e.created_at>=? AND json_extract(e.data,'$.text')=?
           LIMIT 1""",
        (lead, row["id"], row["set_at"], text),
    ).fetchone() is not None:
        return
    store._write_event(
        row["id"], "post", None, "", max(now, float(row["set_at"])), {"text": text, "mentions": [lead]}, {lead},
    )
