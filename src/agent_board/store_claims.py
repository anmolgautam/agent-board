"""Claims on tasks: taking, checking, expiring and ending them."""

from abc import abstractmethod
from collections.abc import Sequence
from contextlib import AbstractContextManager
import json
from pathlib import Path
import sqlite3
from typing import cast

from . import store_eligibility, store_reclaim, store_repo, store_roles, store_threads, store_transfer
from .errors import (
    AlreadyClaimed, CauseReused, ClaimLost, InvalidInput, NoClaim, NotFound, NotInTeam, WorktreeInUse, WorktreeMismatch,
)
from .states import closed_states_json, is_closed, lease_runs, transition
from .store_common import MAX_PAGE_SIZE, _canonical, _limit, _new_id, worktree_contains
from .store_identity import IdentityStore, Session
from .store_records import Claim, Event, EventValue

LEASE_SECONDS = 600


class ClaimStore(IdentityStore):
    """Claim operations sharing the task store's transactions.

    ``Store`` is the only subclass. Helpers shared with these methods take a whole ``Store``, which is what
    the ignored argument types are about.
    """

    @property
    @abstractmethod
    def _ended_claims(self) -> list[Claim]: ...

    @abstractmethod
    def _task(self, number: int) -> sqlite3.Row: ...

    @abstractmethod
    def _append(
        self, task: sqlite3.Row, kind: str, author: str | None, now: float,
        data: dict[str, EventValue], *, cause: int | None = None, text: Sequence[str] = (),
        targets: Sequence[str] | None = None,
    ) -> Event: ...

    @abstractmethod
    def _cause(
        self, task: sqlite3.Row, actor: str, action: str, cause: str | None,
        payload: dict[str, EventValue],
    ) -> tuple[int | None, Event | None]: ...

    @abstractmethod
    def _record_result(self, actor: str, event: Event, cause: int | None) -> Event: ...

    @abstractmethod
    def _set_state(self, task: sqlite3.Row, state: str, *, resume_state: str | None = None) -> sqlite3.Row: ...

    @abstractmethod
    def _thread_write(
        self, actor: str, task_id: str | None = None, *,
        ready_channel: str | None = None, decision_id: str | None = None, question_id: str | None = None,
        discussion: bool = False, proof: Session | None = None,
    ) -> AbstractContextManager[tuple[sqlite3.Row, float]]: ...

    def _current_claim(self, task: sqlite3.Row) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._db.execute(
            "SELECT * FROM claims WHERE task_id = ? AND superseded = 0", (task["id"],),
        ).fetchone()
        return row

    @staticmethod
    def _claim_record(row: sqlite3.Row) -> Claim:
        return Claim(
            f"c-{row['id']}", f"T{row['task_id']}", row["agent"], row["worktree"], row["lease_until"],
        )

    @staticmethod
    def _claim_data(claim: Claim) -> dict[str, EventValue]:
        return {
            "claim_id": claim.id, "agent": claim.agent, "worktree": claim.worktree,
            "lease_until": claim.lease_until,
        }

    @staticmethod
    def _claim_from_event(event: Event) -> Claim:
        return Claim(
            cast(str, event.data["claim_id"]), cast(str, event.task_id), cast(str, event.data["agent"]),
            cast(str, event.data["worktree"]), cast(float, event.data["lease_until"]),
        )

    def _new_claim(self, task: sqlite3.Row, actor: str, worktree: str, now: float) -> Claim:
        deadline = now + LEASE_SECONDS
        number = _new_id(self._db.execute(
            "INSERT INTO claims(task_id, agent, worktree, lease_until) VALUES (?, ?, ?, ?)",
            (task["id"], actor, worktree, deadline),
        ))
        return Claim(f"c-{number}", f"T{task['id']}", actor, worktree, deadline)

    def _set_lease(self, task: sqlite3.Row, now: float, *, seconds: int = LEASE_SECONDS) -> None:
        self._db.execute(
            "UPDATE claims SET lease_until = ? WHERE task_id = ? AND superseded = 0",
            (now + seconds if lease_runs(task["state"]) else None, task["id"]),
        )

    def _verify_resume_worktree(self, actor: str, cwd: str | Path | None, now: float) -> None:
        checkout = Path(_canonical(cwd)) if cwd is not None else None
        worktrees = self._db.execute("""
            SELECT claims.worktree FROM claims JOIN tasks ON tasks.id = claims.task_id
            WHERE claims.superseded = 0 AND claims.agent = ?
            AND tasks.state IN ('building', 'fixing') AND claims.lease_until > ?
        """, (actor, now))
        required = False
        for row in worktrees:
            if checkout is not None and worktree_contains(row["worktree"], checkout):
                return
            required = True
        if required:
            raise WorktreeMismatch()

    def _check_worktree_available(self, worktree: str, *, except_claim: int | None = None) -> None:
        worktrees = self._db.execute("""
            SELECT claims.worktree FROM claims JOIN tasks ON tasks.id = claims.task_id
            WHERE claims.superseded=0 AND tasks.state NOT IN (SELECT value FROM json_each(?))
              AND (? IS NULL OR claims.id<>?)
        """, (closed_states_json(), except_claim, except_claim))
        if any(store_repo.worktrees_overlap(row["worktree"], worktree) for row in worktrees):
            raise WorktreeInUse()

    def _retire_claim(
        self, task: sqlite3.Row, row: sqlite3.Row, now: float, *, replacement: tuple[str, str] | None = None,
    ) -> None:
        claim = self._claim_record(row)
        self._db.execute("UPDATE claims SET superseded=1, lease_until=NULL WHERE id=?", (row["id"],))
        if replacement is None:
            self._append(task, "claim.lost", None, now, {"claim_id": claim.id, "agent": claim.agent}, targets=(claim.agent,))
        else:
            agent, checkout = replacement
            self._append(task, "claim.lost", None, now, {"claim_id": claim.id, "replacement_agent": agent, "replacement_worktree": checkout})
        if not any(end.id == claim.id for end in self._ended_claims):
            self._ended_claims.append(claim)

    def _expired_claim(self, task: sqlite3.Row, now: float) -> sqlite3.Row | None:
        if lease_runs(task["state"]):
            claim = self._current_claim(task)
            if claim is not None and claim["lease_until"] is not None and now >= claim["lease_until"]:
                return claim
        return None

    def _visible_state(self, task: sqlite3.Row, now: float) -> str:
        return "stale" if self._expired_claim(task, now) is not None else str(task["state"])

    def _expire(self, task: sqlite3.Row, now: float) -> sqlite3.Row:
        claim = self._expired_claim(task, now)
        if claim is None:
            return task

        previous = task["state"]
        task = self._set_state(task, transition(previous, "expire"), resume_state=previous)
        self._set_lease(task, now)
        ended = self._claim_record(claim)
        self._append(task, "state.stale", None, now, self._claim_data(ended))
        self._ended_claims.append(ended)
        return task

    def _require_claim(
        self, task: sqlite3.Row, *, actor: str | None, claim_id: str | None,
    ) -> sqlite3.Row:
        claim = self._current_claim(task)
        if (
            claim is not None and task["state"] != "stale" and not is_closed(task["state"])
            and (actor is None or actor == claim["agent"])
            and (claim_id == f"c-{claim['id']}" or (actor is None and claim_id is None))
        ):
            return claim
        if claim is not None and not is_closed(task["state"]):
            originally_held = self._db.execute(
                """SELECT 1 FROM claims WHERE task_id = ? AND superseded = 1
                   AND (? IS NULL OR 'c-' || id = ?) AND (? IS NULL OR agent = ?) LIMIT 1""",
                (task["id"], claim_id, claim_id, actor, actor),
            ).fetchone()
            if originally_held:
                raise ClaimLost(agent=claim["agent"], worktree=claim["worktree"])
        raise ClaimLost()

    def _renew_if_held(self, task: sqlite3.Row, actor: str, claim_id: str | None, now: float) -> None:
        if claim_id is None:
            return
        try:
            self._require_claim(task, actor=actor, claim_id=claim_id)
        except ClaimLost:
            return
        self._set_lease(task, now)

    def claim(
        self, actor: str, task_id: str | None = None, *,
        worktree: str | Path, ready_channel: str | None = None, cause: str | None = None, public: bool = False,
        generated: bool = False, proof: Session | None = None,
    ) -> Claim:
        """Claim a named task or the oldest ready task assigned to this builder in a channel."""
        if (task_id is None) == (ready_channel is None):
            raise InvalidInput("Specify a task or a ready channel", why="task_or_channel")
        if cause is not None and task_id is None:
            raise InvalidInput("A caused claim must name its task", why="cause_needs_task")
        path = _canonical(worktree)
        prepared = store_repo.checkout_preflight(self, actor, task_id, ready_channel, path, public=public)  # type: ignore[arg-type]
        continuation = store_transfer.prepare_continuation(self, actor, task_id, ready_channel, path)  # type: ignore[arg-type]
        with self._thread_write(actor, task_id, ready_channel=ready_channel, proof=proof) as (task, now):
            payload: dict[str, EventValue] = {"worktree": path}
            if generated:
                payload["generated"] = True
            cause_number, saved = self._cause(task, actor, "claim", cause, payload)
            if saved is not None:
                if bool(saved.data.get("generated")) != generated:
                    raise CauseReused()
                return self._claim_from_event(saved)
            store_repo.validate_acquisition(self._db, task, actor, path, prepared, cause_number,
                                            public=public, generated=generated)
            if task["state"] not in {"ready", "stale"} and not is_closed(task["state"]) and self._current_claim(task) is not None:
                raise AlreadyClaimed()
            try:
                store_eligibility.check(self._db, actor, task["channel"], task["team"], task["reviewer"],
                                        named=task["builder"], first=True, claiming=task["id"])
            except NotInTeam:
                raise store_roles.membership_refusal(self._db, task, actor, "builder") from None
            store_eligibility.check_files(self._db, task["channel"], json.loads(task["owned_files"]),
                                          exclude=task["id"], reservations_only=True)
            state = transition(task["state"], "claim")
            base = store_transfer.fence_continuation(self, task, path, continuation)  # type: ignore[arg-type]
            if base is not None:
                payload["base"] = base
            if task["review_request_id"] and self._db.execute(
                "SELECT 1 FROM verdicts WHERE request_id=? AND result='findings'", (task["review_request_id"],)
            ).fetchone():
                state = "fixing"
            self._check_worktree_available(path)
            self._db.execute(
                "UPDATE tasks SET builder = ?, worktree = ?, state = ? WHERE id = ?",
                (actor, path, state, task["id"]),
            )
            task = self._task(task["id"])
            claim = self._new_claim(task, actor, path, now)
            event = self._append(task, "claim", actor, now, {**self._claim_data(claim), **payload}, cause=cause_number)
            self._record_result(actor, event, cause_number)
            return claim

    def renew(self, actor: str, task_id: str, claim_id: str) -> Claim:
        """Refresh the matching claim's lease if the task is in an editing state."""
        with self._thread_write(actor, task_id) as (task, now):
            claim = self._claim_record(self._require_claim(task, actor=actor, claim_id=claim_id))
            self._set_lease(task, now)
            lease_until = now + LEASE_SECONDS if lease_runs(task["state"]) else None
            return Claim(claim.id, claim.task_id, claim.agent, claim.worktree, lease_until)

    def claim_check(self, actor: str, task_id: str, claim_id: str) -> Claim:
        """Check the resume claim and refresh its editing lease, or report its replacement."""
        try:
            return self.renew(actor, task_id, claim_id)
        except NotFound as error:
            raise ClaimLost() from error

    def claim_status(self, actor: str, task_id: str, claim_id: str | None) -> Claim:
        """Inspect a saved claim without renewing it, or report a former claim's replacement."""
        with self._read() as now:
            self._agent(actor)
            try:
                task = store_threads.lookup(self, actor, task_id, discussion=False)  # type: ignore[arg-type]
            except NotFound as error:
                raise ClaimLost() from error
            if claim_id is None:
                recorded = self._db.execute(
                    """SELECT 1 FROM claims WHERE task_id = ? AND agent = ?
                       AND (superseded = 1 OR ? OR lease_until <= ?)
                       LIMIT 1""", (task["id"], actor, task["state"] == "stale" or is_closed(task["state"]), now),
                ).fetchone()
                if recorded is None:
                    raise NoClaim()
            if self._expired_claim(task, now) is not None:
                raise ClaimLost()
            return self._claim_record(self._require_claim(task, actor=actor, claim_id=claim_id))

    def task_reclaim(
        self, actor: str, task_id: str, worktree: str | Path, *,
        from_claim: str, proof: Session, cause: str | None = None, opencode_chat: str | None = None,
    ) -> tuple[Claim, Session]:
        """Atomically replace a stale builder claim and the builder's window."""
        return store_reclaim.reclaim(self, actor, task_id, worktree, from_claim=from_claim, proof=proof, cause=cause,  # type: ignore[arg-type]
                                     opencode_chat=opencode_chat)

    def takeover(
        self, actor: str, task_id: str, worktree: str | Path, *, cause: str | None = None, from_claim: str | None = None,
        base: str | None = None, target_head: str | None = None, public: bool = False,
        generated: bool = False, proof: Session | None = None,
    ) -> Claim:
        """Supersede a stale claim and resume editing with a different builder and worktree."""
        return store_transfer.takeover(self, actor, task_id, worktree, cause=cause, from_claim=from_claim,  # type: ignore[arg-type]
                                       base=base, target_head=target_head, public=public, generated=generated, proof=proof)

    def expire_due(self, limit: int = MAX_PAGE_SIZE) -> int:
        """Expire up to 50 due editing claims in one transaction and return the count."""
        size = _limit(limit)
        with self._write() as now:
            # Q-185's tasks_by_state made SQLite sort all active tasks. Start from claims_due in lease order.
            tasks = self._db.execute(
                """SELECT tasks.* FROM claims CROSS JOIN tasks ON tasks.id = claims.task_id
                   WHERE claims.superseded = 0 AND claims.lease_until <= ?
                   AND tasks.state IN ('building', 'fixing')
                   ORDER BY claims.lease_until, claims.id LIMIT ?""",
                (now, size),
            ).fetchall()
            for task in tasks:
                self._expire(task, now)
            return len(tasks)
