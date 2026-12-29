"""Atomic recovery of a stale builder claim and its acting window."""

import json
import sqlite3
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from . import store_eligibility, store_repo, store_roles
from .errors import ClaimChanged, NotAllowed, NotInTeam
from .states import transition
from .store_common import _canonical
from .store_identity import Session
from .store_records import Claim, EventValue

if TYPE_CHECKING:
    from .store import Store

_MAX_RECLAIMS = 3
_MAX_STALE_SECONDS = 24 * 60 * 60


def _acquisition(db: sqlite3.Connection, task: int, old_id: str, holder: str) -> sqlite3.Row:
    """Find the event that began the old claim and refuse if its routing changed since.

    A ``task.assign`` that kept the holder as builder and the team it had at acquisition (a reviewer
    change or a lead's recovery reset) is not a change.
    """
    acquisition: sqlite3.Row | None = db.execute(
        """SELECT id,data FROM events WHERE thread_id=?
           AND type IN ('claim','claim.taken_over','claim.reclaimed')
           ORDER BY id DESC LIMIT 1""",
        (task,),
    ).fetchone()
    if acquisition is None or json.loads(acquisition["data"]).get("claim_id") != old_id:
        raise ClaimChanged()
    routed = db.execute(
        """SELECT json_extract(data,'$.team') AS team FROM events WHERE thread_id=? AND id<?
           AND type IN ('task.create','task.assign','task.move') ORDER BY id DESC LIMIT 1""",
        (task, acquisition["id"]),
    ).fetchone()
    # Without a routing record every later assignment counts as a change.
    changed = db.execute(
        """SELECT 1 FROM events WHERE thread_id=:task AND id>:acquired
           AND (type='claim.released' OR (type='task.assign' AND (:unknown
                OR json_extract(data,'$.builder') IS NOT :holder OR json_extract(data,'$.team') IS NOT :team)))
           LIMIT 1""",
        {"task": task, "acquired": acquisition["id"], "unknown": routed is None, "holder": holder,
         "team": routed["team"] if routed is not None else None},
    ).fetchone()
    if changed:
        raise ClaimChanged()
    return acquisition


def _limits(db: sqlite3.Connection, task: sqlite3.Row, acquisition: int, old_id: str, now: float) -> None:
    """Refuse a reclaim past the age or count limit; a lead's recovery reset restarts both."""
    stale = db.execute(
        """SELECT data FROM events WHERE thread_id=? AND id>? AND type='claim.stale'
           ORDER BY id DESC LIMIT 1""",
        (task["id"], acquisition),
    ).fetchone()
    data = json.loads(stale["data"]) if stale is not None else {}
    deadline = data.get("lease_until")
    if (data.get("claim_id") != old_id or isinstance(deadline, bool)
            or not isinstance(deadline, (int, float)) or now < deadline):
        raise NotAllowed(reason="stale_too_old")
    reset = db.execute(
        """SELECT id,created_at FROM events WHERE thread_id=? AND type='task.assign'
           AND json_extract(data,'$.recovery')='reset' ORDER BY id DESC LIMIT 1""",
        (task["id"],),
    ).fetchone()
    # A reset during this stale period measures the age from the reset instead of the lease deadline.
    since = max(deadline, reset["created_at"]) if reset is not None and reset["id"] > acquisition else deadline
    if now - since >= _MAX_STALE_SECONDS:
        raise NotAllowed(reason="stale_too_old")
    cycle = max(task["review_request_id"] or 0, reset["id"] if reset is not None else 0)
    attempts = db.execute(
        """SELECT id FROM events WHERE thread_id=? AND id>?
           AND type='claim.reclaimed' ORDER BY id DESC LIMIT ?""",
        (task["id"], cycle, _MAX_RECLAIMS),
    ).fetchall()
    if len(attempts) == _MAX_RECLAIMS:
        raise NotAllowed(reason="reclaim_limit")


def _check_other_claim(db: sqlite3.Connection, task: int, actor: str, now: float) -> None:
    other = db.execute(
        """SELECT 1 FROM claims JOIN tasks ON tasks.id=claims.task_id
           WHERE claims.superseded=0 AND claims.agent=? AND tasks.id<>?
           AND (claims.lease_until>? OR
                (claims.lease_until IS NULL AND tasks.state IN ('in_review','blocked_owner','passed_review')))
           LIMIT 1""",
        (actor, task, now),
    ).fetchone()
    if other:
        raise NotAllowed(reason="holds_claim")


def reclaim(
    store: "Store", actor: str, task_id: str, worktree: str | Path, *,
    from_claim: str, proof: Session, cause: str | None, opencode_chat: str | None,
) -> tuple[Claim, Session]:
    """Recover one expired claim, returning the replacement selector only to its caller."""
    if store.authenticate(proof).name != actor:
        raise NotAllowed()
    path = _canonical(worktree)
    prepared = store_repo.checkout_preflight(store, actor, task_id, None, path, public=True)
    with store._thread_write(actor, task_id, proof=proof) as (task, now):
        db = store._db
        old = store._current_claim(task)
        if (task["state"] != "stale" or task["resume_state"] not in ("building", "fixing")
                or old is None or from_claim != f"c-{old['id']}"
                or old["agent"] != actor or task["builder"] != actor):
            raise ClaimChanged()
        if path != old["worktree"]:
            raise ClaimChanged()
        acquisition = _acquisition(db, task["id"], from_claim, actor)
        _limits(db, task, acquisition["id"], from_claim, now)
        _check_other_claim(db, task["id"], actor, now)
        try:
            store_eligibility.check(db, actor, task["channel"], task["team"], task["reviewer"], claiming=task["id"])
        except NotInTeam:
            raise store_roles.membership_refusal(db, task, actor, "builder") from None
        store_eligibility.check_files(
            db, task["channel"], json.loads(task["owned_files"]), exclude=task["id"], reservations_only=True,
        )
        store._check_worktree_available(path, except_claim=old["id"])
        checkout = store_repo.require_checkout(
            db, task["channel"], path, prepared, monotonic() + store_repo.FENCE_SECONDS,
            public=True, commit=True,
        )
        if checkout is None or checkout.head is None:
            raise ClaimChanged()

        # A cause links this event in the thread. It is never used to replay a private result.
        cause_number, _ = store._cause(task, actor, "claim.reclaimed", cause, {})
        new_proof = store._replace_session(proof, store._agent(actor).kind, now, path, opencode_chat)
        db.execute("UPDATE claims SET superseded=1 WHERE id=?", (old["id"],))
        task = store._set_state(task, transition(task["state"], "reclaim", resume_state=task["resume_state"]))
        claim = store._new_claim(task, actor, path, now)
        data: dict[str, EventValue] = {**store._claim_data(claim), "reclaimed_from": from_claim, "head": checkout.head}
        if json.loads(acquisition["data"]).get("generated"):
            data["generated"] = True
        store._append(task, "claim.reclaimed", actor, now, data, cause=cause_number)
        return claim, new_proof
