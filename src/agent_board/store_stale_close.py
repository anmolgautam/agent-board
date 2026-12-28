"""Which review may close a task whose claim went stale after its work was merged."""

from dataclasses import dataclass
import sqlite3
from typing import TYPE_CHECKING

from . import store_commit, store_repo
from .errors import InvalidInput, InvalidTransition, NotGitRoot
from .store_common import _id_number

if TYPE_CHECKING:
    from .store import Store

# A pass followed by more withdrawn requests than this goes to the owner instead of many Git reads.
_MAX_LATER_REQUESTS = 20


def needs_signoff() -> InvalidTransition:
    """Refuse a close that only the owner's recorded answer can allow."""
    return InvalidTransition(why="stale_needs_signoff")


@dataclass(frozen=True, slots=True)
class StaleReview:
    """The passed commit, and every commit sent to review after it that nobody passed."""

    passed: str
    unreviewed: tuple[str, ...]

    def verify(self, git_dir: str | None, merged: str, deadline: float) -> None:
        """Require that the merge holds the passed commit and none of the unreviewed ones."""
        if git_dir is None:
            raise needs_signoff()
        store_commit.verify_commit(git_dir, merged, deadline)
        if not _contains(git_dir, merged, self.passed, deadline):
            raise needs_signoff()
        if not all(_outside(git_dir, merged, commit, deadline) for commit in self.unreviewed):
            raise needs_signoff()


def _contains(git_dir: str, merged: str, commit: str, deadline: float) -> bool:
    try:
        store_commit.commit_git(git_dir, deadline, "merge-base", "--is-ancestor", commit, merged)
    except (InvalidInput, NotGitRoot):
        return False
    return True


def _outside(git_dir: str, merged: str, commit: str, deadline: float) -> bool:
    """Prove that the merge does not hold the commit. A failed or late Git read proves nothing."""
    try:
        return bool(store_commit.commit_git(git_dir, deadline, "rev-list", "--max-count=1", commit, f"^{merged}"))
    except (InvalidInput, NotGitRoot):
        return False


def stale_review(store: "Store", task: sqlite3.Row, cause: str) -> StaleReview:
    """Read the named pass when it is the task's newest verdict; otherwise only the owner can close."""
    db = store._db
    verdict = db.execute(
        """SELECT v.event_id, v.request_id, v.commit_sha, v.result FROM events e JOIN verdicts v ON v.event_id=e.id
           WHERE e.thread_id=? AND e.type IN ('verdict','review.accept') ORDER BY e.id DESC LIMIT 1""", (task["id"],),
    ).fetchone()
    if verdict is None or verdict["result"] != "pass" or verdict["event_id"] != _id_number(cause, "e-"):
        raise needs_signoff()
    later = db.execute(
        """SELECT json_extract(data,'$.commit') AS commit_sha FROM events
           WHERE thread_id=? AND type='review.request' AND id>? ORDER BY id LIMIT ?""",
        (task["id"], verdict["request_id"], _MAX_LATER_REQUESTS + 1),
    ).fetchall()
    if len(later) > _MAX_LATER_REQUESTS:
        raise needs_signoff()
    passed = str(verdict["commit_sha"]).lower()
    return StaleReview(passed, tuple(
        commit for commit in (str(row["commit_sha"]).lower() for row in later) if commit != passed
    ))


def signoff_needs_no_reviewer(store: "Store", task: sqlite3.Row, now: float) -> bool:
    """A stale task cannot ask for a review, and an attached repository proves that the work is merged."""
    return store._visible_state(task, now) == "stale" and store_repo.bound_git_dir(store._db, task["channel"]) is not None
