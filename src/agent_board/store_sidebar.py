"""Bounded SQLite queries for task listings and the owner sidebar."""

from collections.abc import Sequence
from dataclasses import dataclass
import json
import sqlite3
from typing import TYPE_CHECKING

from .errors import NotAllowed
from .states import closed_states_json
from .store_common import TASK_ROOM_SCOPE, thread_subject, MAX_PAGE_SIZE, _id_number
from .store_records import TaskOverview, TaskSummary
from .store_threads import BoardScope, FINDINGS_ROUNDS_CTE, scoped_channels, visible_state

if TYPE_CHECKING:
    from .store import Store


@dataclass(frozen=True, slots=True)
class PendingItem:
    """An open question or decision link in the channel sidebar."""

    event_number: int
    subject: str
    kind: str
    question: str

    @property
    def task_id(self) -> str:
        """Expose the typed link id to the existing sidebar renderer."""
        return self.subject


def task_overview(
    store: "Store", actor: str, *, channel: str | None, include_done: bool,
) -> list[TaskOverview]:
    """Read one page across the caller's channels and count open discussion items."""
    with store._read() as now:
        channels = store._agent(actor).channels
        if channel is not None:
            if channel not in channels:
                raise NotAllowed("Identity cannot list this channel")
            channels = (channel,)
        rows = store._db.execute(f"""
            WITH newest AS (
                SELECT * FROM tasks WHERE channel IN (SELECT value FROM json_each(?))
                AND (? OR state NOT IN (SELECT value FROM json_each(?))) ORDER BY id DESC LIMIT ?
            ), {FINDINGS_ROUNDS_CTE}
            SELECT newest.*, claims.lease_until, coalesce(rounds.total, 0) AS findings_rounds,
                   (SELECT data FROM events WHERE thread_id = newest.id AND type = 'task.create'
                    ORDER BY id LIMIT 1) AS brief_event,
                   (SELECT COUNT(*) FROM questions WHERE thread_id = newest.id
                    AND newest.state != 'cancelled' AND answer_event_id IS NULL) AS open_questions,
                   (SELECT COUNT(*) FROM decisions WHERE task_id = newest.id
                    AND newest.state != 'cancelled' AND answer_event_id IS NULL) AS open_decisions
            FROM newest
            LEFT JOIN rounds ON rounds.thread_id = newest.id
            LEFT JOIN claims ON claims.task_id = newest.id AND claims.superseded = 0
            ORDER BY newest.id DESC
        """, (json.dumps(channels), include_done, closed_states_json(), MAX_PAGE_SIZE)).fetchall()
        overview = []
        for row in rows:
            task = store._summary(row, visible_state(row["state"], row["lease_until"], now))
            overview.append(TaskOverview(
                task.id, task.title, task.state, task.builder, task.reviewer,
                row["open_questions"], row["open_decisions"], team=task.team, group=task.group,
                findings_rounds=row["findings_rounds"],
            ))
        return overview


def sidebar_rooms(db: sqlite3.Connection, scope: BoardScope, channels: Sequence[str]) -> dict[str, str]:
    """Fetch the leads room for each selected channel, including empty rooms."""
    selected = json.dumps(scoped_channels(scope, channels))
    rows = db.execute("""
        SELECT channel, id FROM threads WHERE kind='room' AND name='leads'
        AND channel IN (SELECT value FROM json_each(?))
    """, (selected,))
    return {row["channel"]: f"R{row['id']}" for row in rows}


def _task_rows(db: sqlite3.Connection, channels: Sequence[str], now: float) -> sqlite3.Cursor:
    """Select one page of task summaries per channel in a single read."""
    return db.execute("""
        WITH ranked AS (
            SELECT tasks.*, row_number() OVER (PARTITION BY tasks.channel ORDER BY tasks.id DESC) AS position
            FROM tasks JOIN json_each(?) AS selected ON selected.value = tasks.channel
        )
        SELECT ranked.*, events.data AS brief_event,
               CASE WHEN ranked.state IN ('building', 'fixing') AND claims.lease_until <= ?
                    THEN 'stale' ELSE ranked.state END AS visible_state
        FROM ranked JOIN events ON events.thread_id = ranked.id AND events.type = 'task.create'
        LEFT JOIN claims ON claims.task_id = ranked.id AND claims.superseded = 0
        WHERE ranked.position <= ?
        ORDER BY ranked.channel, ranked.position
    """, (json.dumps(channels), now, MAX_PAGE_SIZE))


def cancel_reasons(store: "Store", task_ids: Sequence[str]) -> dict[str, str]:
    """Read reasons for the owner page's bounded, already authorized task selection."""
    limit = MAX_PAGE_SIZE * MAX_PAGE_SIZE + 1  # One page per listed channel, plus the selected task.
    ids = [_id_number(task_id, "T") for task_id in dict.fromkeys(task_ids[:limit])]
    if not ids:
        return {}
    with store._read():
        # tasks_by_state can make SQLite traverse the selected IDs for every cancelled task.
        rows = store._db.execute("""
            SELECT tasks.id, (
                SELECT json_extract(data, '$.reason')
                FROM events WHERE thread_id=tasks.id AND type='task.cancel'
                ORDER BY id DESC LIMIT 1
            ) AS reason
            FROM json_each(?) AS selected CROSS JOIN tasks ON selected.value=tasks.id
            WHERE tasks.state='cancelled'
        """, (json.dumps(ids),))
        return {f"T{row['id']}": reason for row in rows if isinstance(reason := row["reason"], str)}


def _pending_rows(db: sqlite3.Connection, channels: Sequence[str]) -> sqlite3.Cursor:
    """Select holders and at most one page of pending items for each channel."""
    return db.execute(f"""
        WITH selected(channel) AS (SELECT value FROM json_each(?)),
        pending AS (
            SELECT th.channel, th.kind AS thread_kind, th.id AS thread_id,
                   questions.ask_event_id, 'question.ask' AS kind,
                   questions.question
            FROM selected JOIN threads th USING (channel) JOIN questions ON questions.thread_id = th.id
            WHERE {TASK_ROOM_SCOPE} AND questions.answer_event_id IS NULL AND questions.ask_event_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM tasks WHERE id=th.id AND state='cancelled')
            UNION ALL
            SELECT tasks.channel, 'task', tasks.id, decisions.ask_event_id, 'decision.ask', decisions.question
            FROM selected JOIN tasks USING (channel) JOIN decisions ON decisions.task_id = tasks.id
            WHERE decisions.answer_event_id IS NULL AND decisions.ask_event_id IS NOT NULL
            AND tasks.state != 'cancelled'
        ), ranked AS (
            SELECT pending.*, row_number() OVER (PARTITION BY channel ORDER BY ask_event_id DESC) AS position
            FROM pending
        )
        SELECT selected.channel, channels.lead AS agent, ranked.thread_kind, ranked.thread_id, ranked.kind,
               ranked.question, ranked.ask_event_id
        FROM selected LEFT JOIN channels USING (channel)
        LEFT JOIN ranked ON ranked.channel = selected.channel AND ranked.position <= ?
        ORDER BY selected.channel, ranked.position
    """, (json.dumps(channels), MAX_PAGE_SIZE))


def task_summary(row: sqlite3.Row, state: str) -> TaskSummary:
    """Project the existing task title and summary fields."""
    brief: str = json.loads(row["brief_event"])["text"]
    lines = brief.splitlines()
    return TaskSummary(
        f"T{row['id']}", lines[0] if lines else "", state, row["builder"], row["reviewer"],
        team=row["team"], group=row["task_group"],
    )


def sidebar_tasks(
    db: sqlite3.Connection, scope: BoardScope, channels: Sequence[str], *, now: float,
) -> dict[str, list[TaskSummary]]:
    """Read bounded task pages for the authorized sidebar channels."""
    summaries: dict[str, list[TaskSummary]] = {channel: [] for channel in scoped_channels(scope, channels)}
    for row in _task_rows(db, tuple(summaries), now):
        summaries[row["channel"]].append(task_summary(row, row["visible_state"]))
    return summaries


def sidebar_pending(
    db: sqlite3.Connection, scope: BoardScope, channels: Sequence[str],
) -> dict[str, tuple[str | None, list[PendingItem]]]:
    """Read the holders and bounded pending links for authorized sidebar channels."""
    result: dict[str, tuple[str | None, list[PendingItem]]] = {}
    for row in _pending_rows(db, scoped_channels(scope, channels)):
        _, pending = result.setdefault(row["channel"], (row["agent"], []))
        if row["ask_event_id"] is not None:
            pending.append(PendingItem(row["ask_event_id"], thread_subject(row["thread_kind"], row["thread_id"]), row["kind"], row["question"]))
    return result
