"""Public board, overview, pending, and presence resources."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
import json
import sqlite3
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from ..board_policy import BoardPolicyContext, resolve_board_policy
from ..health_read import PICKED_UP_AT
from .. import store_archive
from ..states import STATES
from ..store_wake_binding import binding_status
from ..store_wake_hold import QUEUED
from ..wake_methods import KINDS as WAKE_KINDS, bound_kind, is_wake_method
from ..store_common import MAX_MESSAGE_BYTES, MAX_QUESTION_BYTES, TASK_ROOM_SCOPE
from ..store_pickup_read import _RESOLVE_TARGETS
from ..store_presence import ISSUED_AT_SQL, NotListening, PresenceActivity, _status, flag_not_listening, idle_agents
from ..store_threads import AllBoards, BoardScope, scoped_channels
from .context import DETACHED, ApiContext, OwnerContext, WakeRuntime
from .errors import ApiError
from .health_items import Fix
from .pagination import BoardFilter, BoardPageQuery, Page, PageQuery, RESPONSE_BYTE_BUDGET, fit_page
from .scope import board_scope_clause, require_board
from .tasks import EventPage, TaskPage, TaskState, read_activity, read_tasks
from .titles import shown_title

router = APIRouter()

Role = Literal["lead", "coordinator", "helper"]
Status = Literal["active", "waiting", "quiet", "ended", "not seen"]
_ROLES: tuple[Role, ...] = ("lead", "coordinator", "helper")

class _Projection(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PendingItem(_Projection):
    """An outstanding question or decision on a visible thread."""

    id: str
    board: str
    kind: Literal["question.ask", "decision.ask"]
    thread_id: str
    event_id: str
    question: str
    asked_at: datetime


class PresenceClaim(_Projection):
    """A visible claim's subject and public task state."""

    task: str
    title: str
    state: TaskState


class PresenceReview(_Projection):
    """A visible review assignment, its event link, and when this reviewer picked it up."""

    task: str
    request_event: str
    picked_up_at: datetime | None


class PresenceCount(_Projection):
    """A count with an explicit indication when capped."""

    count: int
    capped: bool


class BoardItem(_Projection):
    """One visible board, its display information, and how much waits for the owner there."""

    id: str
    label: str
    lead: str | None
    needs_you: PresenceCount = Field(description="The same number as `needs_you` in this board's lane. Capped: at least this many.")


class NotListeningItem(_Projection):
    """A live agent with pending actions and no open wait past the threshold."""

    idle_seconds: int
    oldest_event: str
    oldest_task: str | None
    oldest_at: datetime
    reason: Literal["action", "inbox_backlog"]


class PresenceWake(_Projection):
    """An agent's public direct wake state, optional recovery reason and the end of a wake that works."""

    state: Literal["pending", "approved", "verified", "off", "stale", "expired", "failed", "unavailable"]
    unavailable_reason: Literal[
        "terminal_channel_required", "channel_disconnected", "unsupported_tool", "codex_unavailable", "wake_on_hold",
    ] | None = None
    expires_at: datetime | None = None


class PresenceWakeLimit(_Projection):
    """The wake limit that keeps this agent's waiting work back, and when the next wake is possible."""

    limit: Literal["hour", "day"]
    next_wake_at: datetime


class PresenceItem(_Projection):
    """One agent's authorized role, status and open work."""

    name: str
    kind: Literal["claude", "codex", "cursor", "opencode", "other"]
    tool_name: str | None = None
    team: str | None
    roles: list[Role]
    status: Status
    status_since: datetime | None
    last_seen_at: datetime | None
    claims: list[PresenceClaim]
    claims_more: bool
    reviews_owed: list[PresenceReview]
    reviews_more: bool
    unread: PresenceCount
    pickup: PresenceCount
    not_listening: NotListeningItem | None = None
    wake: PresenceWake | None = None
    wake_limit: PresenceWakeLimit | None = None
    helper_of: str | None = Field(default=None, description="The visible agent that started this helper.")
    needs_you: bool | None = Field(description=(
        "Whether this agent stands under `unreachable` in the lane of the asked board. Null: not known now."
    ))
    fix: Fix | None = Field(description="What makes this agent reachable again. Null when it can receive work.")


class TaskCounts(_Projection):
    """Exact counts for every public task state, including zero counts."""

    ready: PresenceCount
    backlog: PresenceCount
    building: PresenceCount
    blocked_owner: PresenceCount
    in_review: PresenceCount
    fixing: PresenceCount
    stale: PresenceCount
    passed_review: PresenceCount
    done: PresenceCount
    cancelled: PresenceCount


class BoardPage(Page[BoardItem]):
    """A page of visible boards."""


class PendingPage(Page[PendingItem]):
    """A page of visible pending questions and decisions."""


class PresencePage(Page[PresenceItem]):
    """A page of authorized agents and their visible work."""


class OverviewQuery(BaseModel):
    """Board selection and live stream bootstrap request."""

    model_config = ConfigDict(extra="forbid")

    board: BoardFilter | None = None
    live_bootstrap: bool = False


class Overview(_Projection):
    """A board summary with up to ten recent tasks, events and pending items per preview. Each has its own continuation."""

    board: str | None
    generation: str
    snapshot_event_id: str | None = Field(description="Latest visible event in this snapshot, or null for empty history.")
    bootstrap_cursor: str | None = Field(description="Opaque cursor valid for 30 seconds. Null unless live bootstrap was requested.")
    counts: TaskCounts
    tasks: TaskPage
    activity: EventPage
    pending: PendingPage


@router.get("/boards", operation_id="listBoards")
async def list_boards(context: OwnerContext, query: Annotated[PageQuery, Query()]) -> BoardPage:
    """List visible boards in binary key order."""
    key, sign = context.cursors.page(scope=context.scope, endpoint="boards", filters={}, direction="asc", before=query.before, key_type=int)
    items = await context.read(lambda db: read_boards(db, context.scope, before=key, limit=query.limit + 1))
    return _page(items, query.limit, sign, BoardPage.from_rows)


@router.get("/pending", operation_id="listPending")
async def list_pending(context: OwnerContext, query: Annotated[BoardPageQuery, Query()]) -> PendingPage:
    """List outstanding questions and decisions newest first."""
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="pending", filters={"board": query.board},
        direction="desc", before=query.before, key_type=int,
    )
    items = await context.read(lambda db: read_pending(db, context.scope, board=query.board, before=key, limit=query.limit + 1))
    return _page([(int(item.event_id[2:]), item) for item in items], query.limit, sign, PendingPage.from_rows)


@router.get("/presence", operation_id="listPresence")
async def list_presence(context: OwnerContext, query: Annotated[BoardPageQuery, Query()]) -> PresencePage:
    """List authorized agents in descending binary name order."""
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="presence", filters={"board": query.board},
        direction="desc", before=query.before, key_type=str,
    )
    items = await context.read(lambda db: read_presence(
        db, context.scope, board=query.board, before=key, limit=query.limit + 1, now=context.now, activity=context.activity(),
        wake=context.wake_runtime(),
    ))
    return _page([(item.name, item) for item in items], query.limit, sign, PresencePage.from_rows)


@router.get("/overview", operation_id="getOverview")
async def get_overview(context: OwnerContext, query: Annotated[OverviewQuery, Query()]) -> Overview:
    """Return one visible snapshot of counts and recent work."""
    if query.board is not None and query.live_bootstrap:
        raise ApiError("invalid_input")
    return await context.read(lambda db: _overview(db, context, query.board, query.live_bootstrap))


def _visible_boards(scope: BoardScope, board: str | None) -> tuple[str, dict[str, str]]:
    predicate, values = board_scope_clause(scope, "channel", board, parameter=":scope")
    params = {"scope": values[0]} if values else {}
    return f"SELECT rowid, channel, lead FROM channels WHERE {predicate}", params  # noqa: S608 - Visibility uses only bound values.


def read_boards(
    db: sqlite3.Connection, scope: BoardScope, *, before: int | None, limit: int,
) -> list[tuple[int, BoardItem]]:
    """Read a bounded page in binary channel key order."""
    query, params = _visible_boards(scope, None)
    cursor = (
        " WHERE channel > (SELECT channel FROM channels WHERE rowid=:before) COLLATE BINARY"
        if before is not None else ""
    )
    rows = db.execute(
        "SELECT rowid, channel, lead FROM (" + query + ")" + cursor  # noqa: S608
        + " ORDER BY channel COLLATE BINARY LIMIT :limit",
        {**params, "before": before, "limit": limit},
    )
    return [(row["rowid"], BoardItem(
        id=row["channel"], label=row["channel"], lead=row["lead"], needs_you=PresenceCount(count=0, capped=True),
    )) for row in rows]


def read_counts(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None, now: float,
) -> dict[str, PresenceCount]:
    """Count every task in the visible scope with the public lease-aware state."""
    require_board(db, scope, board)
    return _counts(db, scope, board, now)


def _counts(db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float) -> dict[str, PresenceCount]:
    query, params = _visible_boards(scope, board)
    rows = db.execute(
        "WITH visible AS (" + query + ")"  # noqa: S608
        + """
        SELECT CASE WHEN t.state IN ('building','fixing') AND c.lease_until <= :now
                    THEN 'stale' ELSE t.state END AS public_state, count(*) AS count
        FROM visible CROSS JOIN tasks t INDEXED BY tasks_by_channel ON t.channel = visible.channel
        LEFT JOIN claims c ON c.task_id=t.id AND c.superseded=0 AND t.state IN ('building','fixing')
        GROUP BY public_state
        """,
        {**params, "now": now},
    )
    counts = {state: PresenceCount(count=0, capped=False) for state in STATES}
    for row in rows:
        counts[row["public_state"]] = PresenceCount(count=row["count"], capped=False)
    return counts


def _pending_page(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None, before: int | None, limit: int,
) -> list[PendingItem]:
    query, params = _visible_boards(scope, board)
    cursor = " AND ask_event_id < :before" if before is not None else ""
    rows = db.execute(
        f"""WITH visible AS MATERIALIZED ({query}),
        open_questions AS (
            SELECT 'Q-' || q.id AS id, th.channel, CASE th.kind WHEN 'room' THEN 'R' ELSE 'T' END || th.id AS subject,
                   q.ask_event_id, 'question.ask' AS kind,
                   CASE WHEN length(CAST(q.question AS BLOB)) <= :question_bytes THEN q.question END AS question
            FROM questions q
            CROSS JOIN threads th ON th.id=q.thread_id
            WHERE {TASK_ROOM_SCOPE} AND q.answer_event_id IS NULL AND q.ask_event_id IS NOT NULL
            AND th.channel IN (SELECT channel FROM visible)
            AND NOT EXISTS (SELECT 1 FROM tasks WHERE id=th.id AND state IN ('backlog','cancelled'))
        """  # noqa: S608 - Static thread predicate and bound board filters.
        + cursor + """
            ORDER BY ask_event_id DESC LIMIT :limit
        ), open_decisions AS (
            SELECT 'D-' || d.id AS id, t.channel, 'T' || t.id AS subject,
                   d.ask_event_id, 'decision.ask' AS kind,
                   CASE WHEN length(CAST(d.question AS BLOB)) <= :decision_bytes THEN d.question END AS question
            FROM decisions d
            CROSS JOIN tasks t ON t.id=d.task_id
            WHERE d.answer_event_id IS NULL AND d.ask_event_id IS NOT NULL AND t.state NOT IN ('backlog','cancelled')
            AND t.channel IN (SELECT channel FROM visible)
        """ + cursor + """
            ORDER BY ask_event_id DESC LIMIT :limit
        )
        SELECT page.*, e.created_at AS asked_at
        FROM (
            SELECT * FROM open_questions UNION ALL SELECT * FROM open_decisions
            ORDER BY ask_event_id DESC LIMIT :limit
        ) AS page JOIN events e ON e.id=page.ask_event_id
        ORDER BY page.ask_event_id DESC
        """,
        {**params, "before": before, "limit": limit, "question_bytes": MAX_QUESTION_BYTES, "decision_bytes": MAX_MESSAGE_BYTES},
    )
    result = []
    for row in rows:
        question = row["question"]
        if question is None:
            raise ApiError("response_too_large")
        result.append(PendingItem(
            id=row["id"], board=row["channel"], kind=row["kind"], thread_id=row["subject"],
            event_id=f"e-{row['ask_event_id']}", question=question, asked_at=datetime.fromtimestamp(row["asked_at"], UTC),
        ))
    return result


def read_pending(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None, before: int | None, limit: int,
) -> list[PendingItem]:
    """Read newest open questions and decisions on visible threads."""
    require_board(db, scope, board)
    return _pending_page(db, scope, board=board, before=before, limit=limit)


# One agent's wake facts, for a statement that names the agent `a` and joins WAKE_JOINS.
WAKE_COLUMNS = """
    a.kind, s.handle, w.method AS wake_method, w.state AS wake_state, w.generation AS wake_generation,
    w.expires_at AS wake_expires_at, w.session_handle IS NOT s.handle AS wake_replaced,
    CASE WHEN a.kind='claude' AND w.method='claude_channel'
              AND w.state IN ('pending','approved','verified') AND w.session_handle=s.handle
         THEN w.thread_uuid END AS wake_binding
"""
WAKE_JOINS = "LEFT JOIN sessions s ON s.name=a.name AND s.ended_at IS NULL"
_PRESENCE_WORK_CAP = 5
_PRESENCE_COUNT_CAP = 50


def _presence_members(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, before: str | None, limit: int, now: float,
) -> list[sqlite3.Row]:
    query, params = _visible_boards(scope, board)
    after = resolve_board_policy(BoardPolicyContext()).helper_archive_after_seconds
    bound: dict[str, object] = {**params, **store_archive.archived_params(now, after)}
    return list(db.execute(
        "WITH visible AS (" + query + "), page AS MATERIALIZED ("  # noqa: S608
        + """
            SELECT m.agent, CASE WHEN min(m.team)=max(m.team) THEN min(m.team) END AS team,
                   max(m.agent IS visible.lead) AS lead, max(m.agent IS t.coordinator) AS coordinator
            FROM visible CROSS JOIN team_members m ON m.channel=visible.channel
            JOIN teams t ON t.channel=m.channel AND t.name=m.team
            WHERE NOT """ + store_archive.archived_sql("m.agent") + (
            " AND m.agent < :before COLLATE BINARY" if before is not None else "") + """
            GROUP BY m.agent ORDER BY m.agent COLLATE BINARY DESC LIMIT :limit
        )
        SELECT page.*, a.tool_name, a.joined_by IS NOT NULL AS helper, s.last_seen,
        """ + WAKE_COLUMNS + """,
               CASE WHEN a.joined_by IS NOT NULL AND EXISTS (
                   SELECT 1 FROM visible CROSS JOIN team_members p ON p.channel=visible.channel AND p.agent=a.joined_by
               ) THEN a.joined_by END AS helper_of,
               CASE WHEN s.handle IS NULL THEN (SELECT max(ended_at) FROM sessions WHERE name=page.agent) END AS ended_at,
               CASE WHEN s.handle IS NOT NULL THEN """ + ISSUED_AT_SQL.format(name="page.agent") + """ END AS issued_at
        FROM page JOIN agents a ON a.name=page.agent
        """ + WAKE_JOINS + """
        LEFT JOIN wake_targets w ON w.agent=page.agent
        ORDER BY page.agent COLLATE BINARY DESC
        """,
        {**bound, "before": before, "limit": limit},
    ))


def _presence_claims(
    db: sqlite3.Connection, visible: str, params: dict[str, object],
) -> dict[str, list[PresenceClaim]]:
    return {
        row["name"]: [
            PresenceClaim(task=f"T{task}", state=state, title=shown_title(title))
            for task, state, title in json.loads(row["items"])
        ]
        for row in db.execute(
            "WITH visible AS MATERIALIZED (" + visible + ")"  # noqa: S608
            + """
            SELECT page.value AS name, (
                SELECT json_group_array(json_array(id, public_state, title))
                FROM (
                    SELECT t.id, CASE WHEN t.state IN ('building','fixing') AND c.lease_until <= :now
                                      THEN 'stale' ELSE t.state END AS public_state,
                           substr(COALESCE((
                               SELECT json_extract(data, '$.text') FROM events
                               WHERE thread_id=t.id AND type='task.create' ORDER BY id LIMIT 1
                           ),''), 1, 80) AS title
                    FROM claims c INDEXED BY claims_by_agent
                    JOIN tasks t ON t.id=c.task_id
                    JOIN visible ON visible.channel=t.channel
                    JOIN team_members m ON m.channel=t.channel AND m.agent=c.agent
                    WHERE c.superseded=0 AND c.agent=page.value AND t.state NOT IN ('done','cancelled')
                    ORDER BY c.task_id LIMIT :work_limit
                )
            ) AS items
            FROM json_each(:names) page
            """,
            params,
        )
    }


def _presence_reviews(
    db: sqlite3.Connection, visible: str, params: dict[str, object],
) -> dict[str, list[PresenceReview]]:
    result: dict[str, list[PresenceReview]] = {}
    for row in db.execute(
        "WITH visible AS (" + visible + "),"  # noqa: S608
        + """
        ranked AS (
            SELECT t.reviewer, t.id, t.review_request_id,
                   """ + PICKED_UP_AT.format(request="t.review_request_id", agent="t.reviewer") + """ AS picked_at,
                   row_number() OVER (PARTITION BY t.reviewer ORDER BY t.id) AS position
            FROM visible CROSS JOIN tasks t INDEXED BY tasks_by_channel ON t.channel=visible.channel
            JOIN team_members m ON m.channel=t.channel AND m.agent=t.reviewer
            JOIN events e ON e.id=t.review_request_id AND e.thread_id=t.id AND e.type='review.request'
            WHERE t.state='in_review' AND t.reviewer IN (SELECT value FROM json_each(:names))
        )
        SELECT reviewer, id, review_request_id, picked_at FROM ranked WHERE position <= :work_limit
        ORDER BY reviewer, position
        """,
        params,
    ):
        result.setdefault(row["reviewer"], []).append(
            PresenceReview(task=f"T{row['id']}", request_event=f"e-{row['review_request_id']}", picked_up_at=_utc(row["picked_at"])),
        )
    return result


def _presence_unread(
    db: sqlite3.Connection, visible: str, params: dict[str, object],
) -> dict[str, int]:
    return {
        row["name"]: row["count"]
        for row in db.execute(
            f"""WITH visible AS MATERIALIZED ({visible})
            SELECT page.value AS name, (
                SELECT count(*) FROM (
                    SELECT 1 FROM inbox i INDEXED BY inbox_unacked
                    JOIN events e ON e.id=i.event_id JOIN threads th ON th.id=e.thread_id
                    JOIN visible ON visible.channel=th.channel
                    JOIN team_members m ON m.channel=th.channel AND m.agent=i.agent
                    WHERE {TASK_ROOM_SCOPE} AND i.agent=page.value AND i.acked_at IS NULL LIMIT :count_limit
                )
            ) AS count
            FROM json_each(:names) page
            """,  # noqa: S608 - Static thread predicate and bound board filters.
            params,
        )
    }


def _presence_pickup(
    db: sqlite3.Connection, visible: str, params: dict[str, object],
) -> dict[str, int]:
    rows = db.execute(
        f"""WITH visible AS ({visible}),
        obligations AS (
            WITH selected AS (
                SELECT p.request_id, p.thread_id, p.kind, p.slot, p.key, p.target, th.channel
                FROM visible CROSS JOIN threads th ON th.channel=visible.channel
                CROSS JOIN pickups p INDEXED BY pickups_open_thread ON p.thread_id=th.id
                JOIN events e ON e.id=p.request_id AND e.thread_id=th.id
                WHERE {TASK_ROOM_SCOPE} AND p.closed_at IS NULL
            )
        """  # noqa: S608 - Static thread predicate and bound board filters.
        + _RESOLVE_TARGETS + """
        )
        SELECT current_target, count(*) AS count
        FROM obligations WHERE current_target IN (SELECT value FROM json_each(:names))
        GROUP BY current_target
        """,
        {**params, "include_answered": False},
    )
    return {row["current_target"]: row["count"] for row in rows}


def _count(value: int) -> PresenceCount:
    return PresenceCount(count=min(value, _PRESENCE_COUNT_CAP), capped=value > _PRESENCE_COUNT_CAP)


def _utc(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value is not None else None


def presence_wake(row: sqlite3.Row, runtime: WakeRuntime, now: float) -> PresenceWake | None:
    """Read one agent's wake state from WAKE_COLUMNS and what this server can wake now."""
    method, state, kind = row["wake_method"], row["wake_state"], row["kind"]
    if method == "parent":
        return None
    if state in ("off", "stale", "failed"):
        return PresenceWake(state=state)
    if kind not in WAKE_KINDS:
        return PresenceWake(state="unavailable", unavailable_reason="unsupported_tool")
    readiness = binding_status(state, row["wake_generation"], row["wake_expires_at"], now) if state == "verified" else None
    if readiness == "expired":
        return PresenceWake(state="expired")
    if kind == "claude":
        binding = row["wake_binding"]
        if binding is None:
            return PresenceWake(state="unavailable", unavailable_reason="terminal_channel_required")
        if runtime.channel_connected is None or not runtime.channel_connected(row["agent"], row["handle"], binding):
            return PresenceWake(state="unavailable", unavailable_reason="channel_disconnected")
    elif state is not None and kind == "codex" and not runtime.codex_available:
        return PresenceWake(state="unavailable", unavailable_reason="codex_unavailable")
    elif state is not None and (not is_wake_method(method) or bound_kind(method) != kind or row["wake_replaced"]):
        # Another window holds the name now, so neither an approval nor a wake can reach the bound one.
        return PresenceWake(state="stale")
    elif state in ("approved", "verified") and runtime.hold_reason(row["agent"], row["wake_generation"]) not in (None, QUEUED):
        return PresenceWake(state="unavailable", unavailable_reason="wake_on_hold")
    return PresenceWake(state=state or "off", expires_at=_utc(row["wake_expires_at"]) if readiness == "ready" else None)


def _wake_limit(row: sqlite3.Row, shown: PresenceWake | None, runtime: WakeRuntime) -> PresenceWakeLimit | None:
    """Name the limit that the last scan found, for a wake that works otherwise. This reads no table."""
    if shown is None or shown.state != "verified":
        return None
    held = runtime.limit_hold(row["agent"], row["wake_generation"])
    return PresenceWakeLimit(limit=held.limit, next_wake_at=datetime.fromtimestamp(held.opens_at, UTC)) if held is not None else None


def read_presence(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None, before: str | None, limit: int,
    now: float, activity: PresenceActivity | None = None,
    wake: WakeRuntime = DETACHED,
) -> list[PresenceItem]:
    """Page authorized agent names and read their bounded visible work and status."""
    require_board(db, scope, board)
    rows = _presence_members(db, scope, board, before, limit, now)
    if not rows:
        return []
    visible, filters = _visible_boards(scope, board)
    params: dict[str, object] = {
        **filters, "names": json.dumps([row["agent"] for row in rows]), "work_limit": _PRESENCE_WORK_CAP + 1,
        "count_limit": _PRESENCE_COUNT_CAP + 1, "now": now,
    }
    claims = _presence_claims(db, visible, params)
    reviews = _presence_reviews(db, visible, params)
    unread = _presence_unread(db, visible, params)
    pickup = _presence_pickup(db, visible, params)
    policy = resolve_board_policy(BoardPolicyContext())
    quiet = policy.quiet_after_seconds
    flagged = _flag_rows(db, scope, board, rows, now, policy.not_listening_after_seconds, activity)
    result = []
    for row in rows:
        name = row["agent"]
        _, status, since, seen, _ = _status(name, row["handle"], row["ended_at"], row["last_seen"], now, quiet, activity)
        current = claims.get(name, [])
        owed = reviews.get(name, [])
        alert = flagged.get(name)
        shown = presence_wake(row, wake, now)
        result.append(PresenceItem(
            name=name, kind=row["kind"], tool_name=row["tool_name"], team=row["team"],
            roles=[role for role in _ROLES if row[role]],
            status=cast(Status, status), status_since=_utc(since), last_seen_at=_utc(seen),
            claims=current[:_PRESENCE_WORK_CAP], claims_more=len(current) > _PRESENCE_WORK_CAP,
            reviews_owed=owed[:_PRESENCE_WORK_CAP], reviews_more=len(owed) > _PRESENCE_WORK_CAP,
            unread=_count(unread[name]), pickup=_count(pickup.get(name, 0)),
            not_listening=None if alert is None else NotListeningItem(
                idle_seconds=alert.idle_seconds, oldest_event=alert.oldest_event, oldest_task=alert.oldest_task,
                oldest_at=cast(datetime, _utc(alert.oldest_at)), reason=alert.reason,
            ),
            wake=shown, wake_limit=_wake_limit(row, shown, wake), helper_of=row["helper_of"], needs_you=None, fix=None,
        ))
    return result


def _flag_rows(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, rows: list[sqlite3.Row], now: float,
    threshold: int, activity: PresenceActivity | None,
) -> dict[str, NotListening]:
    """Flag the page's idle live agents with one membership read and one pending-action read."""
    idle = idle_agents(
        [(r["agent"], r["agent"], r["handle"], (), r["issued_at"]) for r in rows if r["handle"] is not None],
        now, threshold, activity,
    )
    if not idle:
        return {}
    channels: dict[str, list[str]] = {agent.name: [] for agent in idle}
    if board is not None:
        channels = {agent.name: [board] for agent in idle}
    else:
        members = db.execute(
            "SELECT agent, channel FROM team_members WHERE agent IN (SELECT value FROM json_each(?)) ORDER BY agent, channel",
            (json.dumps(sorted(channels)),),
        )
        for member in members:
            channels[member["agent"]].append(member["channel"])
    candidates = [replace(agent, channels=tuple(scoped_channels(scope, channels[agent.name]))) for agent in idle]
    return flag_not_listening(db, [agent for agent in candidates if agent.channels], now, threshold)


def _page[Key: (int, str), Item, Model: BaseModel](
    rows: list[tuple[Key, Item]], limit: int, sign: Callable[[Key], str],
    build: Callable[[list[tuple[Key, Item]], str | None], Model],
) -> Model:
    return fit_page(rows, limit=limit, cursor_for=lambda row: sign(row[0]), build=build)


def _watermarks(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, live_bootstrap: bool,
) -> tuple[int | None, int]:
    if board is None and isinstance(scope, AllBoards):
        number = db.execute("SELECT max(id) FROM events").fetchone()[0]
        return number, number or 0
    query, params = _visible_boards(scope, board)
    result = db.execute(
        "WITH visible AS MATERIALIZED (" + query + ")"  # noqa: S608
        + """
        SELECT EXISTS(SELECT 1 FROM visible) AS board_exists, (
            SELECT max((SELECT max(event_id) FROM event_boards WHERE board=visible.channel))
            FROM visible
        ) AS event_id, CASE WHEN :bootstrap THEN (SELECT max(id) FROM events) END AS raw
        """,
        {**params, "bootstrap": live_bootstrap},
    ).fetchone()
    if board is not None and not result["board_exists"]:
        raise ApiError("not_found")
    return result["event_id"], result["raw"] or 0


def _preview[Item, Model: BaseModel](
    rows: list[tuple[int, Item]], size: int, sign: Callable[[int], str],
    build: Callable[[list[tuple[int, Item]], str | None], Model],
) -> Model:
    cursor = sign(rows[size - 1][0]) if 0 < size < len(rows) else None
    return build(rows[:size], cursor)


_OVERVIEW_PREVIEW_LIMIT = 10


def _overview(db: sqlite3.Connection, context: ApiContext, board: str | None, live_bootstrap: bool) -> Overview:
    visible_event, raw_event = _watermarks(db, context.scope, board, live_bootstrap)
    counts = _counts(db, context.scope, board, context.now)
    pending = _pending_page(db, context.scope, board=board, before=None, limit=_OVERVIEW_PREVIEW_LIMIT + 1)
    pending_rows = [(int(item.event_id[2:]), item) for item in pending]
    task_rows = read_tasks(db, context.scope, board=board, state=None, before=None, limit=_OVERVIEW_PREVIEW_LIMIT + 1, now=context.now)
    event_rows = read_activity(db, context.scope, board=board, limit=_OVERVIEW_PREVIEW_LIMIT + 1, now=context.now)
    _, pending_sign = context.cursors.page(
        scope=context.scope, endpoint="pending", filters={"board": board}, direction="desc", before=None, key_type=int,
    )
    _, tasks_sign = context.cursors.page(
        scope=context.scope, endpoint="tasks", filters={"board": board, "state": None}, direction="desc", before=None, key_type=int,
    )
    _, events_sign = context.cursors.page(
        scope=context.scope, endpoint="activity", filters={"board": board}, direction="desc", before=None, key_type=int,
    )
    sizes = [min(_OVERVIEW_PREVIEW_LIMIT, len(rows)) for rows in (task_rows, event_rows, pending_rows)]
    bootstrap = context.bootstrap.mint(context.scope, raw_event) if live_bootstrap else None

    def build() -> Overview:
        return Overview(
            board=board, generation=context.generation, snapshot_event_id=f"e-{visible_event}" if visible_event else None,
            bootstrap_cursor=bootstrap, counts=TaskCounts.model_validate(counts),
            tasks=_preview(task_rows, sizes[0], tasks_sign, TaskPage.from_rows),
            activity=_preview(event_rows, sizes[1], events_sign, EventPage.from_rows),
            pending=_preview(pending_rows, sizes[2], pending_sign, PendingPage.from_rows),
        )

    response = build()
    while len(response.model_dump_json().encode("utf-8")) > RESPONSE_BYTE_BUDGET:
        choices = [index for index, size in enumerate(sizes) if size > 1]
        if not choices:
            raise ApiError("response_too_large")
        previews = (response.tasks, response.activity, response.pending)
        heaviest = max(choices, key=lambda index: len(previews[index].items[-1].model_dump_json().encode("utf-8")))
        sizes[heaviest] -= 1
        response = build()
    return response
