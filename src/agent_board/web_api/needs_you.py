"""What waits for the owner: decisions, tasks ready to merge and wake requests, built once for every place."""

from collections.abc import Sequence
from datetime import UTC, datetime
import json
import sqlite3

from pydantic import BaseModel, Field

from ..next_steps import approve
from ..store_threads import BoardScope
from ..wake_methods import DEFAULT_METHOD, METHODS
from .boards import WAKE_COLUMNS, WAKE_JOINS, PresenceCount, presence_wake
from .context import WakeRuntime
from .health_items import EndingWakeList, Fix, UnreachableList, fix_fields
from .scope import board_scope_clause
from .tasks import TaskSummary

ITEM_LIMIT = 10
QUESTION_LIMIT = 1_000
WAKE_PAGE = 100
WAKE_PAGES = 20
# A method can only wake its own kind of agent. The one parameter says whether Codex can be woken now.
_KIND_AND_METHOD = " OR ".join(
    f"({'? AND ' if method.name == DEFAULT_METHOD else ''}a.kind='{method.kind}' AND w.method='{method.name}')" for method in METHODS
)


class OwnerDecision(BaseModel):
    """An open owner decision, its task and a bounded start of its question."""

    decision_id: str
    question: str
    asked_at: datetime
    task: TaskSummary


class WakeRequest(BaseModel):
    """An agent that waits for the owner's approval, and the command that gives it."""

    agent: str
    command: str
    asked_at: datetime
    fix: Fix


class DecisionList(BaseModel):
    """The exact number of open owner decisions and the latest of them."""

    count: int
    items: list[OwnerDecision]


class MergeList(BaseModel):
    """The exact number of tasks ready to merge and the latest of them."""

    count: int
    items: list[TaskSummary]


class WakeRequestList(BaseModel):
    """The wake requests an approval can still finish, newest first."""

    count: int
    items: list[WakeRequest]


class NeedsYou(BaseModel):
    """Everything that waits for the owner. A capped count is a lower bound, also when it is zero."""

    count: int
    capped: bool
    problems: PresenceCount = Field(description="What does not work: the unreachable agents and the wakes that are over.")
    decisions: DecisionList
    merges: MergeList
    wake_requests: WakeRequestList
    unreachable: UnreachableList
    wakes: EndingWakeList


def read_needs_you(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float, wake: WakeRuntime,
    decisions: tuple[int, Sequence[TaskSummary]], merges: tuple[int, Sequence[TaskSummary]],
) -> NeedsYou:
    """Complete the lane's owner tasks with their questions and with the open wake requests."""
    requests, capped = _wake_requests(db, scope, board, now, wake)
    return NeedsYou(
        count=decisions[0] + merges[0] + len(requests), capped=capped,
        decisions=DecisionList(count=decisions[0], items=_decisions(db, decisions[1])),
        merges=MergeList(count=merges[0], items=list(merges[1])),
        wake_requests=WakeRequestList(count=len(requests), items=requests[:ITEM_LIMIT]),
        # Nothing reads these facts yet, so the answer is "not known" and never "all is well".
        problems=PresenceCount(count=0, capped=True), unreachable=UnreachableList(count=0, items=[]),
        wakes=EndingWakeList(count=0, over=0, items=[]),
    )


def _decisions(db: sqlite3.Connection, tasks: Sequence[TaskSummary]) -> list[OwnerDecision]:
    if not tasks:
        return []
    rows = {f"T{row['task_id']}": row for row in db.execute(
        """
        SELECT d.id, d.task_id, substr(d.question, 1, ?) AS question, e.created_at
        FROM json_each(?) AS page
        CROSS JOIN decisions AS d INDEXED BY decisions_open ON d.task_id=page.value AND d.answer_event_id IS NULL
        JOIN events AS e ON e.id=d.ask_event_id
        """,
        (QUESTION_LIMIT + 1, json.dumps([int(task.id[1:]) for task in tasks])),
    )}
    return [
        OwnerDecision(
            decision_id=f"D-{row['id']}", question=_clip(row["question"]),
            asked_at=datetime.fromtimestamp(row["created_at"], UTC), task=task,
        )
        for task in tasks if (row := rows.get(task.id)) is not None
    ]


def _clip(question: str) -> str:
    return question if len(question) <= QUESTION_LIMIT else question[:QUESTION_LIMIT] + "…"


def _wake_requests(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float, wake: WakeRuntime,
) -> tuple[list[WakeRequest], bool]:
    """List the requests an approval can still finish. True: the read stopped before the last candidate."""
    requests: list[WakeRequest] = []
    after: tuple[float, str] | None = None
    for _ in range(WAKE_PAGES):
        rows = _wake_page(db, scope, board, wake.codex_available, after)
        requests += [
            WakeRequest(
                agent=row["agent"], command=f"board wake approve {row['agent']}",
                asked_at=datetime.fromtimestamp(row["set_at"], UTC), fix=fix_fields(approve(row["agent"])),
            )
            for row in rows[:WAKE_PAGE]
            if (state := presence_wake(row, wake, now)) is not None and state.state == "pending"
        ]
        if len(rows) <= WAKE_PAGE:
            return requests, False
        after = (rows[WAKE_PAGE - 1]["set_at"], rows[WAKE_PAGE - 1]["agent"])
    return requests, True


def _wake_page(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, codex_available: bool, after: tuple[float, str] | None,
) -> list[sqlite3.Row]:
    """Read pending bindings of this board's members, newest first, and one row more than a page.

    The query leaves out what presence_wake never calls pending, except a disconnected channel:
    only the running server knows that.
    """
    visible, params = board_scope_clause(scope, "m.channel", board)
    earlier = "AND (w.set_at < ? OR (w.set_at = ? AND w.agent > ?))" if after else ""
    position = (after[0], *after) if after else ()
    return db.execute(
        f"""
        SELECT a.name AS agent, w.set_at, {WAKE_COLUMNS}
        FROM wake_targets AS w JOIN agents AS a ON a.name=w.agent {WAKE_JOINS}
        WHERE w.state='pending' AND w.session_handle IS s.handle
          AND ({_KIND_AND_METHOD})
          AND EXISTS (SELECT 1 FROM team_members AS m WHERE m.agent=w.agent AND {visible}) {earlier}
        ORDER BY w.set_at DESC, w.agent LIMIT ?
        """,  # noqa: S608 - Trusted columns and a bound board filter.
        (codex_available, *params, *position, WAKE_PAGE + 1),
    ).fetchall()
