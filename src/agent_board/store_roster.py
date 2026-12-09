"""Read unassigned builders and their channel leads in the classified wait transaction."""

from collections.abc import Collection
from dataclasses import dataclass
import json
import sqlite3

from .states import STATES, is_closed


ROSTER_LIMIT = 8
_OPEN_STATES = json.dumps([state for state in STATES if not is_closed(state)])

# A lead is the holder of the channel slot. New joins persist their requested
# role in the second component of the agent name, including focuses and twins.
_LEADS = """
SELECT ch.channel, ch.lead FROM json_each(:channels) scope
CROSS JOIN channels ch ON ch.channel=scope.value
CROSS JOIN team_members m ON m.channel=ch.channel AND m.agent=:actor
WHERE ch.lead IS NOT NULL ORDER BY m.rowid
"""

# Look up open assignments once per relevant channel, including a candidate's
# other memberships. A long history of closed tasks does not enlarge this read.
_ASSIGNED = """
SELECT t.builder FROM work_channels w
CROSS JOIN tasks t INDEXED BY tasks_by_channel_state ON t.channel=w.channel
WHERE t.state IN (SELECT value FROM json_each(:open)) AND t.builder IS NOT NULL
"""

_BUILDERS = """
/* wait roster */
WITH candidates AS MATERIALIZED (
    SELECT DISTINCT m.agent FROM json_each(:led) ch
    CROSS JOIN team_members m ON m.channel=ch.value
    CROSS JOIN sessions s ON s.name=m.agent AND s.ended_at IS NULL
    WHERE m.agent<>:actor AND unseen_builder(m.agent)
),
work_channels(channel) AS MATERIALIZED (
    SELECT DISTINCT ch.value FROM candidates c
    CROSS JOIN agents a ON a.name=c.agent CROSS JOIN json_each(a.channels) ch
)
SELECT agent, count(*) OVER () AS total FROM candidates
WHERE agent NOT IN (""" + _ASSIGNED + """)
ORDER BY agent LIMIT :cap
"""

_HAS_WORK = """
/* wait roster */
WITH work_channels(channel) AS (SELECT value FROM json_each(:channels))
SELECT 1 FROM (""" + _ASSIGNED + """) WHERE builder=:actor LIMIT 1
"""


@dataclass(frozen=True, slots=True)
class WaitRoster:
    builders: tuple[str, ...] = ()
    more: int = 0
    waiting_for: str | None = None


EMPTY = WaitRoster()


def _is_builder(name: str) -> bool:
    parts = name.split("-", 2)
    return len(parts) >= 2 and parts[1] == "builder"


def read(db: sqlite3.Connection, actor: str, channels: str, shown: Collection[str] | None) -> WaitRoster:
    """Read a capped page of unseen builders or the first enrolled channel with a lead."""
    params = {"actor": actor, "channels": channels, "open": _OPEN_STATES}
    leads = db.execute(_LEADS, params).fetchall()
    led = [row["channel"] for row in leads if row["lead"] == actor]
    if led and shown is not None:
        # Probe the live window's receipt set without copying all previous names
        # into SQL on each recheck. The store lock covers registration and use.
        db.create_function("unseen_builder", 1, lambda name: name not in shown and _is_builder(name), deterministic=True)
        try:
            rows = db.execute(_BUILDERS, {**params, "led": json.dumps(led), "cap": ROSTER_LIMIT}).fetchall()
        finally:
            db.create_function("unseen_builder", 1, None)
        if rows:
            return WaitRoster(tuple(row["agent"] for row in rows), rows[0]["total"] - len(rows))
    elif not led and leads and _is_builder(actor) and db.execute(_HAS_WORK, params).fetchone() is None:
        return WaitRoster(waiting_for=leads[0]["lead"])
    return EMPTY
