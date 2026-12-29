"""Bounded catalog and lane reads for the owner workspace."""

from datetime import UTC, datetime, time, timedelta
import re
import sqlite3
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from ..health import read_health, together
from ..health_read import DETACHED, WakeRuntime
from ..store_common import _id_number
from ..store_presence import PresenceActivity
from ..store_threads import BoardScope
from .context import OwnerContext
from .errors import ApiError
from .needs_you import ITEM_LIMIT, NeedsYou, build_needs_you
from .pagination import BoardFilter, BoardPageQuery, RESPONSE_BYTE_BUDGET, fit_page, visibility_fingerprint
from .scope import board_scope_clause, require_board
from .task_commits import read_commits
from .tasks import (
    TaskPage,
    TaskState,
    TaskSummary,
    _CLAIM_JOIN,
    _LATEST_JOIN,
    _SqlValue,
    _TASK_COLUMNS,
    _first_line,
    _task_fields,
    attach_activity,
    read_tasks,
)
from .titles import shown_title

TaskGroup = Literal[
    "needs_you", "ready", "in_motion", "stuck", "discussions", "backlog", "done", "cancelled",
    "open", "closed", "open_discussions",
]
TaskSort = Literal["updated", "created", "id"]
LaneKey = Literal["needs_you", "stuck", "in_motion", "discussions", "ready", "merged_today"]
_LANE_LIMITS: dict[LaneKey, int] = {
    "needs_you": 5, "stuck": 3, "in_motion": 5, "discussions": 3, "ready": 5, "merged_today": 5,
}
# The two kinds of owner tasks are ranked apart, so a long run of one never hides the other.
_ROW_LIMITS: dict[str, int] = {"decide": ITEM_LIMIT, "merge": ITEM_LIMIT} | {
    key: limit for key, limit in _LANE_LIMITS.items() if key != "needs_you"
}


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
    needs_you: NeedsYou


router = APIRouter()


def _with_commits[Key](db: sqlite3.Connection, rows: list[tuple[Key, TaskSummary]]) -> list[tuple[Key, TaskSummary]]:
    """Fill in the commit of each row of one page with a single read."""
    found = read_commits(db, [_id_number(task.id, "T") for _, task in rows])
    for _, task in rows:
        task.commit = found.get(_id_number(task.id, "T"))
    return rows


@router.get("/tasks", operation_id="listTasks")
async def list_tasks(context: OwnerContext, query: Annotated[TaskQuery, Query()]) -> TaskPage:
    """Return visible tasks, using ID order for calls with no new options."""
    if query.state is not None and query.group is not None:
        raise ApiError("invalid_input")
    if query.q is not None or query.group is not None or query.sort is not None:
        return await catalog_page(context, query)
    key, sign = context.cursors.page(
        scope=context.scope, endpoint="tasks", filters={"board": query.board, "state": query.state},
        direction="desc", before=query.before, key_type=int,
    )

    def project(db: sqlite3.Connection) -> list[tuple[int, TaskSummary]]:
        require_board(db, context.scope, query.board)
        return _with_commits(db, read_tasks(
            db, context.scope, board=query.board, state=query.state, before=key, limit=query.limit + 1, now=context.now,
        ))

    rows = await context.read(project)
    return fit_page(rows, limit=query.limit, cursor_for=lambda item: sign(item[0]), build=TaskPage.from_rows)


@router.get("/lane", operation_id="getLane")
async def get_lane(context: OwnerContext, query: Annotated[LaneQuery, Query()]) -> LaneView:
    """Return prioritized lane counts and previews, including today's recorded merges."""
    try:
        zone = UTC if query.tz in (None, "UTC") else ZoneInfo(query.tz)
    except (ValueError, ZoneInfoNotFoundError):
        raise ApiError("invalid_input") from None
    day = datetime.combine(datetime.fromtimestamp(context.now, zone).date(), time.min, zone)
    next_day = day + timedelta(days=1)

    def project(db: sqlite3.Connection) -> LaneView:
        require_board(db, context.scope, query.board)
        return read_lane(
            db, context.scope, query.board, context.now, day.timestamp(), next_day.timestamp(),
            activity=context.activity(), wake=context.wake_runtime(),
        )

    result = await context.read(project)
    if len(result.model_dump_json().encode("utf-8")) > RESPONSE_BYTE_BUDGET:
        raise ApiError("response_too_large")
    return result


# These trusted predicates apply to the scoped catalog's projected columns.
_OPEN = "visible_state NOT IN ('backlog','done','cancelled')"
_GROUP_WHERE: dict[TaskGroup, str] = {
    "needs_you": "lane='needs_you'",
    "ready": "lane='ready'",
    "backlog": "visible_state='backlog'",
    "in_motion": "lane='in_motion'",
    "stuck": "lane='stuck'",
    "discussions": "task_group='discussion' AND visible_state!='backlog'",
    "done": "visible_state='done'",
    "cancelled": "visible_state='cancelled'",
    "open": _OPEN,
    "closed": "visible_state IN ('done','cancelled')",
    "open_discussions": _OPEN + " AND task_group='discussion'",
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
                   {_MERGE_TIME} AS merged_at
            FROM tasks AS t
            {_CLAIM_JOIN} {_LATEST_JOIN}
            LEFT JOIN events AS created_event ON created_event.id=(
                SELECT id FROM events WHERE thread_id=t.id AND type='task.create' ORDER BY id LIMIT 1
            )
            WHERE {visible}
        ), catalog AS (
            SELECT *, CASE
                WHEN visible_state='backlog' THEN NULL
                WHEN owner_next THEN 'needs_you'
                WHEN visible_state='passed_review' THEN 'needs_you'
                WHEN visible_state='stale' THEN 'stuck'
                WHEN visible_state NOT IN ('done','cancelled') AND task_group='discussion' THEN 'discussions'
                WHEN visible_state IN ('building','fixing','in_review','blocked_owner') THEN 'in_motion'
                WHEN visible_state='ready' THEN 'ready'
            END AS lane
            FROM inventory
        )
    """  # noqa: S608 - Trusted projections and scoped bind placeholders.
    return sql, (now, *params)


def _normal_search(text: str) -> str:
    return " ".join(text.casefold().split())


def _title_matches(brief: str, query: str) -> bool:
    """Search the stored first line and the title shown for it, so an old and a new title both find the task."""
    return query in _normal_search(_first_line(brief)) or query in _normal_search(shown_title(brief))


def _search_clause(q: str) -> tuple[str, tuple[_SqlValue, ...]]:
    if not q:
        return "1", ()
    if _TASK_SEARCH.fullmatch(q):
        return "('t' || id)=?", (q,)
    search = (
        f"ab_title_matches({_CATALOG_BRIEF}, ?) OR instr(lower(creator), ?) > 0 "
        "OR instr(lower(builder), ?) > 0 OR instr(lower(reviewer), ?) > 0"
    )
    if len(q) >= 7 and _HEX_SEARCH.fullmatch(q):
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
    return _with_commits(db, [((row["sort_value"], row["id"]), _task_fields(row)) for row in rows]), dict(counts)


async def catalog_page(context: OwnerContext, query: TaskQuery) -> TaskPage:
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
    *, activity: PresenceActivity | None = None, wake: WakeRuntime = DETACHED,
) -> LaneView:
    """Rank up to the configured number of rows in each lane from a single snapshot."""
    sql, params = _catalog(scope, board, now)
    limits = ", ".join("(?, ?)" for _ in _ROW_LIMITS)
    limit_params = tuple(value for pair in _ROW_LIMITS.items() for value in pair)
    rows = db.execute(
        f"""
        {sql}, lanes AS (
            SELECT *, CASE WHEN merged_at >= ? AND merged_at < ? THEN 'merged_today'
                           WHEN lane='needs_you' THEN CASE WHEN owner_next THEN 'decide' ELSE 'merge' END
                           ELSE lane END AS lane_key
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
    counts = dict.fromkeys(_ROW_LIMITS, 0)
    shown: dict[str, list[TaskSummary]] = {key: [] for key in _ROW_LIMITS}
    for row in rows:
        counts[row["lane_key"]] = row["lane_count"]
        shown[row["lane_key"]].append(_task_fields(row, title_limit=240))
    needs = build_needs_you(
        db, together(read_health(db, scope, board, now, activity, wake).values()), shown["decide"], shown["merge"],
    )
    counts["needs_you"] = needs.count
    shown["needs_you"] = [*shown["decide"], *shown["merge"]][:_LANE_LIMITS["needs_you"]]
    groups = [LaneGroup(key=key, count=counts[key], preview=shown[key]) for key in _LANE_LIMITS]
    attach_activity(db, [task for group in groups for task in group.preview], now)
    return LaneView(groups=groups, needs_you=needs)
