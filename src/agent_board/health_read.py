"""Bounded, scoped reads of the facts that tell whether everything is working. What they mean is decided in `health`.

Each read is one grouped statement over the asked projects, never one for each project or agent. A limit applies after
the scope and takes from every project in turn, so a very large project cannot hide a small one.
"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
import json
import sqlite3
from typing import Literal, NamedTuple, cast

from .cli_opencode import not_confirmed
from .store_pickup_read import _RESOLVE_TARGETS
from .store_threads import AllBoards, BoardScope
from .store_wake_binding import binding_status
from .store_wake_hold import SENT_BY_ITSELF, UNKNOWN
from .store_wake_limit import LimitHold
from .wake_methods import DEFAULT_METHOD, KINDS as WAKE_KINDS, METHODS, bound_kind, capabilities, is_wake_method, matching

WORK_LIMIT = 5_000
WAKE_LIMIT = 2_000
ENDED_WAKE_SECONDS = 7 * 86_400
ENDING_WAKE_SECONDS = 86_400

Work = Literal["review", "doc_review", "assignment", "fix", "claim", "answer", "question"]
ThreadKind = Literal["task", "doc", "room"]
WakeState = Literal["pending", "approved", "verified", "off", "stale", "expired", "failed", "unavailable"]
WakeReason = Literal[
    "terminal_channel_required", "channel_disconnected", "unsupported_tool", "codex_unavailable", "wake_on_hold", "other_project",
]

# When the agent that owes the work took up the request, or NULL. The receipt is the one stored for this very request,
# and it counts only while nobody else was asked after it: a change of the agent opens the request again.
PICKED_UP_AT = """(
    SELECT max(receipt.created_at) FROM pickups AS taken INDEXED BY wake_pickup_hold
    JOIN events AS receipt ON receipt.id=taken.pickup_event_id
    WHERE taken.request_id={request} AND taken.closed_reason='picked' AND receipt.author={agent}
      AND NOT EXISTS (
          SELECT 1 FROM pickups AS waits WHERE waits.request_id={request} AND waits.slot=0 AND waits.closed_at IS NULL
      )
)"""


class WakeRuntime(NamedTuple):
    """What the running server knows about waking agents. Without a server it can wake nobody through a window."""

    codex_available: bool = False
    channel_connected: Callable[[str, str, str], bool] | None = None
    hold_reason: Callable[[str, int], str | None] = lambda _agent, _generation: None
    limit_hold: Callable[[str, int], LimitHold | None] = lambda _agent, _generation: None
    # Why no Codex window can be woken, as a code.
    codex_reason: str | None = None
    last_ran: Callable[[str, int], float | None] = lambda _agent, _generation: None


DETACHED = WakeRuntime()

# One agent's wake facts, for a statement that names the agent `a` and joins WAKE_JOINS.
WAKE_COLUMNS = f"""
    a.kind, s.handle, w.method AS wake_method, w.state AS wake_state, w.generation AS wake_generation,
    w.expires_at AS wake_expires_at, w.channel AS wake_project, w.session_handle IS NOT s.handle AS wake_replaced,
    CASE WHEN a.kind='claude' AND w.method{matching(lambda method: method.needs_connector)}
              AND w.state IN ('pending','approved','verified') AND w.session_handle=s.handle
         THEN w.thread_uuid END AS wake_binding
"""
WAKE_JOINS = "LEFT JOIN sessions s ON s.name=a.name AND s.ended_at IS NULL"


class WakeView(NamedTuple):
    """One agent's wake as it is now, seen from the projects that were asked for."""

    state: WakeState
    reason: WakeReason | None = None
    expires_at: float | None = None
    chat_gone: bool = False
    # The wake limit that keeps waiting work back from a wake that is fine otherwise.
    limit: LimitHold | None = None
    # What exactly keeps the board from starting it now, as the code that `board wake show` explains.
    cause: str | None = None
    # When its host last said that a turn runs in its chat. That is a sign of life, also when the agent has not called the board.
    ran_at: float | None = None

    @property
    def works(self) -> bool:
        """Whether the board can start this agent now. Nothing else may decide that from the state alone.

        `wake_view` says "verified" only for a wake that has not ended and is for a project the caller speaks about.
        """
        return self.state == "verified" and self.limit is None


def wake_view(row: sqlite3.Row, runtime: WakeRuntime, now: float, projects: Collection[str] | None) -> WakeView | None:
    """Read one agent's wake from WAKE_COLUMNS and what this server can wake now. None: its parent gets its wakes.

    A wake brings the work of one project only. `projects` are those the caller speaks about, or None for all.
    A wake that is not bound to a project yet counts in each.
    """
    method, state, kind = row["wake_method"], row["wake_state"], row["kind"]
    if method == "parent":
        return None
    if state in ("off", "stale", "failed"):
        # A replaced session also makes a binding stale, but then the live one has another handle.
        asked = is_wake_method(method) and capabilities(method).own_lane  # Only such a host says whether a chat exists.
        gone = asked and state == "stale" and row["handle"] is not None and not row["wake_replaced"]
        return WakeView(cast(WakeState, state), chat_gone=gone)
    if kind not in WAKE_KINDS:
        return WakeView("unavailable", "unsupported_tool")
    if projects is not None and row["wake_project"] is not None and row["wake_project"] not in projects:
        return WakeView("unavailable", "other_project")
    readiness = binding_status(state, row["wake_generation"], row["wake_expires_at"], now) if state == "verified" else None
    if readiness == "expired":
        return WakeView("expired")
    ran_at = None
    if kind == "claude":
        binding = row["wake_binding"]
        if binding is None:
            return WakeView("unavailable", "terminal_channel_required")
        if runtime.channel_connected is None or not runtime.channel_connected(row["agent"], row["handle"], binding):
            return WakeView("unavailable", "channel_disconnected")
    elif state is not None and kind == "codex" and not runtime.codex_available:
        return WakeView("unavailable", "codex_unavailable", cause=runtime.codex_reason)
    elif state is not None and (not is_wake_method(method) or bound_kind(method) != kind or row["wake_replaced"]):
        # Another window holds the name now, so neither an approval nor a wake can reach the bound one.
        return WakeView("stale")
    elif state in ("approved", "verified"):
        reason, ran_at = runtime.hold_reason(row["agent"], row["wake_generation"]), runtime.last_ran(row["agent"], row["wake_generation"])
        if reason is not None and reason not in SENT_BY_ITSELF:
            cause = "notice_unknown" if reason == UNKNOWN else reason
            if state == "approved":
                cause = not_confirmed(cause)
            return WakeView("unavailable", "wake_on_hold", chat_gone=reason == "opencode_gone", cause=cause, ran_at=ran_at)
    if state != "verified":
        return WakeView(cast(WakeState, state or "off"))
    # The last scan found the limit. This reads no table.
    limit = runtime.limit_hold(row["agent"], row["wake_generation"])
    return WakeView("verified", expires_at=row["wake_expires_at"] if readiness == "ready" else None, limit=limit, ran_at=ran_at)


@dataclass(frozen=True, slots=True)
class Project:
    """One visible project, its lead, and whether the board refuses to replace that lead while it has a session."""

    name: str
    lead: str | None
    control: bool


@dataclass(frozen=True, slots=True)
class Duty:
    """One piece of open work and the agent that owes it now."""

    project: str
    agent: str
    work: Work
    thread_kind: ThreadKind
    thread_id: int
    sent_at: float
    picked_up_at: float | None


@dataclass(frozen=True, slots=True)
class OwnerTasks:
    """How many tasks of one project wait for the owner's decision and for a merge."""

    decisions: int = 0
    merges: int = 0


def _within(scope: BoardScope, board: str | None) -> tuple[str, dict[str, object]]:
    """Name the visible projects as a table `chans`. A project outside the scope is never read."""
    if board is not None:
        names = [board] if isinstance(scope, AllBoards) or board in scope.channels else []
    elif isinstance(scope, AllBoards):
        return "chans(channel) AS MATERIALIZED (SELECT channel FROM channels)", {}
    else:
        names = sorted(scope.channels)
    return (
        "chans(channel) AS MATERIALIZED (SELECT channel FROM channels WHERE channel IN (SELECT value FROM json_each(:chans)))",
        {"chans": json.dumps(names)},
    )


def read_projects(db: sqlite3.Connection, scope: BoardScope, board: str | None) -> list[Project]:
    """Name the visible projects in binary order."""
    chans, params = _within(scope, board)
    rows = db.execute(
        f"""
        WITH {chans}
        SELECT channel, lead, channel IS (SELECT channel FROM board_control WHERE singleton=1) AS control
        FROM chans JOIN channels USING (channel) ORDER BY channel COLLATE BINARY
        """,  # noqa: S608 - Fixed fragments and bound values.
        params,
    )
    return [Project(row["channel"], row["lead"], bool(row["control"])) for row in rows]


# When the present reviewer was asked: at the request, or later when an assignment or a pool named another reviewer.
_REVIEWER_ASKED = """coalesce((
    SELECT named.id FROM events AS named INDEXED BY events_by_thread
    WHERE named.thread_id=t.id AND named.id>t.review_request_id AND named.type IN ('task.assign','review.pool')
      AND json_extract(named.data,'$.reviewer')=t.reviewer AND t.reviewer IS NOT (
          SELECT json_extract(prior.data,'$.reviewer') FROM events AS prior INDEXED BY events_by_thread
          WHERE prior.thread_id=t.id AND prior.id<named.id AND json_type(prior.data,'$.reviewer') IS NOT NULL
            AND prior.type IN ('task.create','task.assign','task.move','review.pool')
          ORDER BY prior.id DESC LIMIT 1
      )
    ORDER BY named.id DESC LIMIT 1
), t.review_request_id)"""
_TASKS = "chans CROSS JOIN tasks AS t INDEXED BY tasks_by_channel_state ON t.channel=chans.channel AND t.state"
_UNREAD_FINDINGS = """SELECT v.event_id FROM verdicts AS v WHERE v.request_id=t.review_request_id AND v.result='findings'
    AND NOT EXISTS (SELECT 1 FROM inbox WHERE agent=t.builder AND event_id=v.event_id AND acked_at IS NOT NULL)"""

# The work itself decides whether it is open, never an open pickup: a pickup closes its row long before the work is done.
# The one exception is the owner's answer. Once it is picked up, the task goes on under its claim, and the claim counts.
_DUTIES = f"""
answers AS (
    WITH selected AS (
        SELECT p.request_id,p.thread_id,p.kind,p.slot,p.key,p.target,th.channel
        FROM chans CROSS JOIN threads AS th ON th.channel=chans.channel
        CROSS JOIN pickups AS p INDEXED BY pickups_open_thread ON p.thread_id=th.id AND p.closed_at IS NULL
        WHERE p.paused_at IS NULL AND p.request_id>0 AND p.kind='decision'
    ) {_RESOLVE_TARGETS}
),
owed(channel, agent, thread_id, request_id, sent_id, work) AS (
    SELECT t.channel, t.reviewer, t.id, t.review_request_id, {_REVIEWER_ASKED}, 'review'
    FROM {_TASKS}='in_review'
    WHERE NOT EXISTS (SELECT 1 FROM verdicts WHERE request_id=t.review_request_id)
    UNION ALL
    SELECT d.channel, d.reviewer, d.thread_id, d.review_request_id, d.review_request_id, 'doc_review'
    FROM chans CROSS JOIN docs AS d INDEXED BY docs_status ON d.channel=chans.channel AND d.status='in_review'
    WHERE d.current_version=d.review_version
    UNION ALL
    SELECT channel, builder, id, request_id, request_id, 'assignment' FROM (
        SELECT t.channel, t.builder, t.id, coalesce((
            SELECT e.id FROM events AS e INDEXED BY events_by_thread
            WHERE e.thread_id=t.id AND e.type IN ('task.create','task.assign','task.move','task.promoted') AND (
                EXISTS (SELECT 1 FROM pickups AS p WHERE p.request_id=e.id AND p.slot=0 AND p.closed_at IS NULL AND p.kind='assignment')
                OR EXISTS (
                    SELECT 1 FROM pickups AS p INDEXED BY wake_pickup_hold
                    WHERE p.request_id=e.id AND p.closed_reason='picked' AND p.kind='assignment'
                )
            ) ORDER BY e.id DESC LIMIT 1
        ), (SELECT min(id) FROM events WHERE thread_id=t.id)) AS request_id
        FROM {_TASKS}='ready' WHERE t.builder IS NOT NULL
    )
    UNION ALL
    SELECT channel, builder, id, verdict_id, verdict_id, 'fix' FROM (
        SELECT t.channel, t.builder, t.id, ({_UNREAD_FINDINGS}) AS verdict_id
        FROM {_TASKS} IN ('fixing','stale') WHERE t.state='fixing' OR t.resume_state='fixing'
    ) WHERE verdict_id IS NOT NULL
    UNION ALL
    SELECT t.channel, c.agent, t.id, taken.id, taken.id, 'claim'
    FROM {_TASKS} IN ('building','fixing','stale')
    CROSS JOIN claims AS c INDEXED BY claims_current ON c.task_id=t.id AND c.superseded=0 AND (t.state='stale' OR c.lease_until<=:now)
    CROSS JOIN events AS taken ON taken.id=(
        SELECT max(e.id) FROM events AS e INDEXED BY events_by_thread
        WHERE e.thread_id=t.id AND e.type IN ('claim','claim.taken_over','claim.reclaimed')
    )
    -- Findings and an answer that nobody read come first. The claim that ran out meanwhile is the same work.
    WHERE NOT (t.builder IS c.agent AND (t.state='fixing' OR t.resume_state='fixing') AND EXISTS ({_UNREAD_FINDINGS}))
      AND NOT EXISTS (SELECT 1 FROM answers WHERE thread_id=t.id AND current_target=c.agent)
    UNION ALL
    SELECT channel, current_target, thread_id, request_id, request_id, 'answer' FROM answers WHERE current_target IS NOT NULL
    UNION ALL
    SELECT th.channel, CASE q.route
        WHEN 'agent' THEN q.route_name
        WHEN 'lead' THEN (SELECT lead FROM channels WHERE channel=th.channel)
        WHEN 'team' THEN (SELECT coordinator FROM teams WHERE channel=th.channel AND name=q.route_name)
    END, th.id, q.ask_event_id, q.ask_event_id, 'question'
    FROM chans CROSS JOIN threads AS th ON th.channel=chans.channel
    CROSS JOIN questions AS q INDEXED BY questions_open ON q.thread_id=th.id AND q.answer_event_id IS NULL
    LEFT JOIN tasks AS t ON t.id=th.id
    WHERE q.ask_event_id>0 AND (t.state IS NULL OR t.state NOT IN ('backlog','blocked_owner','done','cancelled'))
)
"""  # noqa: S608 - Fixed fragments and bound values.


def read_duties(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float, *, limit: int | None = None,
) -> tuple[list[Duty], Callable[[str], bool]]:
    """List the open work of the visible projects, and return a test for the projects that were read to the end."""
    chans, params = _within(scope, board)
    size = WORK_LIMIT if limit is None else limit
    rows = db.execute(
        f"""
        WITH {chans}, {_DUTIES}, ranked AS (
            SELECT owed.*, count(*) OVER (PARTITION BY owed.channel) AS total,
                   row_number() OVER (PARTITION BY owed.channel ORDER BY owed.sent_id, owed.thread_id) AS position
            FROM owed CROSS JOIN team_members AS m ON m.channel=owed.channel AND m.agent=owed.agent
        ), page AS MATERIALIZED (SELECT * FROM ranked ORDER BY position, channel COLLATE BINARY LIMIT :size)
        SELECT page.*, th.kind, sent.created_at AS sent_at, CASE WHEN page.work='claim' THEN sent.created_at
               ELSE {PICKED_UP_AT.format(request="page.request_id", agent="page.agent")} END AS picked_up_at
        FROM page CROSS JOIN threads AS th ON th.id=page.thread_id CROSS JOIN events AS sent ON sent.id=page.sent_id
        ORDER BY page.position, page.channel COLLATE BINARY
        """,  # noqa: S608 - Fixed fragments and bound values.
        {**params, "now": now, "include_answered": False, "size": size},
    ).fetchall()
    duties = [
        Duty(row["channel"], row["agent"], row["work"], row["kind"], row["thread_id"], row["sent_at"], row["picked_up_at"])
        for row in rows
    ]
    return duties, _finished(rows, size)


def _finished(rows: list[sqlite3.Row], size: int) -> Callable[[str], bool]:
    """Tell which projects were read to the end. A page that is full after the first row of each may miss whole projects."""
    if len(rows) < size:
        return lambda _project: True
    read: dict[str, int] = {}
    totals: dict[str, int] = {}
    for row in rows:
        read[row["channel"]] = read.get(row["channel"], 0) + 1
        totals[row["channel"]] = row["total"]
    absent = bool(rows) and rows[-1]["position"] > 1
    return lambda project: read[project] == totals[project] if project in read else absent


# A method can only wake its own kind of agent. The one parameter says whether Codex can be woken now.
_APPROVABLE = " OR ".join(
    f"({':codex AND ' if method.name == DEFAULT_METHOD else ''}a.kind='{method.kind}' AND w.method='{method.name}')"
    for method in METHODS
)


def read_wakes(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float, codex_available: bool, *, limit: int | None = None,
) -> tuple[list[sqlite3.Row], Callable[[str], bool]]:
    """List the open wake requests, and the wakes that ended or will end soon, with the project each one belongs to.

    A wake works in one project only. A request that names none yet stands in every project of its agent.
    """
    chans, params = _within(scope, board)
    size = WAKE_LIMIT if limit is None else limit
    rows = db.execute(
        f"""
        WITH {chans}
        SELECT m.channel, a.name AS agent, a.tool_name, w.set_at, {WAKE_COLUMNS},
               count(*) OVER (PARTITION BY m.channel) AS total,
               row_number() OVER (PARTITION BY m.channel ORDER BY w.set_at DESC, a.name) AS position
        FROM chans CROSS JOIN team_members AS m ON m.channel=chans.channel
        CROSS JOIN wake_targets AS w ON w.agent=m.agent CROSS JOIN agents AS a ON a.name=m.agent {WAKE_JOINS}
        WHERE w.session_handle IS s.handle AND (w.channel IS NULL OR w.channel=m.channel) AND (
            (w.state='pending' AND ({_APPROVABLE}))
            OR (w.state='verified' AND w.generation>0 AND w.expires_at>=:oldest AND w.expires_at<=:soon)
        )
        ORDER BY position, m.channel COLLATE BINARY LIMIT :size
        """,  # noqa: S608 - Fixed fragments and bound values.
        {**params, "codex": codex_available, "oldest": now - ENDED_WAKE_SECONDS, "soon": now + ENDING_WAKE_SECONDS, "size": size},
    ).fetchall()
    return rows, _finished(rows, size)


def read_owner_tasks(db: sqlite3.Connection, scope: BoardScope, board: str | None) -> dict[str, OwnerTasks]:
    """Count each project's open decisions and tasks ready to merge. A task with both counts as a decision."""
    chans, params = _within(scope, board)
    rows = db.execute(
        f"""
        WITH {chans}, asked AS MATERIALIZED (
            SELECT task_id FROM decisions INDEXED BY decisions_open WHERE answer_event_id IS NULL AND ask_event_id IS NOT NULL
        )
        SELECT channel, sum(decide) AS decisions, sum(1-decide) AS merges FROM (
            SELECT t.channel, 1 AS decide FROM asked CROSS JOIN tasks AS t ON t.id=asked.task_id
            WHERE t.state NOT IN ('backlog','done','cancelled') AND t.channel IN (SELECT channel FROM chans)
            UNION ALL
            SELECT t.channel, 0 FROM {_TASKS}='passed_review' WHERE t.id NOT IN (SELECT task_id FROM asked)
        ) GROUP BY channel
        """,  # noqa: S608 - Fixed fragments and bound values.
        params,
    )
    return {row["channel"]: OwnerTasks(row["decisions"], row["merges"]) for row in rows}


def read_memberships(db: sqlite3.Connection, scope: BoardScope, board: str | None, agents: Collection[str]) -> list[tuple[str, str]]:
    """Name each visible project of each of these agents."""
    chans, params = _within(scope, board)
    rows = db.execute(
        f"""
        WITH {chans}
        SELECT m.channel, m.agent FROM chans CROSS JOIN json_each(:agents) AS wanted
        CROSS JOIN team_members AS m ON m.channel=chans.channel AND m.agent=wanted.value ORDER BY m.channel, m.agent
        """,  # noqa: S608 - Fixed fragments and bound values.
        {**params, "agents": json.dumps(sorted(agents))},
    )
    return [(row["channel"], row["agent"]) for row in rows]


def read_people(db: sqlite3.Connection, wanted: Collection[tuple[str, str]]) -> dict[tuple[str, str], sqlite3.Row]:
    """Read the session and the wake of each (project, agent), and of the agents that started it and are in that project."""
    if not wanted:
        return {}
    rows = db.execute(
        f"""
        WITH RECURSIVE people(channel, name) AS (
            SELECT json_extract(value,'$[0]'), json_extract(value,'$[1]') FROM json_each(?)
            UNION
            SELECT m.channel, m.agent FROM people CROSS JOIN agents AS child ON child.name=people.name
            CROSS JOIN team_members AS m ON m.channel=people.channel AND m.agent=child.joined_by
        )
        SELECT people.channel, a.name AS agent, a.tool_name, a.joined_by, s.last_seen, {WAKE_COLUMNS}
        FROM people CROSS JOIN agents AS a ON a.name=people.name {WAKE_JOINS}
        LEFT JOIN wake_targets AS w ON w.agent=a.name
        """,  # noqa: S608 - Fixed fragments and bound values.
        (json.dumps(sorted(wanted)),),
    )
    return {(row["channel"], row["agent"]): row for row in rows}


def count_agents(db: sqlite3.Connection, scope: BoardScope) -> int:
    """Count the agents of the visible projects."""
    chans, params = _within(scope, None)
    return int(db.execute(
        f"WITH {chans} SELECT count(DISTINCT m.agent) FROM chans CROSS JOIN team_members AS m ON m.channel=chans.channel",  # noqa: S608 - Fixed.
        params,
    ).fetchone()[0])


def read_briefs(db: sqlite3.Connection, threads: Iterable[int]) -> dict[int, str]:
    """Return the text that names each task, document or room of a short list."""
    rows = db.execute(
        """
        SELECT th.id, CASE th.kind
            WHEN 'doc' THEN (SELECT title FROM docs WHERE thread_id=th.id)
            WHEN 'room' THEN th.name
            ELSE (SELECT CASE WHEN json_valid(data) THEN json_extract(data,'$.text') END FROM events
                  WHERE thread_id=th.id AND type='task.create' ORDER BY id LIMIT 1)
        END AS text
        FROM json_each(?) AS wanted CROSS JOIN threads AS th ON th.id=wanted.value
        """,
        (json.dumps(sorted(set(threads))),),
    )
    return {row["id"]: row["text"] if isinstance(row["text"], str) else "" for row in rows}
