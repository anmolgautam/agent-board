"""Exact commit validation for task reviews and merge closes."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
from time import monotonic
from typing import TYPE_CHECKING

from . import store_repo
from .errors import BoardError, InvalidInput, NotGitRoot, WrongRepo
from .store_records import Event

if TYPE_CHECKING:
    from .store import Store


_FULL_COMMIT = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


def normalize_commit(value: str) -> str:
    """Require a full hexadecimal object ID and normalize its case."""
    if _FULL_COMMIT.fullmatch(value) is None:
        raise InvalidInput("Expected a full 40- or 64-character hexadecimal commit ID", why="commit_full_id_required")
    return value.lower()


def commit_git(git_dir: str, deadline: float, *args: str) -> str:
    """Run a bounded command against the recorded local Git object database."""
    return store_repo.git(
        Path(git_dir), "--no-replace-objects", "--no-lazy-fetch", f"--git-dir={git_dir}", *args, deadline=deadline,
    )


def verify_commit(git_dir: str, commit: str, deadline: float) -> None:
    """Require that the exact full ID identifies a locally available commit object."""
    commit = normalize_commit(commit)
    try:
        # --verify emits only one object ID. Matching it rejects peeled tags,
        # hex-named refs, and SHA-1-length abbreviations in a SHA-256 repository.
        resolved = commit_git(git_dir, deadline, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}")
        if resolved == commit:
            return
    except NotGitRoot:
        pass
    raise InvalidInput("Cannot verify the commit in the linked repository", why="commit_unavailable")


@dataclass(frozen=True, slots=True)
class TaskCommitPreflight[T]:
    """The authorization basis and repository binding used for an unlocked Git read."""

    basis: T
    git_dir: str | None
    failure: InvalidInput | None

    def require_binding(self, db: sqlite3.Connection, channel: str) -> None:
        """Fence the checked binding and report deferred Git failure before writing."""
        if store_repo.bound_git_dir(db, channel) != self.git_dir:
            raise WrongRepo()
        if self.failure is not None:
            raise self.failure


def prepare_task_commit[T](
    store: "Store", actor: str, task_id: str, commit: str, check: Callable[[sqlite3.Row], T | Event],
) -> TaskCommitPreflight[T] | None:
    """Read an authorized write basis, verify Git outside SQLite, and defer errors until the write fence."""
    with store._read() as now:
        task = store._select_thread(actor, task_id, None, None, None, False)
        if store._expired_claim(task, now) is not None:
            return None
        try:
            basis = check(task)
        except BoardError:
            # The writer applies expiry and returns the authoritative refusal.
            return None
        if isinstance(basis, Event):
            return None
        git_dir = store_repo.bound_git_dir(store._db, task["channel"])
    failure = None
    if git_dir is not None:
        try:
            verify_commit(git_dir, commit, monotonic() + store_repo.PREFLIGHT_SECONDS)
        except InvalidInput as error:
            failure = error
    return TaskCommitPreflight(basis, git_dir, failure)
