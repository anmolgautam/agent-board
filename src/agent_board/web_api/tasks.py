"""Public task and event resources."""

from dataclasses import asdict
from datetime import UTC, datetime, time, timedelta
import json
import logging
import re
import sqlite3
from typing import Annotated, Literal, cast, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..errors import NotFound, TooLarge
from ..states import is_closed
from ..store_attachments import MAX_FILES, metadata
from ..store_common import MAX_BRIEF_BYTES, MAX_MESSAGE_BYTES, MAX_PAGE_SIZE, MAX_QUESTION_BYTES, _check_sequence, _check_text, _id_number, _optional_event_id
from ..store_records import CloseBasis, stored_event_type
from ..store_threads import AllBoards, BoardScope, Boards, read_closure
from .context import OwnerContext, reject_query
from .errors import ApiError
from .pagination import BoardFilter, BoardPageQuery, Page, PageQuery, RESPONSE_BYTE_BUDGET, fit_page, visibility_fingerprint
from .scope import board_scope_clause, require_board

TaskState = Literal[
    "ready", "building", "blocked_owner", "in_review", "fixing", "stale",
    "passed_review", "done", "cancelled",
]


TaskGroup = Literal["needs_you", "ready", "in_motion", "stuck", "discussions", "done", "cancelled"]
TaskSort = Literal["updated", "created", "id"]
LaneKey = Literal["needs_you", "stuck", "in_motion", "discussions", "ready", "merged_today"]
_LANE_LIMITS: dict[LaneKey, int] = {
    "needs_you": 5, "stuck": 3, "in_motion": 5, "discussions": 3, "ready": 5, "merged_today": 5,
}


class TaskSummary(BaseModel):
    """A visible task and its latest thread event."""

    id: str
    title: str
    board: str
    state: TaskState
    builder: str | None
    reviewer: str | None
    latest_event_id: str | None
    latest_event_at: datetime | None
    task_group: str | None = None
    merged_commit: str | None = None


class PublicPayload(BaseModel):
    """Only fields declared by the public event payload are accepted."""

    model_config = ConfigDict(extra="forbid")


class TextPayload(PublicPayload):
    """Task brief or discussion text."""

    text: str


class CommitPayload(PublicPayload):
    """Commit submitted for review."""

    commit: str


class VerdictPayload(CommitPayload):
    """Public review outcome and reviewer text."""

    result: Literal["findings", "pass"]
    text: str


class QuestionAskPayload(PublicPayload):
    """Public question and discussion identifier."""

    question_id: str
    question: str


class QuestionAnswerPayload(PublicPayload):
    """Public answer and its question identifier."""

    question_id: str
    answer: str


class DecisionAskPayload(PublicPayload):
    """Public question, recommendation and options for an owner decision."""

    decision_id: str
    question: str
    recommendation: str
    options: list[str]


class DecisionAnswerPayload(PublicPayload):
    """Public owner answer and its decision identifier."""

    decision_id: str
    answer: str


class AssignmentPayload(PublicPayload):
    """Display names assigned to the task's builder and reviewer roles."""

    builder: str | None
    reviewer: str | None


class CancellationPayload(PublicPayload):
    """Public cancellation reason."""

    reason: str


class PullRequestPayload(PublicPayload):
    """Pull request URL and the reviewed head SHA."""

    url: str
    head: str


class ReviewPoolPayload(PublicPayload):
    """The primary reviewer and every member of the task's reviewer pool."""

    reviewer: str
    members: list[str]


class ReviewAcceptPayload(CommitPayload):
    """The lead's acceptance of a review given in a pool member's post."""

    reason: str
    result: Literal["pass"]
    review_post: str
    reviewer: str


class GrantPayload(PublicPayload):
    """One extra owned path granted by the channel lead."""

    path: str


class TeamMemberPayload(PublicPayload):
    """An agent added to or moved onto the task's team for a role."""

    agent: str
    action: Literal["added", "moved"]
    team: str
    role: Literal["builder", "reviewer"]
    from_team: str | None
    released: str | None


class TaskDonePayload(PublicPayload):
    """Merge commit, or null when the lead closed without a merge."""

    merged_commit: str | None


class EventAttachment(BaseModel):
    """Public metadata for a file referenced by a visible task event."""

    model_config = ConfigDict(extra="forbid")
    id: str
    filename: str
    media_type: str
    byte_size: int
    availability: Literal["available", "pruned"]


class EventFields(BaseModel):
    """Public envelope shared by task thread and activity events."""

    id: str
    created_at: datetime
    author: str | None
    board: str
    task_id: str | None
    cause_id: str | None
    task_title: str | None = None
    task_state: TaskState | None = None
    task_group: str | None = None
    attachments: list[EventAttachment] = Field(default_factory=list, max_length=MAX_FILES, exclude_if=lambda items: not items)


class TextEvent(EventFields):
    """A task brief or discussion post."""

    type: Literal["task.create", "post"]
    payload: TextPayload


class ReviewRequestEvent(EventFields):
    """A task review request."""

    type: Literal["review.request"]
    payload: CommitPayload


class VerdictEvent(EventFields):
    """A verdict for a task review request."""

    type: Literal["verdict"]
    payload: VerdictPayload


class QuestionAskEvent(EventFields):
    """A question in a task or board room."""

    type: Literal["question.ask"]
    payload: QuestionAskPayload


class QuestionAnswerEvent(EventFields):
    """An answer in a task or board room."""

    type: Literal["question.answer"]
    payload: QuestionAnswerPayload


class DecisionAskEvent(EventFields):
    """An owner decision request."""

    type: Literal["decision.ask"]
    payload: DecisionAskPayload


class DecisionAnswerEvent(EventFields):
    """An owner decision answer."""

    type: Literal["decision.answer"]
    payload: DecisionAnswerPayload


class TaskAssignEvent(EventFields):
    """A change to the task's assigned roles."""

    type: Literal["task.assign"]
    payload: AssignmentPayload


class TaskCancelEvent(EventFields):
    """A task cancellation."""

    type: Literal["task.cancel"]
    payload: CancellationPayload


class PullRequestOpenedEvent(EventFields):
    """A pull request recorded for a passing review."""

    type: Literal["pr.opened"]
    payload: PullRequestPayload


class ReviewPoolEvent(EventFields):
    """A reviewer pool named for the task."""

    type: Literal["review.pool"]
    payload: ReviewPoolPayload


class ReviewAcceptEvent(EventFields):
    """A review request settled by the lead's acceptance."""

    type: Literal["review.accept"]
    payload: ReviewAcceptPayload


class TaskGrantEvent(EventFields):
    """An owned path granted by the channel lead."""

    type: Literal["task.grant"]
    payload: GrantPayload


class TeamMemberEvent(EventFields):
    """A team membership change made by an assignment."""

    type: Literal["team.member"]
    payload: TeamMemberPayload


class TaskDoneEvent(EventFields):
    """A completed task."""

    type: Literal["task.done"]
    payload: TaskDonePayload


SystemKind = Literal[
    "claim", "claim.lost", "claim.reclaimed", "coordinator.replaced", "lead.replaced",
    "pickup", "pickup.nudge", "state.stale", "takeover", "team.replaced", "unknown",
]


class SystemEvent(EventFields):
    """Other event types carry an empty public payload."""

    type: SystemKind
    payload: PublicPayload


type EventItem = Annotated[
    TextEvent | ReviewRequestEvent | VerdictEvent | QuestionAskEvent | QuestionAnswerEvent
    | DecisionAskEvent | DecisionAnswerEvent | TaskAssignEvent | TaskCancelEvent | PullRequestOpenedEvent | TaskDoneEvent
    | ReviewPoolEvent | ReviewAcceptEvent | TaskGrantEvent | TeamMemberEvent | SystemEvent,
    Field(discriminator="type"),
]


class OpenDecision(DecisionAskPayload):
    """An unresolved owner decision and its thread event."""

    event_id: str


class TaskDetail(TaskSummary):
    """Current public handoff fields and the task brief."""

    brief: str
    coordinator: str | None
    next_to_act: str | None
    review_request_id: str | None
    close_basis: CloseBasis | None
    signoff_recorded_by: str | None
    current_verdict: VerdictEvent | None
    open_findings: list[VerdictEvent]
    open_decisions: list[OpenDecision]


class TaskPage(Page[TaskSummary]):
    """A descending page of visible tasks."""

    group_counts: dict[str, int] | None = Field(default=None, exclude_if=lambda counts: counts is None)


class EventPage(Page[EventItem]):
    """A full-item page of visible public events."""


class TaskQuery(BoardPageQuery):
    """Task filters and page parameters."""

    state: TaskState | None = None
    q: str | None = Field(default=None, max_length=256)
    group: TaskGroup | None = None
    sort: TaskSort | None = None


class LaneQuery(BaseModel):
    """Bounded workspace previews in the viewer's local day."""

    model_config = ConfigDict(extra="forbid")
    board: BoardFilter | None = None
    tz: str | None = Field(default=None, max_length=128)


class LaneGroup(BaseModel):
    """One task group, with its total and short preview."""

    key: LaneKey
    count: int
    preview: list[TaskSummary]


class LaneView(BaseModel):
    """The ordered sidebar groups from one read snapshot."""

    groups: list[LaneGroup]


router = APIRouter()
# The T prefix and up to 19 decimal digits for a positive SQLite integer key.
TaskId = Annotated[str, Path(max_length=20)]


@router.get("/tasks", operation_id="listTasks")
async def list_tasks(context: OwnerContext, query: Annotated[TaskQuery, Query()]) -> TaskPage:
    """Return visible tasks, using ID order for calls with no new options."""
    if query.state is not None and query.group is not None:
        raise ApiError("invalid_input")
    if query.q is not None or query.group is not None or query.sort is not None:
        return await _catalog_page(context, query)
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="tasks", filters={"board": query.board, "state": query.state},
        direction="desc", before=query.before, key_type=int,
    )

    def project(db: sqlite3.Connection) -> list[tuple[int, TaskSummary]]:
        require_board(db, context.scope, query.board)
        return read_tasks(db, context.scope, board=query.board, state=query.state, before=key, limit=query.limit + 1, now=context.now)

    rows = await context.read(project)
    return fit_page(rows, limit=query.limit, cursor_for=lambda item: sign(item[0]), build=TaskPage.from_rows)


@router.get("/lane", operation_id="getLane")
async def get_lane(context: OwnerContext, query: Annotated[LaneQuery, Query()]) -> LaneView:
    """Return prioritized lane counts and previews, including today's recorded merges."""
    try:
        zone = UTC if query.tz is None else ZoneInfo(query.tz)
    except (ValueError, ZoneInfoNotFoundError):
        raise ApiError("invalid_input") from None
    day = datetime.combine(datetime.fromtimestamp(context.now, zone).date(), time.min, zone)
    next_day = day + timedelta(days=1)

    def project(db: sqlite3.Connection) -> LaneView:
        require_board(db, context.scope, query.board)
        return read_lane(db, context.scope, query.board, context.now, day.timestamp(), next_day.timestamp())

    result = await context.read(project)
    if len(result.model_dump_json().encode("utf-8")) > RESPONSE_BYTE_BUDGET:
        raise ApiError("response_too_large")
    return result


@router.get("/tasks/{task_id}", operation_id="getTask", dependencies=[Depends(reject_query)])
async def get_task(context: OwnerContext, task_id: TaskId) -> TaskDetail:
    """Return the visible task's current public handoff."""
    result = await context.read(lambda db: read_task_detail(db, context.scope, task_id, now=context.now))
    if len(result.model_dump_json().encode("utf-8")) > RESPONSE_BYTE_BUDGET:
        raise ApiError("response_too_large")
    return result


@router.get("/tasks/{task_id}/events", operation_id="listTaskEvents")
async def list_task_events(
    context: OwnerContext, task_id: TaskId, query: Annotated[PageQuery, Query()],
) -> EventPage:
    """Select newest event IDs before the cursor and return this page oldest first."""
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="task_events", filters={"task_id": task_id},
        direction="desc", before=query.before, key_type=int,
    )
    rows = await context.read(lambda db: read_task_events(db, context.scope, task_id, before=key, limit=query.limit + 1))
    return fit_page(
        rows, limit=query.limit, cursor_for=lambda item: sign(item[0]),
        build=lambda items, cursor: EventPage(items=[item for _, item in reversed(items)], next_cursor=cursor),
    )


@router.get("/activity", operation_id="listActivity")
async def list_activity(context: OwnerContext, query: Annotated[BoardPageQuery, Query()]) -> EventPage:
    """Return visible activity in descending event ID order."""
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="activity", filters={"board": query.board},
        direction="desc", before=query.before, key_type=int,
    )

    def project(db: sqlite3.Connection) -> list[tuple[int, EventItem]]:
        require_board(db, context.scope, query.board)
        return read_activity(db, context.scope, board=query.board, before=key, limit=query.limit + 1, now=context.now)

    rows = await context.read(project)
    return fit_page(rows, limit=query.limit, cursor_for=lambda item: sign(item[0]), build=EventPage.from_rows)


_EVENT_MODELS: dict[str, type[EventItem]] = {
    "task.create": TextEvent,
    "post": TextEvent,
    "review.request": ReviewRequestEvent,
    "verdict": VerdictEvent,
    "question.ask": QuestionAskEvent,
    "question.answer": QuestionAnswerEvent,
    "decision.ask": DecisionAskEvent,
    "decision.answer": DecisionAnswerEvent,
    "task.assign": TaskAssignEvent,
    "task.cancel": TaskCancelEvent,
    "pr.opened": PullRequestOpenedEvent,
    "task.done": TaskDoneEvent,
    "review.pool": ReviewPoolEvent,
    "review.accept": ReviewAcceptEvent,
    "task.grant": TaskGrantEvent,
    "team.member": TeamMemberEvent,
}
_PUBLIC_EVENT_TYPES = {stored_event_type(name): name for name in ("state.stale", "takeover")}
_SqlValue = str | int | float


def _payload_projection() -> str:
    variants = []
    for name, event in _EVENT_MODELS.items():
        payload = cast(type[PublicPayload], event.model_fields["payload"].annotation)
        fields = ", ".join(f"'{key}', json_extract(e.data, '$.{key}')" for key in payload.model_fields)
        variants.append(f"WHEN '{name}' THEN json_object({fields})")
    return "CASE WHEN json_valid(e.data) THEN CASE e.type " + " ".join(variants) + " ELSE '{}' END ELSE '{}' END"


_EVENT_COLUMNS = f"""
    e.id, e.thread_id, e.type, e.created_at, e.author, c.id AS cause,
    {_payload_projection()} AS payload
"""
_TASK_STATE = """
    CASE WHEN t.state IN ('building', 'fixing') AND cl.lease_until <= ?
         THEN 'stale' ELSE t.state END
"""
_TASK_COLUMNS = f"""
    t.id, t.channel, t.builder, t.reviewer, t.task_group, t.merged_commit, {_TASK_STATE} AS visible_state
"""
_BRIEF_TEXT = """
    COALESCE((SELECT CASE WHEN json_valid(data) THEN
         CASE WHEN json_type(data, '$.text') = 'text' THEN json_extract(data, '$.text') END
     END FROM events WHERE thread_id=t.id AND type='task.create' ORDER BY id LIMIT 1), '')
"""
_TASK_BRIEF = f"""
    {_BRIEF_TEXT} AS brief, latest_event.id AS latest, latest_event.created_at AS latest_at
"""
_LATEST_JOIN = """LEFT JOIN events latest_event ON latest_event.id=(
    SELECT id FROM events WHERE thread_id=t.id ORDER BY id DESC LIMIT 1
)"""
_CLAIM_JOIN = "LEFT JOIN claims AS cl ON cl.task_id=t.id AND cl.superseded=0"


def _key_clause(column: str, before: int | None) -> tuple[str, tuple[int, ...]]:
    return (f"{column}<?", (before,)) if before is not None else ("1", ())


def _check_public_text(*text: str, limit: int = MAX_MESSAGE_BYTES) -> None:
    try:
        _check_text(*text, limit=limit)
    except TooLarge:
        raise ApiError("response_too_large") from None


def _check_decision(payload: DecisionAskPayload) -> None:
    try:
        _check_sequence(payload.options)
    except TooLarge:
        raise ApiError("response_too_large") from None
    _check_public_text(payload.question, payload.recommendation, *payload.options)


def _first_line(brief: str) -> str:
    lines = brief.splitlines()
    return lines[0] if lines else ""


def _title(brief: str) -> str:
    _check_public_text(brief, limit=MAX_BRIEF_BYTES)
    return _first_line(brief)


def _task_fields(row: sqlite3.Row) -> TaskSummary:
    return TaskSummary(
        id=f"T{row['id']}", title=_title(row["brief"]), board=row["channel"], state=row["visible_state"],
        builder=row["builder"], reviewer=row["reviewer"], latest_event_id=_optional_event_id(row["latest"]),
        latest_event_at=datetime.fromtimestamp(row["latest_at"], UTC) if row["latest_at"] is not None else None,
        task_group=row["task_group"], merged_commit=row["merged_commit"],
    )


def _event_fields(row: sqlite3.Row, *, board: str, task: bool) -> EventItem:
    kind: str = row["type"]
    model = _EVENT_MODELS.get(kind, SystemEvent)
    public_kind = _PUBLIC_EVENT_TYPES.get(kind, kind)
    if model is SystemEvent and public_kind not in get_args(SystemKind):
        public_kind = "unknown"
    fields = {
        "id": f"e-{row['id']}", "type": public_kind,
        "created_at": datetime.fromtimestamp(row["created_at"], UTC), "author": row["author"], "board": board,
        "task_id": f"T{row['thread_id']}" if task else None,
        "cause_id": _optional_event_id(row["cause"]), "payload": json.loads(row["payload"]),
    }
    try:
        item = model.model_validate(fields)
    except ValidationError as error:
        issues = error.errors(include_input=False, include_context=False, include_url=False)
        if any(issue["loc"][:1] != ("payload",) for issue in issues):
            raise
        logging.getLogger(__name__).warning("event_payload_invalid event_id=e-%d type=%s", row["id"], public_kind)
        return SystemEvent.model_validate({**fields, "type": "unknown", "payload": {}})
    payload = item.payload
    if isinstance(payload, TextPayload):
        _check_public_text(payload.text, limit=MAX_BRIEF_BYTES if kind == "task.create" else MAX_MESSAGE_BYTES)
    elif isinstance(payload, DecisionAskPayload):
        _check_decision(payload)
    elif isinstance(payload, QuestionAskPayload):
        _check_public_text(payload.question, limit=MAX_QUESTION_BYTES)
    elif isinstance(payload, (QuestionAnswerPayload, DecisionAnswerPayload)):
        _check_public_text(payload.answer, limit=MAX_QUESTION_BYTES)
    elif isinstance(payload, VerdictPayload):
        _check_public_text(payload.text)
    elif isinstance(payload, (CancellationPayload, ReviewAcceptPayload)) and len(payload.reason) > 500:
        raise ApiError("response_too_large")
    return item


def _task_keys(
    scope: BoardScope, board: str | None, state: TaskState | None,
    before: int | None, limit: int, now: float,
) -> tuple[str, tuple[_SqlValue, ...]]:
    visible, scope_params = board_scope_clause(scope, "t.channel", board)
    before_key, key_params = _key_clause("t.id", before)
    predicate = f"{visible} AND {before_key}"
    base_params: tuple[_SqlValue, ...] = (*scope_params, *key_params)
    params = base_params
    live_only = state in ("building", "fixing")
    join = _CLAIM_JOIN if live_only else ""
    sql = f"SELECT t.id AS id FROM tasks AS t {join} WHERE {predicate}"  # noqa: S608 - Trusted fragments with bound values.
    if state is not None:
        sql += " AND t.state=?"
        params += (state,)
    if live_only:
        sql += " AND (cl.lease_until IS NULL OR cl.lease_until > ?)"
        params += (now,)
    elif state == "stale":
        # Stored stale tasks and expired current claims on active tasks are disjoint.
        sql += f"""
            UNION ALL
            SELECT t.id AS id FROM claims AS cl
            CROSS JOIN tasks AS t ON t.id=cl.task_id
            WHERE cl.superseded=0 AND cl.lease_until<=? AND t.state IN ('building','fixing')
              AND {predicate}
        """  # noqa: S608 - Trusted fragments with bound values.
        params += (now, *base_params)
    return sql + " ORDER BY id DESC LIMIT ?", (*params, limit)


def read_tasks(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None = None, state: TaskState | None = None,
    before: int | None = None, limit: int, now: float,
) -> list[tuple[int, TaskSummary]]:
    """Return bounded descending task keys and display fields in an authorized snapshot."""
    keys, params = _task_keys(scope, board, state, before, limit, now)
    rows = db.execute(
        f"""
        WITH newest AS MATERIALIZED ({keys})
        SELECT {_TASK_COLUMNS}, {_TASK_BRIEF}
        FROM newest CROSS JOIN tasks AS t ON t.id=newest.id
        {_CLAIM_JOIN} {_LATEST_JOIN}
        ORDER BY t.id DESC
        """,  # noqa: S608 - Query fragments use trusted SQL aliases and bound input values.
        (*params, now),
    )
    return [(row["id"], _task_fields(row)) for row in rows]


# These trusted predicates apply to the scoped catalog's projected columns.
_GROUP_WHERE: dict[TaskGroup, str] = {
    "needs_you": "lane='needs_you'",
    "ready": "lane='ready'",
    "in_motion": "lane='in_motion'",
    "stuck": "lane='stuck'",
    "discussions": "task_group='discussion'",
    "done": "visible_state='done'",
    "cancelled": "visible_state='cancelled'",
}
_SORT_VALUES: dict[TaskSort, str] = {
    "updated": "COALESCE(CAST(latest_at * 1000000 AS INTEGER), -9223372036854775808)",
    "created": "COALESCE(CAST(created_at * 1000000 AS INTEGER), -9223372036854775808)",
    "id": "id",
}
_CATALOG_BRIEF = """
    COALESCE((SELECT CASE WHEN json_valid(data) THEN
         CASE WHEN json_type(data, '$.text') = 'text' THEN json_extract(data, '$.text') END
     END FROM events WHERE id=creation), '')
"""
_HEX_SEARCH = re.compile(r"[0-9a-f]+", re.ASCII)
_TASK_SEARCH = re.compile(r"t[1-9][0-9]*", re.ASCII)
_OPEN_DECISION = """
    t.state NOT IN ('done', 'cancelled') AND EXISTS (
        SELECT 1 FROM decisions AS d
        WHERE d.task_id=t.id AND d.answer_event_id IS NULL AND d.ask_event_id IS NOT NULL
    )
"""
_MERGE_TIME = """
    CASE WHEN t.state='done' AND t.merged_commit IS NOT NULL
         THEN (SELECT created_at FROM events WHERE thread_id=t.id AND type='task.done'
               AND CASE WHEN json_valid(data) THEN json_type(data, '$.merged_commit')='text' END
               ORDER BY id DESC LIMIT 1)
    END
"""


def _catalog(scope: BoardScope, board: str | None, now: float) -> tuple[str, tuple[_SqlValue, ...]]:
    visible, params = board_scope_clause(scope, "t.channel", board)
    sql = f"""
        WITH inventory AS MATERIALIZED (
            SELECT {_TASK_COLUMNS}, t.review_commit, latest_event.id AS latest, latest_event.created_at AS latest_at,
                   created_event.id AS creation, created_event.author AS creator, created_event.created_at,
                   {_OPEN_DECISION} AS owner_next, {_MERGE_TIME} AS merged_at
            FROM tasks AS t
            {_CLAIM_JOIN} {_LATEST_JOIN}
            LEFT JOIN events AS created_event ON created_event.id=(
                SELECT id FROM events WHERE thread_id=t.id AND type='task.create' ORDER BY id LIMIT 1
            )
            WHERE {visible}
        ), catalog AS (
            SELECT *, CASE
                WHEN owner_next THEN 'needs_you'
                WHEN visible_state='stale' THEN 'stuck'
                WHEN visible_state NOT IN ('done','cancelled') AND task_group='discussion' THEN 'discussions'
                WHEN visible_state IN ('building','fixing','in_review','passed_review','blocked_owner') THEN 'in_motion'
                WHEN visible_state='ready' THEN 'ready'
            END AS lane
            FROM inventory
        )
    """  # noqa: S608 - Trusted projections and scoped bind placeholders.
    return sql, (now, *params)


def _normal_search(text: str) -> str:
    return " ".join(text.casefold().split())


def _title_matches(brief: str, query: str) -> bool:
    title = _first_line(brief)
    return query in _normal_search(title.lstrip("# "))


def _search_clause(q: str) -> tuple[str, tuple[_SqlValue, ...]]:
    if not q:
        return "1", ()
    if _TASK_SEARCH.fullmatch(q):
        return "('t' || id)=?", (q,)
    if _HEX_SEARCH.fullmatch(q) and len(q) < 7:
        return f"ab_title_matches({_CATALOG_BRIEF}, ?)", (q,)
    search = (
        f"ab_title_matches({_CATALOG_BRIEF}, ?) OR instr(lower(creator), ?) > 0 "
        "OR instr(lower(builder), ?) > 0 OR instr(lower(reviewer), ?) > 0"
    )
    if _HEX_SEARCH.fullmatch(q):
        return search + " OR instr(lower(review_commit), ?) = 1 OR instr(lower(merged_commit), ?) = 1", (q,) * 6
    return search, (q,) * 4


def _read_catalog(
    db: sqlite3.Connection, scope: BoardScope, query: TaskQuery, *, now: float, normalized: str,
    before: tuple[int, int] | None,
) -> tuple[list[tuple[tuple[int, int], TaskSummary]], dict[str, int]]:
    sql, params = _catalog(scope, query.board, now)
    db.create_function("ab_title_matches", 2, _title_matches, deterministic=True)
    search, q_params = _search_clause(normalized)
    matching = sql + f", matching AS (SELECT * FROM catalog WHERE {search})"  # noqa: S608 - Fixed search predicates.
    counts_sql = ", ".join(f"COUNT(*) FILTER (WHERE {where}) AS {key}" for key, where in _GROUP_WHERE.items())
    counts = db.execute(
        f'{matching} SELECT COUNT(*) AS "all", {counts_sql} FROM matching',  # noqa: S608 - Trusted group predicates.
        (*params, *q_params),
    ).fetchone()
    group = _GROUP_WHERE[query.group] if query.group is not None else "1"
    state = "AND visible_state=?" if query.state is not None else ""
    state_params: tuple[str, ...] = (query.state,) if query.state is not None else ()
    sort_value = _SORT_VALUES[query.sort or "id"]
    cursor = "WHERE (sort_value, id) < (?, ?)" if before is not None else ""
    rows = db.execute(
        f"""
        {matching}, sorted AS (
            SELECT *, {sort_value} AS sort_value
            FROM matching WHERE {group} {state}
        ), selected AS MATERIALIZED (
            SELECT * FROM sorted {cursor} ORDER BY sort_value DESC, id DESC LIMIT ?
        )
        SELECT selected.*, {_CATALOG_BRIEF} AS brief FROM selected ORDER BY sort_value DESC, id DESC
        """,  # noqa: S608 - Query fragments are fixed and values are bound.
        (*params, *q_params, *state_params, *(before or ()), query.limit + 1),
    )
    return [((row["sort_value"], row["id"]), _task_fields(row)) for row in rows], dict(counts)


async def _catalog_page(context: OwnerContext, query: TaskQuery) -> TaskPage:
    normalized = _normal_search(query.q or "")
    signature = {
        "board": query.board, "state": query.state, "q": normalized, "group": query.group, "sort": query.sort or "id",
    }
    visibility = visibility_fingerprint(context.scope)
    before = None
    if query.before is not None:
        key = context.cursors.decode(
            query.before, endpoint="tasks", filters=signature, direction="desc", visibility=visibility,
        )
        if len(key) != 2 or not isinstance(key[0], int) or not isinstance(key[1], int) or not 0 < key[1] < 2**63:
            raise ApiError("invalid_cursor")
        before = (key[0], key[1])

    def project(db: sqlite3.Connection) -> tuple[list[tuple[tuple[int, int], TaskSummary]], dict[str, int]]:
        require_board(db, context.scope, query.board)
        return _read_catalog(db, context.scope, query, now=context.now, normalized=normalized, before=before)

    rows, counts = await context.read(project)
    return fit_page(
        rows, limit=query.limit, cursor_for=lambda item: context.cursors.encode(
            endpoint="tasks", filters=signature, direction="desc", visibility=visibility, key=item[0],
        ),
        build=lambda items, cursor: TaskPage(items=[row for _, row in items], next_cursor=cursor, group_counts=counts),
    )


def read_lane(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float, day_start: float, day_end: float,
) -> LaneView:
    """Rank up to the configured number of rows in each lane from a single snapshot."""
    sql, params = _catalog(scope, board, now)
    limits = ", ".join("(?, ?)" for _ in _LANE_LIMITS)
    limit_params = tuple(value for pair in _LANE_LIMITS.items() for value in pair)
    rows = db.execute(
        f"""
        {sql}, lanes AS (
            SELECT *, CASE WHEN merged_at >= ? AND merged_at < ? THEN 'merged_today' ELSE lane END AS lane_key
            FROM catalog
        ), ranked AS (
            SELECT *, COUNT(*) OVER (PARTITION BY lane_key) AS lane_count,
                   ROW_NUMBER() OVER (PARTITION BY lane_key ORDER BY latest_at DESC, id DESC) AS rank
            FROM lanes WHERE lane_key IS NOT NULL
        ), limits(lane_key, cap) AS (VALUES {limits})
        SELECT ranked.*, {_CATALOG_BRIEF} AS brief
        FROM ranked JOIN limits USING (lane_key) WHERE rank <= cap ORDER BY lane_key, rank
        """,  # noqa: S608 - Trusted projections and bound values.
        (*params, day_start, day_end, *limit_params),
    )
    groups = {key: LaneGroup(key=key, count=0, preview=[]) for key in _LANE_LIMITS}
    for row in rows:
        group = groups[row["lane_key"]]
        group.count = row["lane_count"]
        group.preview.append(_task_fields(row))
    return LaneView(groups=list(groups.values()))


def _lookup_task_board(db: sqlite3.Connection, scope: BoardScope, task: int) -> str:
    visible, params = board_scope_clause(scope, "channel")
    row = db.execute(
        f"SELECT channel FROM tasks WHERE id=? AND {visible}",  # noqa: S608 - Trusted predicate.
        (task, *params),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown task")
    channel: str = row["channel"]
    return channel


def read_task_detail(
    db: sqlite3.Connection, scope: BoardScope, task_id: str, *, now: float,
) -> TaskDetail:
    """Return a visible task's public handoff without changing expired claims."""
    task = _id_number(task_id, "T")
    visible, params = board_scope_clause(scope, "t.channel")
    row = db.execute(
        f"""
        SELECT {_TASK_COLUMNS}, {_TASK_BRIEF}, channels.lead AS coordinator, req.id AS request
        FROM tasks AS t {_CLAIM_JOIN} {_LATEST_JOIN} JOIN channels ON channels.channel=t.channel
        LEFT JOIN events AS req ON req.id=t.review_request_id AND req.thread_id=t.id AND req.type='review.request'
        WHERE t.id=? AND {visible}
        """,  # noqa: S608 - Query fragments use only trusted aliases and bound inputs.
        (now, task, *params),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown task")
    summary = _task_fields(row)
    verdict = _read_verdict(db, summary.board, task, row["request"])
    findings = [verdict] if verdict is not None and verdict.payload.result == "findings" and not is_closed(summary.state) else []
    decisions = _read_decisions(db, task) if summary.state != "cancelled" else []
    coordinator: str | None = row["coordinator"]
    next_to_act = {
        "ready": summary.builder, "building": summary.builder, "fixing": summary.builder,
        "blocked_owner": coordinator, "in_review": summary.reviewer, "passed_review": coordinator,
    }.get(summary.state)
    basis, recorder = read_closure(db, task, summary.state, row["merged_commit"])
    return TaskDetail(
        **summary.model_dump(), brief=row["brief"], coordinator=coordinator, next_to_act=next_to_act,
        review_request_id=_optional_event_id(row["request"]), current_verdict=verdict,
        open_findings=findings, open_decisions=decisions,
        close_basis=basis, signoff_recorded_by=recorder,
    )


def _read_verdict(db: sqlite3.Connection, board: str, task: int, request: int | None) -> VerdictEvent | None:
    if request is None:
        return None
    row = db.execute(
        f"""
        SELECT {_EVENT_COLUMNS}
        FROM verdicts AS v JOIN events AS e ON e.id=v.event_id AND e.thread_id=? AND e.type='verdict'
        LEFT JOIN events AS c ON c.id=e.cause AND c.thread_id=e.thread_id
        WHERE v.request_id=?
        """,  # noqa: S608 - Public column projection is built from declared models.
        (task, request),
    ).fetchone()
    if row is None:
        return None
    projected = _event_fields(row, board=board, task=True)
    _attach_metadata(db, [(row["id"], projected)])
    return projected if isinstance(projected, VerdictEvent) else None


def _read_decisions(db: sqlite3.Connection, task: int) -> list[OpenDecision]:
    row = db.execute(
        """
        SELECT d.id, d.ask_event_id, d.question, d.recommendation, d.options
        FROM decisions AS d JOIN events AS e ON e.id=d.ask_event_id AND e.thread_id=d.task_id
        WHERE d.task_id=? AND d.answer_event_id IS NULL
        """, (task,),
    ).fetchone()
    if row is None:
        return []
    decision = OpenDecision(
        event_id=f"e-{row['ask_event_id']}", decision_id=f"D-{row['id']}",
        question=row["question"], recommendation=row["recommendation"], options=json.loads(row["options"]),
    )
    _check_decision(decision)
    return [decision]


def read_task_events(
    db: sqlite3.Connection, scope: BoardScope, task_id: str, *, before: int | None = None, limit: int,
) -> list[tuple[int, EventItem]]:
    """Read a task's indexed event window in descending scan order."""
    task = _id_number(task_id, "T")
    board = _lookup_task_board(db, scope, task)
    before_key, key_params = _key_clause("e.id", before)
    rows = db.execute(
        f"""
        SELECT {_EVENT_COLUMNS} FROM events AS e
        LEFT JOIN events AS c ON c.id=e.cause AND c.thread_id=e.thread_id
        WHERE e.thread_id=? AND {before_key}
        ORDER BY e.id DESC LIMIT ?
        """,  # noqa: S608 - Public columns and key predicate use trusted SQL fragments.
        (task, *key_params, limit),
    )
    events = [(row["id"], _event_fields(row, board=board, task=True)) for row in rows]
    _attach_metadata(db, events)
    return events


def _activity_keys(
    scope: BoardScope, board: str | None, before: int | None, limit: int,
) -> tuple[str, tuple[_SqlValue, ...]]:
    if isinstance(scope, AllBoards) and board is None:
        before_key, params = _key_clause("id", before)
        return (
            f"SELECT id FROM events WHERE {before_key} ORDER BY id DESC LIMIT ?",  # noqa: S608 - Bound key.
            (*params, limit),
        )
    if board is not None or (isinstance(scope, Boards) and len(scope.channels) <= 1):
        visible, visible_params = board_scope_clause(scope, "board", board)
        before_key, params = _key_clause("event_id", before)
        return (
            f"SELECT event_id AS id FROM event_boards WHERE {visible} AND {before_key} ORDER BY event_id DESC LIMIT ?",  # noqa: S608 - Bound keys.
            (*visible_params, *params, limit),
        )
    if not isinstance(scope, Boards):
        raise RuntimeError("Activity requires an authorized scope")
    before_key, params = _key_clause("event_id", before)
    # An indexed top N from each board contains the exact top N across all
    # visible boards. Resolve only their bounded global result to event rows.
    return (
        f"""
        SELECT CAST(candidate.value AS INTEGER) AS id FROM json_each(?) AS allowed
        CROSS JOIN json_each((
            SELECT json_group_array(event_id) FROM (
                SELECT event_id FROM event_boards
                WHERE board=allowed.value AND {before_key} ORDER BY event_id DESC LIMIT ?
            )
        )) AS candidate
        ORDER BY id DESC LIMIT ?
        """,  # noqa: S608 - Bound key and authorized board set.
        (json.dumps(sorted(scope.channels)), *params, limit, limit),
    )


def read_activity(
    db: sqlite3.Connection, scope: BoardScope, *, board: str | None = None,
    before: int | None = None, limit: int, now: float = 0,
) -> list[tuple[int, EventItem]]:
    """Read a bounded event-ID page with available task context."""
    keys_sql, params = _activity_keys(scope, board, before, limit)
    visible, scope_params = board_scope_clause(scope, "th.channel", board)
    rows = db.execute(
        f"""
        WITH newest AS MATERIALIZED ({keys_sql})
        SELECT {_EVENT_COLUMNS}, th.channel, th.kind, t.task_group,
               {_TASK_STATE} AS visible_state, {_BRIEF_TEXT} AS brief
        FROM newest CROSS JOIN events AS e ON e.id=newest.id
        JOIN threads AS th ON th.id=e.thread_id
        LEFT JOIN tasks AS t ON t.id=th.id AND th.kind='task'
        {_CLAIM_JOIN}
        LEFT JOIN events AS c ON c.id=e.cause AND c.thread_id=e.thread_id
        WHERE {visible}
        ORDER BY e.id DESC
        """,  # noqa: S608 - Keys, trusted columns and visibility predicate bind request inputs.
        (*params, now, *scope_params),
    )
    events = []
    for row in rows:
        event = _event_fields(row, board=row["channel"], task=row["kind"] == "task")
        if row["visible_state"] is not None:
            event.task_title = _title(row["brief"])
            event.task_state = row["visible_state"]
            event.task_group = row["task_group"]
        events.append((row["id"], event))
    _attach_metadata(db, events)
    return events


def _attach_metadata(db: sqlite3.Connection, events: list[tuple[int, EventItem]]) -> None:
    refs = {key: item for key, item in events if item.task_id is not None}
    keys = list(refs)
    for start in range(0, len(keys), MAX_PAGE_SIZE):
        for key, files in metadata(db, keys[start:start + MAX_PAGE_SIZE]).items():
            refs[key].attachments = [EventAttachment.model_validate(asdict(file)) for file in files]
