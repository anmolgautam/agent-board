"""The one commit a task list row shows: merged, under review, or the last one that got a verdict."""

import json
import sqlite3
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

TaskCommitKind = Literal["under_review", "reviewed", "merged"]


class TaskCommit(BaseModel):
    """A commit and what the board knows about it."""

    sha: str
    kind: TaskCommitKind


# The look back stops here, so a very long thread costs no more than this. An older verdict then shows no commit.
LOOK_BACK = 1_000
# A verdict is found by its request, in one step. A request that was dropped, taken back or never made needs the look
# back through the newest events of that task.
_COMMITS = """
    SELECT t.id, t.merged_commit, t.review_commit,
           t.state='in_review' OR (t.state='blocked_owner' AND t.resume_state='in_review') AS reviewing,
           COALESCE(
               (SELECT v.commit_sha FROM verdicts AS v WHERE v.request_id=t.review_request_id),
               (SELECT v.commit_sha FROM events AS e CROSS JOIN verdicts AS v ON v.event_id=e.id
                WHERE e.thread_id=t.id AND e.id > COALESCE(
                    (SELECT id FROM events WHERE thread_id=t.id ORDER BY id DESC LIMIT 1 OFFSET ?), 0
                ) ORDER BY e.id DESC LIMIT 1)
           ) AS judged
    FROM json_each(?) AS wanted CROSS JOIN tasks AS t ON t.id=wanted.value
"""


def _commit(row: sqlite3.Row) -> TaskCommit | None:
    if row["merged_commit"]:
        return TaskCommit(sha=row["merged_commit"], kind="merged")
    if row["reviewing"] and row["review_commit"]:
        return TaskCommit(sha=row["review_commit"], kind="under_review")
    return TaskCommit(sha=row["judged"], kind="reviewed") if row["judged"] else None


def read_commits(db: sqlite3.Connection, tasks: Sequence[int]) -> dict[int, TaskCommit]:
    """Return the commit to show for each task of one bounded page; a task without one is left out."""
    if not tasks:
        return {}
    rows = db.execute(_COMMITS, (LOOK_BACK, json.dumps(list(tasks))))
    return {row["id"]: commit for row in rows if (commit := _commit(row)) is not None}
