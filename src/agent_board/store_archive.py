"""Stale-helper archiving: computed from last-seen time at read time, with no stored flag.

An archived helper is a helper (it has a parent) that has been idle past the limit and holds no
open work. Anything that proves it is back (a resume, a seen touch) moves its last-seen time
forward and un-archives it.
"""

import json
import sqlite3
from collections.abc import Collection

from .errors import InvalidInput, NotAllowed
from .states import closed_states_json

DEFAULT_AFTER_SECONDS = 6 * 3600
MIN_AFTER_SECONDS = 3600
MAX_AFTER_SECONDS = 30 * 24 * 3600


def clamp_after_seconds(value: int) -> int:
    """Keep the configured idle limit inside the supported range."""
    return max(MIN_AFTER_SECONDS, min(MAX_AFTER_SECONDS, int(value)))


def blocked(db: sqlite3.Connection, names: Collection[str]) -> set[str]:
    """Return names that must never be archived: lead, coordinator, claim, review or open question."""
    if not names:
        return set()
    rows = db.execute(
        """
        SELECT DISTINCT n.value AS name FROM json_each(:names) n WHERE
            EXISTS (SELECT 1 FROM channels WHERE lead=n.value)
            OR EXISTS (SELECT 1 FROM teams WHERE coordinator=n.value)
            OR EXISTS (
                SELECT 1 FROM claims c JOIN tasks t ON t.id=c.task_id
                WHERE c.agent=n.value AND c.superseded=0 AND t.state NOT IN (SELECT value FROM json_each(:closed))
            )
            OR EXISTS (SELECT 1 FROM tasks WHERE reviewer=n.value AND state='in_review')
            OR EXISTS (SELECT 1 FROM questions WHERE target=n.value AND answer_event_id IS NULL)
        """,
        {"names": json.dumps(sorted(names)), "closed": closed_states_json()},
    )
    return {row["name"] for row in rows}


def idle_helpers(db: sqlite3.Connection, names: Collection[str], now: float, after_seconds: int) -> set[str]:
    """Return the helpers among names that are archived by durable last-seen time alone."""
    if not names:
        return set()
    rows = db.execute(
        """
        SELECT a.name FROM json_each(:names) n JOIN agents a ON a.name=n.value
        WHERE a.joined_by IS NOT NULL AND :cutoff > (
            SELECT max(COALESCE(s.last_seen, s.ended_at)) FROM sessions s WHERE s.name=a.name
        )
        """,
        {"names": json.dumps(sorted(names)), "cutoff": now - after_seconds},
    )
    candidates = {row["name"] for row in rows}
    return candidates - blocked(db, candidates)


def may_archive(db: sqlite3.Connection, actor: str, target: str) -> bool:
    """Say whether actor may archive target: the host, or the lead of a channel the target belongs to.

    This is the one place that decides who archives. A helper never archives others. A guest
    owner will be limited here to their own agents.
    """
    row = db.execute("SELECT kind, joined_by FROM agents WHERE name=?", (actor,)).fetchone()
    victim = db.execute("SELECT joined_by FROM agents WHERE name=?", (target,)).fetchone()
    if row is None or victim is None or victim["joined_by"] is None or row["joined_by"] is not None:
        return False
    if row["kind"] == "owner":
        return True
    return db.execute(
        """SELECT 1 FROM channels c JOIN team_members m ON m.channel=c.channel
           WHERE c.lead=? AND m.agent=?""",
        (actor, target),
    ).fetchone() is not None


def check_may_archive(db: sqlite3.Connection, actor: str, target: str) -> None:
    """Raise NotAllowed unless actor may archive target; InvalidInput if it holds open work."""
    if not may_archive(db, actor, target):
        raise NotAllowed()
    if blocked(db, [target]):
        raise InvalidInput("That helper holds open work")
