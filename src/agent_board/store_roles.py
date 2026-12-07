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
from .store_common import TASK_ROOM_SCOPE, _check_text

if TYPE_CHECKING:
    from .store import Store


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
        ON CONFLICT(agent,event_id) DO UPDATE SET acked_at=NULL
    """,
        {"actor": actor, "channel": channel, "team": team},
    )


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
        raise LeadTaken() if team is None else TeamTaken()
    if team is None:
        if holder is not None and holder != actor and db.execute(
            """
            SELECT 1 FROM board_control
            JOIN sessions ON sessions.name=? AND sessions.ended_at IS NULL
            WHERE board_control.singleton=1 AND board_control.channel=?
            """,
            (holder, channel),
        ).fetchone():
            raise NotAllowed("The control channel lead still has a live session")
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


def refusal_text(task_id: str, team: str | None, agent: str, role: str) -> str:
    """Return the refusal, naming the task team and the assignment command that fixes it."""
    if team:
        return f"Task {task_id} is on team {team}. Fix: board task assign {task_id} --{role} {agent}"
    return f"Task {task_id} is not on a team. Fix: board task assign {task_id} --team <team>"


def public_refusal(details: object) -> dict[str, str]:
    """Return the validated task, team, agent and role carried by a not_in_team error."""
    if not isinstance(details, dict):
        return {}
    task, agent, role, team = (details.get(key) for key in ("task", "agent", "role", "team"))
    if not isinstance(task, str) or not _TASK_ID.fullmatch(task):
        return {}
    if not isinstance(agent, str) or not _AGENT_NAME.fullmatch(agent):
        return {}
    if role not in _ASSIGN_ROLES:
        return {}
    if team is not None and (not isinstance(team, str) or len(team) > 32 or not _TEAM_NAME.fullmatch(team)):
        return {}
    fields = {"task": task, "agent": agent, "role": role}
    if isinstance(team, str):
        fields["team"] = team
    return fields


def membership_refusal(task: sqlite3.Row, agent: str, role: str) -> NotInTeam:
    """Refuse a bind and name the task team plus the lead command that fixes it."""
    team = task["team"]
    fields = {"task": f"T{task['id']}", "agent": agent, "role": role}
    if isinstance(team, str):
        fields["team"] = team
    return NotInTeam(refusal_text(fields["task"], fields.get("team"), agent, role), **fields)


def _remember_channel(db: sqlite3.Connection, agent: str, channel: str) -> None:
    row = db.execute("SELECT channels FROM agents WHERE name=?", (agent,)).fetchone()
    channels = json.loads(row[0])
    if channel not in channels:
        channels.append(channel)
        db.execute("UPDATE agents SET channels=? WHERE name=?", (json.dumps(channels), agent))


def enroll(db: sqlite3.Connection, channel: str, agent: str, team: str, role: str) -> dict[str, str]:
    """Move or add an agent's membership onto a team, releasing a slot they leave behind."""
    current = membership(db, channel, agent)
    if current is None:
        db.execute("INSERT INTO team_members(channel,agent,team) VALUES(?,?,?)", (channel, agent, team))
        _remember_channel(db, agent, channel)
        change = {"agent": agent, "action": "added", "team": team, "role": role}
    else:
        db.execute(
            "UPDATE team_members SET team=? WHERE channel=? AND agent=?", (team, channel, agent),
        )
        change = {"agent": agent, "action": "moved", "from_team": current, "team": team, "role": role}
    held = db.execute(
        "SELECT name FROM teams WHERE channel=? AND coordinator=? AND name!=? ORDER BY name",
        (channel, agent, team),
    ).fetchall()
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
