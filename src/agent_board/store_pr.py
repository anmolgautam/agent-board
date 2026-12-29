"""Pull request reporting and task closure after a merge."""

from collections.abc import Callable
from contextlib import suppress
from math import isfinite
import re
import sqlite3
from time import monotonic
from unicodedata import category
from typing import TYPE_CHECKING

from . import store_commit, store_repo, store_signoff
from .errors import BranchRequired, InvalidInput, InvalidTransition, NotAllowed, NotGitRoot, StalePass, TooLarge, WrongBranch, WrongRepo
from .states import is_closed, transition
from .store_common import REVIEW_COMMIT_SHA, _check_message, _id_number
from .store_task_close import close_obligations
from .store_identity import Session
from .store_stale_close import StaleReview, stale_review
from .store_records import CloseBasis, Event, EventValue, same_commit

if TYPE_CHECKING:
    from .store import Store
    from .store_presence import PresenceActivity


_PULL_URL = re.compile(r"https://github\.com/[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/(?!\.{1,2}/)[A-Za-z0-9_.-]+/pull/[1-9][0-9]*/?")


def _integration_tip(git_dir: str, deadline: float) -> str:
    origin_head = ""
    with suppress(NotGitRoot):
        origin_head = store_commit.commit_git(git_dir, deadline, "symbolic-ref", "--quiet", "--", "refs/remotes/origin/HEAD")
    for ref in (origin_head, "refs/heads/main", "refs/heads/master"):
        if ref:
            with suppress(NotGitRoot, InvalidInput):
                tip = store_commit.commit_git(git_dir, deadline, "show-ref", "--verify", "--hash", "--", ref)
                store_commit.verify_commit(git_dir, tip, deadline)
                return tip
    raise BranchRequired("Cannot resolve an integration branch in the attached repository")


def _verified_merge(git_dir: str, reviewed: str, merged: str, deadline: float) -> None:
    store_commit.verify_commit(git_dir, merged, deadline)
    store_commit.verify_commit(git_dir, reviewed, deadline)
    try:
        store_commit.commit_git(git_dir, deadline, "merge-base", "--is-ancestor", reviewed, merged)
    except NotGitRoot:
        raise InvalidInput("Cannot verify merge ancestry in the attached repository", why="reviewed_not_in_merge") from None
    _verify_integrated(git_dir, merged, deadline)


def _verify_integrated(git_dir: str, commit: str, deadline: float) -> None:
    tip = _integration_tip(git_dir, deadline)
    try:
        store_commit.commit_git(git_dir, deadline, "merge-base", "--is-ancestor", commit, tip)
    except NotGitRoot:
        raise WrongBranch("Cannot verify the merge commit is reachable from the integration branch") from None


def record_pr(store: "Store", actor: str, task_id: str, *, url: str, head: str) -> Event:
    """Record a GitHub pull request for the task's current passing review."""
    with store._thread_write(actor, task_id) as (task, now):
        store._require_role(actor, task["builder"], store._coordinator(task["channel"]))
        if task["state"] != "passed_review":
            raise InvalidTransition("A pull request requires a passing review")
        if _PULL_URL.fullmatch(url) is None:
            raise InvalidInput("Expected an HTTPS GitHub pull request URL")
        if REVIEW_COMMIT_SHA.fullmatch(head) is None:
            raise InvalidInput("Expected a 7–64 character hexadecimal head SHA", why="bad_commit")
        head = head.lower()
        if not same_commit(task["review_commit"], head):
            raise StalePass()
        cause = _passing_verdict(store, task)
        url = url.removesuffix("/")
        saved = store._db.execute(
            """SELECT id FROM events WHERE thread_id=? AND type='pr.opened' AND cause=?
               AND json_extract(data, '$.url')=? LIMIT 1""",
            (task["id"], cause, url),
        ).fetchone()
        if saved is not None:
            return store._event(saved["id"])
        return store._append(task, "pr.opened", actor, now, {"url": url, "head": head}, cause=cause)

def _passing_verdict(store: "Store", task: sqlite3.Row) -> int:
    verdict = store._db.execute(
        "SELECT event_id FROM verdicts WHERE request_id = ? AND result = 'pass'",
        (task["review_request_id"],),
    ).fetchone()
    if verdict is None:
        raise StalePass()
    return int(verdict["event_id"])

def _require_merge_authority(store: "Store", actor: str, task: sqlite3.Row) -> None:
    # All channel leads are on the host's side in the local identity model.
    # When guests exist, check the task's owning side here before authorizing its lead.
    store._require_coordinator(actor, task["channel"])

def _merge_basis(store: "Store", task: sqlite3.Row) -> tuple[str, str]:
    reviewed = task["review_commit"]
    if not isinstance(reviewed, str):
        raise StalePass()
    try:
        reviewed = store_commit.normalize_commit(reviewed)
    except InvalidInput:
        raise StalePass() from None
    git_dir = store_repo.bound_git_dir(store._db, task["channel"])
    if git_dir is None:
        raise WrongRepo()
    return reviewed, git_dir

def mark_merged(
    store: "Store", actor: str, task_id: str, *, merge_sha: str, proof: Session | None = None, deadline: float | None = None,
) -> Event:
    """Close the task after verifying that the reviewed change reached the integration branch."""
    with store._read() as now:
        if proof is not None and store.authenticate(proof).name != actor:
            raise NotAllowed()
        task = store._select_thread(actor, task_id, None, None, None, False)
        _require_merge_authority(store, actor, task)
        if store._visible_state(task, now) == "stale":
            raise InvalidTransition(state="stale", action="mark_done", why="stale_merged")
        if task["state"] != "done":
            transition(task["state"], "mark_done")
        verdict = _passing_verdict(store, task)
        cause = f"e-{verdict}"
        saved = _done_replay(store, actor, task, cause, merge_sha.lower())
        if saved is not None:
            return saved
        commit = store_commit.normalize_commit(merge_sha)
        basis = _merge_basis(store, task)
    if deadline is None:
        deadline = monotonic() + store_repo.PREFLIGHT_SECONDS
    if not isfinite(deadline):
        raise InvalidInput("Expected a finite Git preflight deadline")
    reviewed, git_dir = basis
    _verified_merge(git_dir, reviewed, commit, deadline)
    with store._thread_write(actor, task_id, proof=proof) as (task, now):
        _require_merge_authority(store, actor, task)
        if _passing_verdict(store, task) != verdict or _merge_basis(store, task) != basis:
            raise StalePass()
        return _close_merged_task(store, task, actor, commit, cause, now, "merge_verified")


def _done_replay(store: "Store", actor: str, task: sqlite3.Row, cause: str, commit: str) -> Event | None:
    saved = store._saved_result(actor, "task.done", _id_number(cause, "e-"))
    if saved is None or saved.task_id != f"T{task['id']}":
        return None
    store._check_replay(saved, {"merged_commit": commit})
    return saved

def _done_basis(
    store: "Store", actor: str, task: sqlite3.Row, cause: str, commit: str, now: float, activity: "PresenceActivity | None",
) -> CloseBasis | StaleReview | Event:
    answer = store_signoff.check_answer(store, actor, task, cause, commit, activity)
    if answer is not None:
        return answer
    if store._visible_state(task, now) == "stale":
        return stale_review(store, task, cause)
    if cause != f"e-{_passing_verdict(store, task)}":
        raise StalePass()
    return "lead_recorded"


def mark_done(
    store: "Store", actor: str, task_id: str, *, merged: str, cause: str, proof: Session | None = None,
    presence: Callable[[], "PresenceActivity"] | None = None,
) -> Event:
    """Close against a current pass or the owner's decision on this exact commit."""
    commit = merged.lower()
    activity = presence() if presence else None
    with store._read() as now:
        if proof is not None and store.authenticate(proof).name != actor:
            raise NotAllowed()
        task = store._select_thread(actor, task_id, None, None, None, False)
        _require_merge_authority(store, actor, task)
        saved = _done_replay(store, actor, task, cause, commit)
        if saved is not None:
            return saved
        store_commit.normalize_commit(commit)
        basis = _done_basis(store, actor, task, cause, commit, now, activity)
        if isinstance(basis, Event):
            return basis
        git_dir = store_repo.bound_git_dir(store._db, task["channel"])
    deadline = monotonic() + store_repo.PREFLIGHT_SECONDS
    if isinstance(basis, StaleReview):
        basis.verify(git_dir, commit, deadline)
    if git_dir is not None:
        try:
            store_commit.verify_commit(git_dir, commit, deadline)
        except InvalidInput:
            if basis == "owner_signoff":
                raise InvalidInput("Cannot verify signed commit in the attached repository", why="signoff_commit_unavailable") from None
            raise
        if basis == "owner_signoff" or isinstance(basis, StaleReview):
            _verify_integrated(git_dir, commit, deadline)
    # Copy live wait/seen overlays outside the Store lock, as board who does.
    activity = presence() if presence and basis == "owner_signoff" else None
    with store._thread_write(actor, task_id, proof=proof) as (task, now):
        _require_merge_authority(store, actor, task)
        saved = _done_replay(store, actor, task, cause, commit)
        if saved is not None:
            return saved
        current = _done_basis(store, actor, task, cause, commit, now, activity)
        if isinstance(current, Event):
            return current
        if current != basis:
            raise StalePass()
        if store_repo.bound_git_dir(store._db, task["channel"]) != git_dir:
            raise WrongRepo()
        return _close_merged_task(
            store, task, actor, commit, cause, now, "merge_verified" if isinstance(basis, StaleReview) else basis)

def _close_merged_task(
    store: "Store", task: sqlite3.Row, actor: str, merged: str, cause: str, now: float, basis: CloseBasis,
) -> Event:
    payload: dict[str, EventValue] = {"text": "merged", "merged_commit": merged}
    cause_number, saved = store._cause(task, actor, "task.done", cause, payload)
    if saved is not None:
        return saved
    payload["close_basis"] = basis
    # The caller proved the basis of a stale close, which no ordinary transition allows.
    direct = basis == "owner_signoff" or task["state"] == "stale"
    state = "done" if direct else transition(task["state"], "mark_done")
    store._db.execute("UPDATE tasks SET state = ?, merged_commit = ? WHERE id = ?", (state, merged, task["id"]))
    closed = store._task(task["id"])
    if direct:
        store._set_lease(closed, now)
        close_obligations(store, task["id"], now)
    event = store._append(closed, "task.done", actor, now, payload, cause=cause_number)
    claim = store._current_claim(task)
    if claim is not None:
        store._ended_claims.append(store._claim_record(claim))
    return store._record_result(actor, event, cause_number)


def _clean_reason(reason: str) -> str:
    # Local import: store_tasks reaches store_pr's package through store_threads at import time.
    from .store_tasks import _BIDI_CONTROLS, _DISALLOWED_REASON_CATEGORIES, _MAX_CANCEL_REASON

    if any(category(c) in _DISALLOWED_REASON_CATEGORIES or c in _BIDI_CONTROLS for c in reason):
        raise InvalidInput("Reason cannot contain control characters or line separators")
    reason = reason.strip()
    if not reason:
        raise InvalidInput("Closing without a merge needs a reason")
    if len(reason) > _MAX_CANCEL_REASON:
        raise TooLarge("Reason exceeds 500 characters", limit=_MAX_CANCEL_REASON)
    _check_message(reason)
    return reason


def close_unmerged(store: "Store", actor: str, task_id: str, reason: str) -> Event:
    """Close an open task as done with no merge, when no commit is waiting for a merge."""
    reason = _clean_reason(reason)
    with store._thread_write(actor, task_id) as (task, now):
        _require_merge_authority(store, actor, task)
        payload: dict[str, EventValue] = {"text": "closed without merge", "merged_commit": None, "reason": reason}
        if task["state"] == "done":
            previous = store._db.execute(
                "SELECT id FROM events WHERE thread_id=? AND type='task.done' ORDER BY id DESC LIMIT 1", (task["id"],),
            ).fetchone()
            if previous is not None:
                event = store._event(previous["id"])
                if all(event.data.get(key) == value for key, value in payload.items()):
                    return event
        if is_closed(task["state"]):
            raise InvalidTransition(state=task["state"], action="close_unmerged")
        if task["review_commit"] is not None:
            raise InvalidTransition(
                "A reviewed commit is waiting. Fix: merge it and run `board task merged T --merge-sha SHA`, "
                "or `board task cancel T --reason R`.", why="has_reviewed_commit",
            )
        payload["close_basis"] = "closed_unmerged"
        task = store._set_state(task, "done")
        row = store._current_claim(task)
        if row is not None:
            store._retire_claim(task, row, now)
        close_obligations(store, task["id"], now)
        return store._append(task, "task.done", actor, now, payload)
