"""Transfer a stale claim to a separate checkout and validate its Git history."""

from dataclasses import dataclass
import json
import sqlite3
from time import monotonic
from pathlib import Path
import re
from typing import TYPE_CHECKING

from . import store_eligibility, store_repo, store_roles
from .errors import CauseReused, ClaimChanged, InvalidInput, NotAllowed, NotGitRoot, NotInTeam, explain_not_allowed
from .states import transition
from .store_common import _canonical
from .store_identity import Session
from .store_records import Claim, EventValue

if TYPE_CHECKING:
    from .store import Store

_TRANSFER_HEAD = re.compile(r"[0-9a-fA-F]{40}")


@dataclass(frozen=True)
class Continuation:
    """The outstanding Git ancestry requirement for a moved task."""

    event_id: int
    source_claim: str
    head: str


def pending_move(store: "Store", task: sqlite3.Row) -> Continuation | None:
    """Read the latest move until the task has acquired its first new claim."""
    if task["state"] not in {"ready", "backlog"}:
        return None
    row = store._db.execute(
        "SELECT id,type,data FROM events WHERE thread_id=? AND type IN ('task.move','claim') ORDER BY id DESC LIMIT 1",
        (task["id"],),
    ).fetchone()
    if not row or row["type"] != "task.move":
        return None
    data = json.loads(row["data"])
    if data["head"] is None:
        return None
    return Continuation(row["id"], data["source_claim"], data["head"])


def _checkout(path: str) -> store_repo.Checkout:
    try:
        return store_repo.fence_checkout(path, monotonic() + store_repo.FENCE_SECONDS, commit=True)
    except NotGitRoot:
        raise ClaimChanged() from None


def source_head(store: "Store", channel: str, path: str) -> str:
    """Capture the retired checkout's committed HEAD while the claim is fenced."""
    source = _checkout(path)
    bound = store_repo.bound_git_dir(store._db, channel)
    if (bound is not None and source.common != bound) or source.head is None:
        raise ClaimChanged()
    return source.head


def prepare_continuation(
    store: "Store", actor: str, task_id: str | None, ready_channel: str | None, path: str,
) -> tuple[Continuation, store_repo.Checkout] | None:
    """Do the potentially slow ancestor walk before opening the claim writer."""
    with store._read():
        task = store._select_thread(actor, task_id, ready_channel, None, None, False)
        pending = pending_move(store, task) if task["state"] == "ready" else None
    if pending is None:
        return None
    try:
        target = _checkout(path)
        if target.head is None:
            return None
        store_repo.check_transfer_ancestry(path, pending.head, target.head)
        return pending, target
    except ClaimChanged:
        # Claim replay and membership checks run first in the writer.
        return None


def fence_continuation(
    store: "Store", task: sqlite3.Row, path: str, prepared: tuple[Continuation, store_repo.Checkout] | None,
) -> str | None:
    """Require the same move and destination commit the ancestor walk verified."""
    pending = pending_move(store, task)
    if pending is None:
        return None
    if prepared is None or prepared != (pending, _checkout(path)):
        raise ClaimChanged(move_ancestry=True)
    row = store._db.execute(
        "SELECT worktree FROM claims WHERE id=? AND task_id=? AND superseded=1", (pending.source_claim[2:], task["id"]),
    ).fetchone()
    if row is None:
        raise ClaimChanged()
    if store_repo.worktrees_overlap(path, row["worktree"]):
        raise NotAllowed(reason="other_worktree")
    return pending.head


def takeover(
    store: "Store", actor: str, task_id: str, worktree: str | Path, *, cause: str | None = None, from_claim: str | None = None,
    base: str | None = None, target_head: str | None = None, public: bool = False, generated: bool = False, proof: Session | None = None,
) -> Claim:
    """Supersede a stale claim and resume editing with a different builder and worktree."""
    if target_head is not None:
        if base is None or not _TRANSFER_HEAD.fullmatch(base) or not _TRANSFER_HEAD.fullmatch(target_head):
            raise InvalidInput()
        base, target_head = base.lower(), target_head.lower()
    new_path = _canonical(worktree)
    prepared = store_repo.checkout_preflight(store, actor, task_id, None, new_path, public=public)
    ancestry_failed = False
    if target_head is not None and base is not None and isinstance(prepared, store_repo.Repository):
        try:
            store_repo.check_transfer_ancestry(new_path, base, target_head)
        except ClaimChanged:
            # Defer preflight errors so replay and existing permission/claim guards retain precedence.
            ancestry_failed = True
    with store._thread_write(actor, task_id, proof=proof) as (task, now):
        payload: dict[str, EventValue] = {"worktree": new_path}
        if generated:
            payload["generated"] = True
        if base is not None:
            payload["base"] = base
        if target_head is not None:
            payload["target_head"] = target_head
        if from_claim is not None:
            payload["from_claim"] = from_claim
        cause_number, saved = store._cause(task, actor, "takeover", cause, payload)
        if saved is not None:
            if (saved.data.get("from_claim") != from_claim or saved.data.get("base") != base
                    or bool(saved.data.get("generated")) != generated or saved.data.get("target_head") != target_head):
                raise CauseReused()
            return store._claim_from_event(saved)
        old = store._current_claim(task)
        if task["state"] != "stale" or old is None or from_claim != f"c-{old['id']}":
            raise ClaimChanged()
        state = transition(task["state"], "takeover", resume_state=task["resume_state"])
        if actor == old["agent"] or store_repo.worktrees_overlap(new_path, old["worktree"]):
            reason = "same_builder" if actor == old["agent"] else "other_worktree"
            raise NotAllowed("Takeover requires a different builder and worktree", reason=reason)
        with explain_not_allowed("reviewer_kind"):
            try:
                store_eligibility.check(store._db, actor, task["channel"], task["team"], task["reviewer"],
                                        claiming=task["id"])
            except NotInTeam:
                raise store_roles.membership_refusal(store._db, task, actor, "builder") from None
        store_eligibility.check_files(store._db, task["channel"], json.loads(task["owned_files"]),
                                      exclude=task["id"], reservations_only=True)
        store_repo.validate_acquisition(
            store._db, task, actor, new_path, prepared, cause_number,
            public=public, generated=generated, source=old["worktree"], base=base, target_head=target_head,
        )
        if ancestry_failed:
            raise ClaimChanged()
        store._check_worktree_available(new_path)
        store._retire_claim(task, old, now, replacement=(actor, new_path))
        claim = store._new_claim(task, actor, new_path, now)
        store._db.execute(
            """UPDATE tasks SET builder = ?, worktree = ?, state = ?, resume_state = NULL
               WHERE id = ?""",
            (actor, new_path, state, task["id"]),
        )
        event = store._append(
            store._task(task["id"]), "takeover", actor, now, {**store._claim_data(claim), **payload}, cause=cause_number,
        )
        store._record_result(actor, event, cause_number)
        return claim
