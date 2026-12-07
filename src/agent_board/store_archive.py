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


_HOST = "owner"


def _blocked_sql(name: str) -> str:
    return f"""(
            EXISTS (SELECT 1 FROM channels WHERE lead={name})
            OR EXISTS (SELECT 1 FROM teams WHERE coordinator={name})
            OR EXISTS (
                SELECT 1 FROM claims c JOIN tasks t ON t.id=c.task_id
                WHERE c.agent={name} AND c.superseded=0 AND t.state NOT IN (SELECT value FROM json_each(:closed))
            )
            OR EXISTS (SELECT 1 FROM tasks WHERE reviewer={name} AND state='in_review')
            OR EXISTS (SELECT 1 FROM docs WHERE reviewer={name} AND status='in_review')
            OR EXISTS (SELECT 1 FROM questions WHERE target={name} AND answer_event_id IS NULL)
        )"""


def archived_sql(name: str) -> str:
    """SQL condition: the agent named by the expression is an archived helper.

    Needs the parameters from archived_params. Durable last-seen only: the in-memory seen overlay
    never changes who is archived, so every reader and the post path agree.
    """
    return f"""(
        EXISTS (
            SELECT 1 FROM agents ax WHERE ax.name={name} AND ax.joined_by IS NOT NULL AND :cutoff > (
                SELECT max(COALESCE(s.last_seen, s.ended_at)) FROM sessions s WHERE s.name=ax.name
            )
        ) AND NOT {_blocked_sql(name)}
    )"""


def archived_params(now: float, after_seconds: int) -> dict[str, object]:
    """Bind the parameters archived_sql needs."""
    return {"cutoff": now - clamp_after_seconds(after_seconds), "closed": closed_states_json()}


def blocked(db: sqlite3.Connection, names: Collection[str]) -> set[str]:
    """Return names that must never be archived: lead, coordinator, claim, review or open question."""
    if not names:
        return set()
    rows = db.execute(
        f"SELECT DISTINCT n.value AS name FROM json_each(:names) n WHERE {_blocked_sql('n.value')}",
        {"names": json.dumps(sorted(names)), "closed": closed_states_json()},
    )
    return {row["name"] for row in rows}


def idle_helpers(db: sqlite3.Connection, names: Collection[str], now: float, after_seconds: int) -> set[str]:
    """Return the helpers among names that are archived (durable last-seen time, no open work)."""
    if not names:
        return set()
    rows = db.execute(
        f"SELECT n.value AS name FROM json_each(:names) n WHERE {archived_sql('n.value')}",
        {"names": json.dumps(sorted(names)), **archived_params(now, after_seconds)},
    )
    return {row["name"] for row in rows}


def may_archive(db: sqlite3.Connection, actor: str, target: str) -> bool:
    """Say whether actor may archive target: only the host, and only for a helper.

    This is the one place that decides who archives. Channel leads, guest owners and helpers
    never archive.
    """
    row = db.execute("SELECT joined_by FROM agents WHERE name=?", (actor,)).fetchone()
    victim = db.execute("SELECT joined_by FROM agents WHERE name=?", (target,)).fetchone()
    return actor == _HOST and row is not None and victim is not None and victim["joined_by"] is not None


def check_may_archive(db: sqlite3.Connection, actor: str, target: str) -> None:
    """Raise NotAllowed unless actor may archive target; InvalidInput if it holds open work."""
    if not may_archive(db, actor, target):
        raise NotAllowed()
    if blocked(db, [target]):
        raise InvalidInput("That helper holds open work")
