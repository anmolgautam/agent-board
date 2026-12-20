"""Typed thread lookup, membership and delivery inside store transactions."""

from collections.abc import Sequence
from dataclasses import dataclass
import json
import re
import sqlite3
from typing import TYPE_CHECKING, cast

from .errors import InvalidInput, NoRoute, NotAllowed, NotATask, UseDocCommand, NotFound
from .store_actions import ROOM_MENTION as _MENTION
from . import store_discussion
from .states import is_closed, lease_runs
from .store_grants import GRANTS_COLUMN, grants_params, parse_grants
from .store_common import parse_subject, MAX_PAGE_SIZE, _id_number, _limit, _optional_event_id
from .store_records import AnsweredQuestion, CloseBasis, Decision, Event, Handoff, MoveInfo, Question, read_events
from .store_roles import membership, team_slot

if TYPE_CHECKING:
    from .store import Store




@dataclass(frozen=True, slots=True)
class AllBoards:
    """Visibility granted by a caller that authenticated an owner."""


@dataclass(frozen=True, slots=True)
class Boards:
    """Visibility restricted to the given literal board keys."""

    channels: frozenset[str]


BoardScope = AllBoards | Boards


def scoped_channels(scope: BoardScope, channels: Sequence[str]) -> tuple[str, ...]:
    """Intersect a bounded explicitly requested batch with its authorized scope."""
    return tuple(
        channel for channel in dict.fromkeys(channels[:MAX_PAGE_SIZE])
        if isinstance(scope, AllBoards) or channel in scope.channels
    )


def _lookup_row(db: sqlite3.Connection, scope: BoardScope, subject: str) -> sqlite3.Row:
    kind, number = parse_subject(subject)
    query = {
        "task": "SELECT tasks.*, 'task' AS kind FROM tasks WHERE id=?",
        "room": "SELECT threads.*, '' AS state FROM threads WHERE id=? AND kind='room'",
        "doc": "SELECT threads.*, '' AS state FROM threads WHERE id=? AND kind='doc'",
    }[kind]
    row: sqlite3.Row | None
    if isinstance(scope, AllBoards):
        row = db.execute(query, (number,)).fetchone()
    else:
        row = db.execute(
            query + " AND channel IN (SELECT value FROM json_each(?))",
            (number, json.dumps(sorted(scope.channels))),
        ).fetchone()
    if row is None:
        raise NotFound(f"Unknown {kind}")
    # sqlite3 types fetchone() as Any; the row factory makes it a Row.
    return cast(sqlite3.Row, row)


def lookup(
    store: "Store", actor: str, subject: str, *, discussion: bool, reading: bool = False
) -> sqlite3.Row:
    """Resolve the typed id and enforce channel membership before returning its row."""
    row = _lookup_row(store._db, AllBoards(), subject)
    room = row["kind"] == "room"
    if room and not discussion:
        raise NotATask()
    if actor == "owner":
        if room and not reading:
            raise NotAllowed()
    elif membership(store._db, row["channel"], actor) is None:
        raise NotAllowed()
    if row["kind"] == "doc" and not (reading and discussion):
        raise UseDocCommand()
    return row


def _thread_events(db: sqlite3.Connection, thread_id: int, *, limit: int, before: str | None) -> list[Event]:
    query = "SELECT id FROM events WHERE thread_id = ?"
    params: tuple[int, ...] = (thread_id,)
    if before is not None:
        query += " AND id < ?"
        params += (_id_number(before, "e-"),)
    numbers = db.execute(query + " ORDER BY id DESC LIMIT ?", (*params, _limit(limit))).fetchall()
    return read_events(db, [row["id"] for row in reversed(numbers)])


def thread(
    db: sqlite3.Connection, scope: BoardScope, subject: str, *, limit: int = 20, before: str | None = None,
) -> list[Event]:
    """Read a legacy event page within the caller's authorized read snapshot."""
    row = _lookup_row(db, scope, subject)
    return _thread_events(db, row["id"], limit=limit, before=before)


def handoff(db: sqlite3.Connection, scope: BoardScope, task_id: str, *, now: float) -> Handoff:
    """Read a handoff within the caller's authorized snapshot without expiring a claim."""
    task = _lookup_row(db, scope, task_id)
    if task["kind"] != "task":
        raise NotATask()
    return _handoff(db, task, task_id, "owner", now)


# Start from the bounded, authorized selection and probe events_by_thread.
FINDINGS_ROUNDS_CTE = """
    rounds AS (
        SELECT e.thread_id, count(*) AS total
        FROM newest CROSS JOIN events e ON e.thread_id = newest.id
        JOIN verdicts v ON v.event_id = e.id
        WHERE v.result = 'findings' GROUP BY e.thread_id
    )
"""


def visible_state(state: str, lease: float | None, now: float | None) -> str:
    """Project lease expiry in a read snapshot without writing a stale event."""
    if now is not None and lease is not None and now >= lease and lease_runs(state):
        return "stale"
    return state


def last_move_id(db: sqlite3.Connection, task: int) -> str | None:
    """Read the most recent move of this task within the caller's snapshot."""
    row = db.execute(
        "SELECT id FROM events WHERE thread_id=? AND type='task.move' ORDER BY id DESC LIMIT 1", (task,),
    ).fetchone()
    return f"e-{row['id']}" if row else None


def read_closure(db: sqlite3.Connection, task: int, state: str, merged: str | None) -> tuple[CloseBasis | None, str | None]:
    """Read the close basis and original sign-off relay, including across lead changes."""
    if state != "done":
        return None, None
    row = db.execute(
        """SELECT CASE WHEN json_valid(e.data) THEN json_extract(e.data, '$.close_basis') END AS basis,
                  answer.author AS recorder
           FROM events e LEFT JOIN events answer ON answer.id=e.cause AND answer.thread_id=e.thread_id AND answer.type='decision.answer'
           WHERE e.thread_id=? AND e.type='task.done' ORDER BY e.id DESC LIMIT 1""", (task,),
    ).fetchone()
    if row and row["basis"] in ("merge_verified", "owner_signoff", "lead_recorded", "closed_unmerged"):
        return row["basis"], row["recorder"] if row["basis"] == "owner_signoff" else None
    return ("lead_recorded" if merged else "closed_unmerged"), None


_HANDOFF_QUESTIONS_SQL = """
    WITH open_ids AS (
        SELECT id FROM questions WHERE thread_id=:task AND answer_event_id IS NULL
        ORDER BY id LIMIT :open_limit
    ), recent_answers AS (
        SELECT q.id, a.id AS answer_id
        FROM events a CROSS JOIN questions q
        WHERE a.thread_id=:task AND a.type='question.answer'
          AND q.id=CAST(substr(json_extract(a.data,'$.question_id'),3) AS INTEGER)
          AND q.thread_id=a.thread_id AND q.answer_event_id=a.id
        ORDER BY a.id DESC LIMIT :answer_limit
    ), selected AS (
        SELECT id, NULL AS answer_id FROM open_ids
        UNION ALL SELECT id, answer_id FROM recent_answers
    )
    SELECT q.*, a.author AS answerer, json_extract(a.data,'$.answer') AS answer
    FROM selected JOIN questions q ON q.id=selected.id
    LEFT JOIN events a ON a.id=selected.answer_id
    ORDER BY selected.answer_id IS NOT NULL, selected.answer_id DESC, q.id
"""


def _handoff_questions(
    db: sqlite3.Connection, task: int,
) -> tuple[tuple[Question, ...], tuple[AnsweredQuestion, ...]]:
    open_questions = []
    answered = []
    for row in db.execute(_HANDOFF_QUESTIONS_SQL, {
        "task": task, "open_limit": store_discussion.MAX_OPEN_QUESTIONS, "answer_limit": 5,
    }):
        question = store_discussion.question_record(row)
        if row["answer_event_id"] is None:
            open_questions.append(question)
        else:
            answered.append(AnsweredQuestion(
                question.id, question.event_id, question.asker, question.target, question.question,
                f"e-{row['answer_event_id']}", row["answerer"], row["answer"],
            ))
    return tuple(open_questions), tuple(answered)


def _handoff(
    db: sqlite3.Connection, task: sqlite3.Row, task_id: str, actor: str, now: float | None,
) -> Handoff:
    current = db.execute(
        "SELECT * FROM claims WHERE task_id = ? AND superseded = 0", (task["id"],),
    ).fetchone()
    state = visible_state(task["state"], current["lease_until"] if current else None, now)
    binding = db.execute(
        "SELECT lead, git_dir, repo, branch FROM channels WHERE channel = ?", (task["channel"],),
    ).fetchone()
    coordinator = binding["lead"]
    next_to_act = {
        "ready": task["builder"], "building": task["builder"], "fixing": task["builder"],
        "blocked_owner": coordinator, "in_review": task["reviewer"], "passed_review": coordinator,
    }.get(state)
    recorded = db.execute(
        f"""WITH newest(id) AS (VALUES (?)), {FINDINGS_ROUNDS_CTE}
            SELECT (SELECT event_id FROM verdicts WHERE request_id = ?) AS event_id,
                   coalesce((SELECT total FROM rounds), 0) AS findings_rounds,
                   {GRANTS_COLUMN} AS grants""",
        (task["id"], task["review_request_id"], *grants_params(task["id"])),
    ).fetchone()
    verdict = read_events(db, [recorded["event_id"]])[0] if recorded["event_id"] is not None else None
    findings = (verdict,) if not is_closed(state) and verdict is not None and verdict.data["result"] == "findings" else ()
    decisions = () if state == "cancelled" else db.execute(
        """SELECT * FROM decisions WHERE task_id = ? AND answer_event_id IS NULL""", (task["id"],),
    )
    open_decisions = tuple(
        Decision(
            f"D-{row['id']}", f"e-{row['ask_event_id']}", row["question"],
            row["recommendation"], tuple(json.loads(row["options"])),
        )
        for row in decisions
    )
    open_questions, answered_questions = ((), ()) if state == "cancelled" else _handoff_questions(db, task["id"])
    unread = db.execute(
        """SELECT COUNT(*) FROM inbox JOIN events ON inbox.event_id = events.id
           WHERE inbox.agent = ? AND inbox.acked_at IS NULL AND events.thread_id = ?""",
        (actor, task["id"]),
    ).fetchone()[0]
    refs = {row["type"]: row for row in db.execute(
        """SELECT type,id,data FROM events WHERE id IN (
           (SELECT id FROM events WHERE thread_id=:task AND type='claim.released' ORDER BY id DESC LIMIT 1),
           (SELECT id FROM events WHERE thread_id=:task AND type='task.move' ORDER BY id DESC LIMIT 1))""",
        {"task": task["id"]},
    )}
    release, move = refs.get("claim.released"), refs.get("task.move")
    acquisition = db.execute(
        """SELECT cause,data FROM events WHERE thread_id=? AND type IN ('claim','claim.taken_over','claim.reclaimed')
           ORDER BY id DESC LIMIT 1""", (task["id"],),
    ).fetchone() if current else None
    data = json.loads(acquisition["data"]) if acquisition else {}
    basis, recorder = read_closure(db, task["id"], state, task["merged_commit"])
    return Handoff(
        task_id, task["channel"], state, task["builder"], task["reviewer"], task["worktree"],
        coordinator, next_to_act, task["review_commit"], task["merged_commit"],
        _optional_event_id(task["review_request_id"]), verdict, findings, open_decisions,
        open_questions, tuple(json.loads(task["owned_files"])), unread,
        f"c-{current['id']}" if current else None, task["team"], task["task_group"],
        binding["git_dir"], binding["repo"], binding["branch"],
        json.loads(release["data"]).get("head") if release else None,
        f"e-{release['id']}" if release else None,
        _optional_event_id(acquisition["cause"]) if acquisition else None,
        data.get("base"), data.get("from_claim"), bool(data.get("generated")), data.get("reclaimed_from"),
        findings_rounds=recorded["findings_rounds"],
        last_move=MoveInfo(f"e-{move['id']}", json.loads(move["data"])) if move else None,
        grants=parse_grants(recorded["grants"]),
        close_basis=basis, signoff_recorded_by=recorder, answered_questions=answered_questions,
    )


def task_recipients(db: sqlite3.Connection, channel: str, candidates: set[str | None]) -> set[str]:
    """Return current channel members among candidates, plus the owner exemption."""
    return {row[0] for row in db.execute(
        """
        SELECT agent FROM team_members
        WHERE channel = ? AND agent IN (SELECT value FROM json_each(?))
        UNION ALL SELECT 'owner'
        """,
        (channel, json.dumps(list(candidates))),
    )}


def room_recipients(db: sqlite3.Connection, channel: str, text: Sequence[str]) -> set[str | None]:
    """Select current room officers and explicitly mentioned channel members."""
    mentions = {m.lower() for part in text for m in _MENTION.findall(part)}
    mentions.difference_update(("lead", "coordinator"))
    # Role mentions are already included among the current room officers.
    rows = db.execute("""
        SELECT lead FROM channels WHERE channel=?
        UNION SELECT coordinator FROM teams WHERE channel=?
        UNION SELECT tm.agent FROM json_each(?) m JOIN team_members tm ON tm.agent=m.value WHERE tm.channel=?
    """, (channel, channel, json.dumps(sorted(mentions)), channel))
    return {row[0] for row in rows}


def question_route(store: "Store", channel: str, actor: str, target: str) -> tuple[str, str | None, str]:
    """Resolve a question once and retain its logical destination across handovers."""
    lead = store._coordinator(channel)
    if target in {"lead", "coordinator"} and (lead is None or actor == lead):
        raise NoRoute()
    if target == "coordinator":
        team = store._db.execute(
            """
            SELECT t.name, t.coordinator FROM team_members m JOIN teams t
              ON t.channel=m.channel AND t.name=m.team WHERE m.channel=? AND m.agent=?
        """,
            (channel, actor),
        ).fetchone()
        if team and team["coordinator"] and team["coordinator"] != actor:
            return "team", team["name"], team["coordinator"]
    elif target.startswith(("team:", "coordinator:")):
        role, _, name = target.partition(":")
        if not name:
            raise InvalidInput()
        holder = team_slot(store._db, channel, name)["holder"]
        if role == "coordinator" and (holder is None or holder == actor):
            raise NoRoute()
        if holder:
            return "team", name, holder
    elif target != "lead":
        agent = store._agent(target)
        if membership(store._db, channel, agent.name) is None:
            raise NotAllowed()
        return "agent", agent.name, agent.name
    if lead is None:
        raise NoRoute()
    return "lead", None, lead


def route_holder(store: "Store", channel: str, question: sqlite3.Row) -> str | None:
    """Read the current recipient of a saved logical question route."""
    if question["route"] == "lead":
        return store._coordinator(channel)
    if question["route"] == "agent":
        name: str = question["route_name"]
        return name
    row = store._db.execute(
        "SELECT coordinator FROM teams WHERE channel=? AND name=?", (channel, question["route_name"])
    ).fetchone()
    return row[0] if row else None


# The task reading of a mention: Unicode-aware boundary like TASK_MENTION, plus the team:NAME form.
_TASK_MENTION = re.compile(r"(?<![\w@])@(team:[A-Za-z0-9_-]+|[A-Za-z0-9][A-Za-z0-9_-]*)")


def _team_coordinator(db: sqlite3.Connection, channel: str, team: str) -> str | None:
    row = db.execute("SELECT coordinator FROM teams WHERE channel=? AND name=?", (channel, team)).fetchone()
    return row[0] if row else None


def resolve_mentions(
    store: "Store", task: sqlite3.Row, author: str | None, text: Sequence[str],
) -> dict[str, set[str | None]]:
    """Resolve each mention of a task message to the agents it names, empty when it matches nothing.

    `@lead` is the channel lead, `@coordinator` the task team's coordinator (else the lead, as for questions),
    `@team:NAME` that team's coordinator, anything else an agent name.
    """
    db, channel = store._db, task["channel"]
    mentions = sorted({found.lower() for value in text for found in _TASK_MENTION.findall(value)})
    resolved: dict[str, set[str | None]] = {mention: set() for mention in mentions}
    lead = store._coordinator(channel)
    for mention in mentions:
        if mention == "lead":
            resolved[mention] = {lead}
        elif mention == "coordinator":
            coordinator = _team_coordinator(db, channel, task["team"]) if task["team"] else None
            resolved[mention] = {coordinator if coordinator not in (None, author) else lead}
        elif mention.startswith("team:"):
            resolved[mention] = {_team_coordinator(db, channel, mention[5:])}
    names = [t for t in mentions if t not in ("lead", "coordinator") and not t.startswith("team:")]
    batch_size = db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    for start in range(0, len(names), batch_size):
        batch = names[start:start + batch_size]
        placeholders = ", ".join("?" for _ in batch)
        for row in db.execute(f"SELECT name FROM agents WHERE name IN ({placeholders})", batch):
            resolved[row["name"]] = {row["name"]}
    return resolved
