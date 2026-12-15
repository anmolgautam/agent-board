"""Read current idle spells and active builder presence in the classified wait transaction."""

from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
import json
import sqlite3
from typing import TYPE_CHECKING

from . import store_archive
from .board_policy import BoardPolicyContext, resolve_board_policy
from .presence import waiting_since
from .states import STATES, is_closed

if TYPE_CHECKING:
    from .store import Store
    from .store_presence import PresenceActivity


ROSTER_LIMIT = 8
MAX_IN_MEMORY_BUILDERS = 1024
_WINDOW_IDS = count(1)
_ASSIGNED_STATES = json.dumps([state for state in STATES if state != "backlog" and not is_closed(state)])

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
    WHERE m.agent<>:actor AND instr(m.agent,'-')>0
      AND (substr(m.agent,instr(m.agent,'-')+1)||'-') GLOB 'builder-*'
      AND (s.last_seen >= :recent OR (m.agent,s.handle) IN (
          SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(:active)
      ))
      AND m.agent NOT IN ({shown})
      AND NOT """ + store_archive.archived_sql("m.agent") + """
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

# Every operation that binds a builder emits one of these existing events in
# its task transaction. An assignment and release can both fall between polls.
_BINDINGS = """
WITH shown(name) AS MATERIALIZED ({shown}),
channels(channel) AS MATERIALIZED (
    SELECT DISTINCT ch.value FROM shown
    CROSS JOIN agents a ON a.name=shown.name CROSS JOIN json_each(a.channels) ch
)
SELECT CASE WHEN e.type IN ('claim','claim.taken_over') THEN e.author ELSE json_extract(e.data,'$.builder') END AS builder,
       max(e.id) AS binding FROM channels ch
CROSS JOIN event_boards b ON b.board=ch.channel AND b.event_id>:after
CROSS JOIN events e ON e.id=b.event_id
WHERE e.type IN ('task.create','task.assign','task.move','task.promoted','claim','claim.taken_over')
      AND e.state != 'backlog' AND builder IN (SELECT name FROM shown)
GROUP BY builder
"""


_MEMORY_NAMES = "SELECT value FROM json_each(:shown)"
_OVERFLOW_NAMES = "SELECT builder FROM temp.roster_receipts WHERE window=:window"


@dataclass(frozen=True, slots=True)
class WaitRoster:
    builders: tuple[str, ...] = ()
    more: int = 0
    waiting_for: str | None = None
    through: int = 0


EMPTY = WaitRoster()


class BuilderReceipts:
    """Keep at most MAX_IN_MEMORY_BUILDERS names per lead window.

    Larger windows use the connection's indexed temporary table. Forgetting a
    window drops its rows. Each receipt names the event snapshot actually sent.
    """

    def __init__(self, through: int) -> None:
        self.window = next(_WINDOW_IDS)
        self.names: dict[str, int] = {}
        self._store: Store | None = None
        self.checked_through = through

    def record(self, store: "Store", page: WaitRoster) -> None:
        if self._store is None and len(self.names) + len(page.builders) <= MAX_IN_MEMORY_BUILDERS:
            for name in page.builders:
                self.names[name] = max(self.names.get(name, 0), page.through)
        else:
            records = self.names.copy()
            for name in page.builders:
                records[name] = max(records.get(name, 0), page.through)
            with store._lock:
                if self._store is None:
                    store._db.execute("""CREATE TEMP TABLE IF NOT EXISTS roster_receipts(
                        window INTEGER, builder TEXT, through INTEGER, PRIMARY KEY(window,builder)
                    ) WITHOUT ROWID""")
                store._db.execute("""
                    INSERT INTO temp.roster_receipts SELECT ?,key,value FROM json_each(?) WHERE true
                    ON CONFLICT(window,builder) DO UPDATE SET through=max(through,excluded.through)
                """, (self.window, json.dumps(records)))
            self.names.clear()
            self._store = store
        # An earlier page may finish writing after a later read. Recheck all
        # bindings since that page; newer successful receipts survive the check.
        self.checked_through = min(self.checked_through, page.through)

    @property
    def names_query(self) -> str:
        return _OVERFLOW_NAMES if self._store is not None else _MEMORY_NAMES

    def bindings(self) -> dict[str, str | int]:
        return {"shown": json.dumps(list(self.names)), "window": self.window}

    def refresh(self, db: sqlite3.Connection, through: int) -> None:
        if through == self.checked_through or (not self.names and self._store is None):
            return
        params = {**self.bindings(), "after": self.checked_through}
        for name, binding in db.execute(_BINDINGS.format(shown=self.names_query), params):
            if self._store is not None:
                db.execute("DELETE FROM temp.roster_receipts WHERE window=? AND builder=? AND through<?",
                           (self.window, name, binding))
            elif self.names[name] < binding:
                del self.names[name]

    def close(self) -> None:
        if self._store is not None:
            with self._store._lock:
                self._store._db.execute("DELETE FROM temp.roster_receipts WHERE window=?", (self.window,))


def _active_windows(activity: "PresenceActivity | None", recent: float) -> str:
    """Apply the same observed activity and blocking-wait continuity as board who."""
    if activity is None:
        return "[]"
    active = {(name, obs.handle) for name, obs in activity.seen.items() if obs.seen >= recent}
    for episodes in (activity.waits, activity.recent):
        for name, episode in episodes.items():
            if waiting_since(live_handle=episode.handle, monotonic_now=activity.monotonic_now,
                             ticket=activity.waits.get(name), last_wait=activity.recent.get(name)) is not None:
                active.add((name, episode.handle))
    return json.dumps(list(active))


def read(db: sqlite3.Connection, actor: str, channels: str, *, now: float,
         receipts: BuilderReceipts | None = None, activity: "Callable[[], PresenceActivity] | None" = None,
         terminal: bool = False) -> WaitRoster:
    """Read a capped idle roster or the assigning lead. Info pages can carry waiting_for alongside entries."""
    params = {"actor": actor, "channels": channels, "open": _ASSIGNED_STATES}
    leads = db.execute(_LEADS, params).fetchall()
    led = [row["channel"] for row in leads if row["lead"] == actor]
    if led and not terminal:
        through = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
        if receipts is not None:
            receipts.refresh(db, through)
        history = receipts.bindings() if receipts is not None else {"shown": "[]"}
        policy = resolve_board_policy(BoardPolicyContext())
        recent = now - policy.quiet_after_seconds
        rows = db.execute(_BUILDERS.format(shown=receipts.names_query if receipts else _MEMORY_NAMES), {
            **params, **history, **store_archive.archived_params(now, policy.helper_archive_after_seconds),
            "led": json.dumps(led), "cap": ROSTER_LIMIT, "recent": recent,
            "active": _active_windows(activity() if activity is not None else None, recent),
        }).fetchall()
        return WaitRoster(tuple(row["agent"] for row in rows), rows[0]["total"] - len(rows) if rows else 0, through=through)
    # Keep this role check in sync with the builder GLOB in _BUILDERS.
    if not led and leads and actor.split("-", 2)[1:2] == ["builder"] and db.execute(_HAS_WORK, params).fetchone() is None:
        return WaitRoster(waiting_for=leads[0]["lead"])
    return EMPTY
