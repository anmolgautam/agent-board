"""Transactional team membership, lead slots and role handovers."""

from dataclasses import dataclass
import json
import re
import sqlite3
from typing import TYPE_CHECKING

from .errors import (
    AlreadyExists,
    HoldsClaim,
    InvalidInput,
    LeadTaken,
    NoTeam,
    NotAllowed,
    NotInTeam,
    RoleChanged,
    TeamTaken,
)
from .states import closed_states_json
from .store_common import TASK_ROOM_SCOPE, _check_text, _id_number

if TYPE_CHECKING:
    from .store import Store


# A returning holder may already have the event behind its follow cursor.
# SQLite's proposed insertion rowid is fresh within this handover transaction.
_HANDOVER_POSITION = """CASE WHEN EXISTS (
    SELECT 1 FROM pickups p WHERE p.request_id=excluded.event_id AND p.closed_at IS NULL
) THEN excluded.rowid ELSE inbox.rowid END"""


@dataclass(frozen=True)
class Role:
    """The holder and generation observed in the take transaction."""

    holder: str
    generation: int
    already_held: bool


def lead(db: sqlite3.Connection, channel: str) -> str | None:
    row = db.execute("SELECT lead FROM channels WHERE channel=?", (channel,)).fetchone()
    return row[0] if row else None


def membership(db: sqlite3.Connection, channel: str, actor: str) -> str | None:
    row = db.execute(
        "SELECT team FROM team_members WHERE channel=? AND agent=?", (channel, actor)
    ).fetchone()
    return row[0] if row else None


def team_slot(db: sqlite3.Connection, channel: str, team: str) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        "SELECT coordinator AS holder,generation FROM teams WHERE channel=? AND name=?",
        (channel, team),
    ).fetchone()
    if row is None:
        raise NoTeam()
    return row


def create(store: "Store", actor: str, channel: str, team: str) -> None:
    _check_text(team, limit=32)
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", team):
        raise InvalidInput()
    with store._write():
        store._require_coordinator(actor, channel)
        if not store._db.execute(
            "INSERT INTO teams(channel,name) VALUES (?,?) ON CONFLICT DO NOTHING", (channel, team)
        ).rowcount:
            raise AlreadyExists()


def handover(db: sqlite3.Connection, actor: str, channel: str, team: str | None) -> None:
    db.execute(
        f"""
        INSERT INTO inbox(agent,event_id,handover)
        SELECT :actor, event_id, 1 FROM (
            SELECT q.ask_event_id AS event_id FROM questions q JOIN threads th ON th.id=q.thread_id
            LEFT JOIN tasks ft ON ft.id=th.id
            WHERE {TASK_ROOM_SCOPE} AND th.channel=:channel AND q.answer_event_id IS NULL AND ft.state IS NOT 'cancelled' AND
            ((:team IS NULL AND q.route='lead') OR (q.route='team' AND q.route_name=:team))
            UNION SELECT d.ask_event_id FROM decisions d JOIN tasks t ON t.id=d.task_id
            WHERE :team IS NULL AND t.channel=:channel AND d.answer_event_id IS NULL AND t.state!='cancelled'
            UNION SELECT v.event_id FROM tasks t JOIN verdicts v ON v.request_id=t.review_request_id
            WHERE :team IS NULL AND t.channel=:channel AND t.state='passed_review' AND v.result='pass'
            UNION SELECT e.id FROM tasks t JOIN claims c ON c.task_id=t.id AND c.superseded=0
            JOIN events e ON e.thread_id=t.id AND e.type='claim.stale'
                AND json_extract(e.data,'$.claim_id')='c-' || c.id
            LEFT JOIN teams g ON g.channel=t.channel AND g.name=t.team
            WHERE t.channel=:channel AND t.state='stale'
              AND (t.team=:team OR (:team IS NULL AND g.coordinator IS NULL))
        ) WHERE event_id IS NOT NULL
        ON CONFLICT(agent,event_id) DO UPDATE SET acked_at=NULL,rowid={_HANDOVER_POSITION}
    """,
        {"actor": actor, "channel": channel, "team": team},
    )


def _active_control_lead(db: sqlite3.Connection, channel: str, holder: str) -> bool:
    """Return whether this is the control channel and its lead still has a live session."""
    return db.execute(
        """
        SELECT 1 FROM board_control
        JOIN sessions ON sessions.name=? AND sessions.ended_at IS NULL
        WHERE board_control.singleton=1 AND board_control.channel=?
        """,
        (holder, channel),
    ).fetchone() is not None


def _why_the_lead_stays(store: "Store", holder: str, now: float) -> str:
    """Say which way back to the earlier lead is open to a new chat of the same tool."""
    if store.wake_pinned(holder, now):
        return "lead_wake"
    kind = store._db.execute("SELECT kind FROM agents WHERE name=?", (holder,)).fetchone()[0]
    if kind == "opencode":
        return "lead_chat"
    return "lead_active"


def take(
    store: "Store", actor: str, channel: str, team: str | None, replace: bool, expect: str | None
) -> Role:
    _check_text(channel)
    if not channel or replace != (expect is not None):
        raise InvalidInput("Replacement requires --expect holder:generation")
    if expect is not None and not re.fullmatch(r"[a-z0-9-]{1,32}:[1-9][0-9]{0,18}", expect):
        raise InvalidInput()
    with store._write() as now:
        return take_locked(store, actor, channel, team, replace, expect, now)


def take_locked(
    store: "Store", actor: str, channel: str, team: str | None, replace: bool, expect: str | None, now: float,
) -> Role:
    """Take a validated role under the caller's existing transaction."""
    db = store._db
    member = membership(db, channel, actor)
    if member is None or (team is not None and member != team):
        if team is None:
            raise NotAllowed()
        raise NotInTeam()
    if team is None:
        slot = db.execute(
            "SELECT lead AS holder,generation FROM channels WHERE channel=?", (channel,)
        ).fetchone()
    else:
        slot = team_slot(db, channel, team)
    holder, generation = slot["holder"], slot["generation"]
    if replace and expect != f"{holder}:{generation}":
        raise RoleChanged(holder=holder, generation=generation)
    if holder == actor and not replace:
        return Role(actor, generation, True)
    if holder is not None and not replace:
        if team is not None:
            raise TeamTaken()
        if not _active_control_lead(db, channel, holder):
            raise LeadTaken()
        raise LeadTaken(why=_why_the_lead_stays(store, holder, now))
    if team is None:
        if holder is not None and holder != actor and _active_control_lead(db, channel, holder):
            raise NotAllowed("The control channel lead still has a live session", why=_why_the_lead_stays(store, holder, now))
        if db.execute(
            """
            SELECT 1 FROM claims c JOIN tasks t ON t.id=c.task_id
            WHERE t.channel=? AND c.agent=? AND c.superseded=0 AND t.state NOT IN (SELECT value FROM json_each(?)) LIMIT 1
        """,
            (channel, actor, closed_states_json()),
        ).fetchone():
            raise HoldsClaim()
        db.execute(
            "UPDATE channels SET lead=?,generation=generation+1 WHERE channel=?", (actor, channel)
        )
    else:
        db.execute(
            "UPDATE teams SET coordinator=?,generation=generation+1 WHERE channel=? AND name=?",
            (actor, channel, team),
        )
    handover(db, actor, channel, team)
    if holder is not None:
        room = db.execute(
            "SELECT id FROM threads WHERE channel=? AND name='leads'", (channel,)
        ).fetchone()[0]
        store._write_event(
            room,
            "lead.replaced" if team is None else "team.replaced",
            actor,
            "",
            now,
            {"channel": channel, "team": team, "previous": holder, "holder": actor},
            {holder, lead(db, channel)},
        )
    return Role(actor, generation + 1, False)


_TASK_ID = re.compile(r"T[1-9][0-9]{0,18}")
_AGENT_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_TEAM_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
_ASSIGN_ROLES = frozenset({"builder", "reviewer"})
_RECOVERIES = frozenset({"move"})


def refusal_text(
    task_id: str, team: str | None, agent: str, role: str, recovery: str | None = None, to_team: str | None = None,
) -> str:
    """Return the refusal, naming the task team and the command that fixes it in the task's state."""
    if team and recovery == "move":
        # Only a move may change the builder of a task that is no longer ready.
        destination = to_team or "<team>"
        return f"Task {task_id} is on team {team}. Fix: board task assign {task_id} --team {destination} --builder {agent} --cause <event>"
    if team:
        return f"Task {task_id} is on team {team}. Fix: board task assign {task_id} --{role} {agent}"
    return f"Task {task_id} is not on a team. Fix: board task assign {task_id} --team <team>"


def public_refusal(details: object) -> dict[str, str]:
    """Return the validated task, team, agent and role carried by a not_in_team error."""
    if not isinstance(details, dict):
        return {}
    task, agent, role, team = (details.get(key) for key in ("task", "agent", "role", "team"))
    recovery, to_team = details.get("recovery"), details.get("to_team")
    if not isinstance(task, str) or not _TASK_ID.fullmatch(task):
        return {}
    if not isinstance(agent, str) or not _AGENT_NAME.fullmatch(agent):
        return {}
    if not isinstance(role, str) or role not in _ASSIGN_ROLES:
        return {}
    if not all(value is None or _team_name(value) for value in (team, to_team)):
        return {}
    if recovery is not None and (not isinstance(recovery, str) or recovery not in _RECOVERIES):
        return {}
    fields = {"task": task, "agent": agent, "role": role}
    for key, value in (("team", team), ("recovery", recovery), ("to_team", to_team)):
        if isinstance(value, str):
            fields[key] = value
    return fields


def public_refusal_text(fields: dict[str, str]) -> str:
    """Return the refusal text for fields already checked by ``public_refusal``."""
    return refusal_text(
        fields["task"], fields.get("team"), fields["agent"], fields["role"], fields.get("recovery"), fields.get("to_team"),
    )


def _team_name(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 32 and _TEAM_NAME.fullmatch(value) is not None


def membership_refusal(db: sqlite3.Connection, task: sqlite3.Row, agent: str, role: str) -> NotInTeam:
    """Refuse a bind and name the task team plus the lead command that fixes it in the task's state."""
    team = task["team"]
    fields = {"task": f"T{task['id']}", "agent": agent, "role": role}
    if isinstance(team, str):
        fields["team"] = team
        if role == "builder" and task["state"] != "ready":
            fields["recovery"] = "move"
            if (current := membership(db, task["channel"], agent)) is not None:
                fields["to_team"] = current
    return NotInTeam(public_refusal_text(fields), **fields)


def _remember_channel(db: sqlite3.Connection, agent: str, channel: str) -> None:
    row = db.execute("SELECT channels FROM agents WHERE name=?", (agent,)).fetchone()
    channels = json.loads(row[0])
    if channel not in channels:
        channels.append(channel)
        db.execute("UPDATE agents SET channels=? WHERE name=?", (json.dumps(channels), agent))


def enroll(
    db: sqlite3.Connection, channel: str, agent: str, team: str, role: str, *, task: int, release: bool = False,
) -> dict[str, str]:
    """Move or add an agent's membership onto a team.

    A coordinator of another team stays in its seat unless ``release`` says to empty it. A move is
    refused while the agent still builds another open task on its current team, because that task
    would be left bound to a builder its team can no longer reach.
    """
    current = membership(db, channel, agent)
    if current is not None and db.execute(
        """SELECT 1 FROM tasks t WHERE t.channel=? AND t.team=? AND t.id<>?
           AND t.state != 'backlog' AND t.state NOT IN (SELECT value FROM json_each(?))
           AND (t.builder=? OR EXISTS (SELECT 1 FROM claims c WHERE c.task_id=t.id AND c.agent=? AND c.superseded=0))
           LIMIT 1""",
        (channel, current, task, closed_states_json(), agent, agent),
    ).fetchone():
        raise NotAllowed("The agent still builds an open task on its current team", why="builds_elsewhere")
    held = db.execute(
        "SELECT name FROM teams WHERE channel=? AND coordinator=? AND name!=? ORDER BY name",
        (channel, agent, team),
    ).fetchall()
    if held and not release:
        raise NotAllowed("The agent coordinates its team", why="holds_coordinator_seat")
    if current is None:
        db.execute("INSERT INTO team_members(channel,agent,team) VALUES(?,?,?)", (channel, agent, team))
        _remember_channel(db, agent, channel)
        change = {"agent": agent, "action": "added", "team": team, "role": role}
    else:
        db.execute(
            "UPDATE team_members SET team=? WHERE channel=? AND agent=?", (team, channel, agent),
        )
        change = {"agent": agent, "action": "moved", "from_team": current, "team": team, "role": role}
    for row in held:
        db.execute(
            "UPDATE teams SET coordinator=NULL,generation=generation+1 WHERE channel=? AND name=? AND coordinator=?",
            (channel, row[0], agent),
        )
    if len(held) == 1:
        change["released"] = held[0][0]
    elif held:
        change["released"] = ",".join(row[0] for row in held)
    return change


def membership_changes(store: "Store", assignment: str) -> list[dict[str, object]]:
    """Return the team changes written together with an assignment, right behind it in the event log."""
    number = _id_number(assignment, "e-")
    changes: list[dict[str, object]] = []
    with store._read():
        for row in store._db.execute(
            """SELECT e.type,e.data FROM events a JOIN events e ON e.id>a.id AND e.id<=a.id+2 AND e.thread_id=a.thread_id
               WHERE a.id=? ORDER BY e.id""", (number,),
        ):
            if row["type"] != "team.member":
                break
            changes.append(json.loads(row["data"]))
    return changes


def task_targets(db: sqlite3.Connection, task: sqlite3.Row) -> list[str]:
    recipients = {lead(db, task["channel"]), task["builder"], task["reviewer"]}
    if task["builder"] is None:
        recipients.update(
            row[0]
            for row in db.execute(
                "SELECT agent FROM team_members WHERE channel=? AND team=?", (task["channel"], task["team"])
            )
        )
    return sorted(name for name in recipients if name is not None)
