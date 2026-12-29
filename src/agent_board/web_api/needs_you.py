"""What waits for the owner: decisions, tasks ready to merge and wake requests, built once for every place."""

from collections.abc import Sequence
from datetime import UTC, datetime
import json
import sqlite3

from pydantic import BaseModel, Field

from .. import health
from ..health_read import read_briefs
from .boards import PresenceCount
from .health_items import EndingWake, EndingWakeList, Fix, UnreachableAgent, UnreachableList, WorkSubject, fix_fields
from .tasks import TaskSummary
from .titles import shown_title

ITEM_LIMIT = 10
QUESTION_LIMIT = 1_000
TITLE_LIMIT = 240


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


def build_needs_you(
    db: sqlite3.Connection, needs: health.Health, decisions: Sequence[TaskSummary], merges: Sequence[TaskSummary],
) -> NeedsYou:
    """Show what waits for the owner, with the latest tasks of the same snapshot that the counts come from."""
    return NeedsYou(
        count=needs.needs_you, capped=needs.capped, problems=PresenceCount(count=needs.problems, capped=needs.capped),
        decisions=DecisionList(count=needs.tasks.decisions, items=_decisions(db, decisions)),
        merges=MergeList(count=needs.tasks.merges, items=list(merges)),
        wake_requests=WakeRequestList(count=len(needs.requests), items=[
            WakeRequest(
                agent=item.agent, command=f"board wake approve {item.agent}", asked_at=_utc(item.asked_at), fix=fix_fields(item.fix),
            ) for item in needs.requests[:ITEM_LIMIT]
        ]),
        unreachable=UnreachableList(count=len(needs.unreachable), items=_unreachable(db, needs.unreachable[:ITEM_LIMIT])),
        wakes=EndingWakeList(count=len(needs.wakes), over=needs.over, items=[
            EndingWake(
                agent=item.agent, app=item.app, board=item.project, ends_at=_utc(item.ends_at), over=item.over, fix=fix_fields(item.fix),
            ) for item in needs.wakes[:ITEM_LIMIT]
        ]),
    )


def _unreachable(db: sqlite3.Connection, shown: Sequence[health.Unreachable]) -> list[UnreachableAgent]:
    if not shown:
        return []
    briefs = read_briefs(db, (item.thread_id for item in shown))
    return [
        UnreachableAgent(
            agent=item.agent, app=item.app, board=item.project, state=item.state, work=item.work,
            subject=WorkSubject(
                kind=item.thread_kind, id=item.subject, title=_title(item.thread_kind, briefs.get(item.thread_id, ""))[:TITLE_LIMIT],
            ),
            since=_utc(item.since), picked_up_at=None if item.picked_up_at is None else _utc(item.picked_up_at),
            last_seen_at=None if item.last_seen_at is None else _utc(item.last_seen_at), helper_of=item.helper_of, more=item.more,
            fix=fix_fields(item.fix),
        ) for item in shown
    ]


def _title(kind: str, text: str) -> str:
    return shown_title(text) if kind == "task" else text


def _utc(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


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
            asked_at=_utc(row["created_at"]), task=task,
        )
        for task in tasks if (row := rows.get(task.id)) is not None
    ]


def _clip(question: str) -> str:
    return question if len(question) <= QUESTION_LIMIT else question[:QUESTION_LIMIT] + "…"
