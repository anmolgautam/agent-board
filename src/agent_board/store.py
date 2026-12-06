"""SQLite storage for the Agent Board pilot."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from threading import RLock
from time import monotonic
from typing import cast

from . import store_reclaim, store_repo, store_transfer
from .store_repo import Repository
from . import store_actions
from . import store_discussion, store_eligibility, store_pickup, store_pickup_action, store_roles, store_tasks, store_threads
from .clock import Clock, RealClock
from .errors import (
    AlreadyClaimed, BoardError, BranchRequired, CauseReused, ClaimLost, InvalidInput, InvalidTransition,
    NoClaim, NoReviewer, NotAllowed, NotFound, NotGitRoot, StaleVerdict,
    StalePass, TooLarge, WorktreeInUse, WorktreeMismatch, WrongBranch, WrongRepo, explain_not_allowed,
)
from .store_common import (
    MAX_BRIEF_BYTES as MAX_BRIEF_BYTES, MAX_MESSAGE_BYTES as MAX_MESSAGE_BYTES,
    MAX_PAGE_SIZE as MAX_PAGE_SIZE, _canonical, _check_message, _check_sequence, _check_text,
    thread_subject, _id_number, _limit, _new_id, _translate_busy, worktree_contains,
)
from .store_identity import Agent as Agent, IdentityStore, Session
from .store_records import (
    Claim as Claim, Decision as Decision, Event as Event, EventValue as EventValue,
    Handoff as Handoff, MoveSnapshot, Question as Question, Startup, TaskOverview, TaskSummary as TaskSummary,
    read_events, same_commit, stored_event_type,
)
from .store_migrate import initialize
from . import store_sidebar
from .store_sidebar import PendingItem
from .states import closed_states_json, is_closed, lease_runs, transition

LEASE_SECONDS = 600
FINDINGS_GRACE_SECONDS = 1800
_OWNER = "owner"
_COORDINATOR = "coordinator"
_MENTION = store_actions.TASK_MENTION
_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
_PULL_URL = re.compile(r"https://github\.com/[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/(?!\.{1,2}/)[A-Za-z0-9_.-]+/pull/[1-9][0-9]*/?")


def _merge_git(git_dir: str, deadline: float, *args: str) -> str:
    return store_repo.git(Path(git_dir), "--no-replace-objects", "--no-lazy-fetch", f"--git-dir={git_dir}", *args, deadline=deadline)


def _resolve_merge_commit(git_dir: str, commit: str, deadline: float) -> str:
    resolved = _merge_git(git_dir, deadline, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}")
    # rev-parse can resolve a ref name or peel a tag. Require matching object IDs.
    if not resolved.startswith(commit):
        raise NotGitRoot()
    return resolved


def _integration_tip(git_dir: str, deadline: float) -> str:
    origin_head = ""
    with suppress(NotGitRoot):
        origin_head = _merge_git(git_dir, deadline, "symbolic-ref", "--quiet", "--", "refs/remotes/origin/HEAD")
    for ref in (origin_head, "refs/heads/main", "refs/heads/master"):
        if ref:
            with suppress(NotGitRoot):
                tip = _merge_git(git_dir, deadline, "show-ref", "--verify", "--hash", "--", ref)
                return _resolve_merge_commit(git_dir, tip, deadline)
    raise BranchRequired("Cannot resolve an integration branch in the attached repository")


def _verified_merge(git_dir: str, reviewed: str, merged: str, deadline: float) -> str:
    try:
        head = _resolve_merge_commit(git_dir, reviewed, deadline)
        commit = _resolve_merge_commit(git_dir, merged, deadline)
        _merge_git(git_dir, deadline, "merge-base", "--is-ancestor", head, commit)
    except NotGitRoot:
        raise InvalidInput("Cannot verify merge ancestry in the attached repository") from None
    tip = _integration_tip(git_dir, deadline)
    try:
        _merge_git(git_dir, deadline, "merge-base", "--is-ancestor", commit, tip)
    except NotGitRoot:
        raise WrongBranch("Cannot verify the merge commit is reachable from the integration branch") from None
    return commit


def open_read_connection(path: str | Path, *, busy_timeout: float = 5.0) -> sqlite3.Connection:
    """Open an existing Store database on its owning reader thread without running migrations."""
    with _translate_busy():
        db = sqlite3.connect(
            f"{Path(path).resolve().as_uri()}?mode=ro",
            uri=True, timeout=busy_timeout, isolation_level=None,
        )
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            db.close()
            raise
    return db


class Store(IdentityStore):
    """One SQLite connection, with serialized transactions and an injectable clock."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Clock | None = None,
        busy_timeout: float = 5.0,
        on_claim_end: Callable[[Claim], None] | None = None,
    ) -> None:
        self._clock = clock if clock is not None else RealClock()
        self._event_fault: Callable[[str], None] | None = None
        self._lock = RLock()
        self._on_claim_end = on_claim_end
        self._ended_claims: list[Claim] = []
        self._written: list[store_pickup.Written] = []
        with _translate_busy():
            self._db = sqlite3.connect(
                path, timeout=busy_timeout, isolation_level=None, check_same_thread=False,
            )
            try:
                self._db.row_factory = sqlite3.Row
                initialize(self._db, Path(path), self._clock.now())
                store_actions.install(self._db)
            except (sqlite3.Error, BoardError):
                self._db.close()
                raise

    def close(self) -> None:
        """Close the store's connection."""
        with self._lock:
            self._db.close()

    @contextmanager
    def _write(self) -> Iterator[float]:
        with _translate_busy(), self._lock:
            try:
                with self._db:
                    self._db.execute("BEGIN IMMEDIATE")
                    now = self._clock.now()
                    yield now
                    if self._written:
                        store_pickup.reconcile(self._db, self._written, now)
                ended = tuple(self._ended_claims)
            finally:
                self._ended_claims.clear()
                self._written.clear()
        if self._on_claim_end is not None:
            for claim in ended:
                self._on_claim_end(claim)

    def _require_role(self, actor: str, *allowed: str | None) -> None:
        if actor not in allowed:
            raise NotAllowed("Identity cannot perform this action")
        self._agent(actor)

    def _task(self, number: int) -> sqlite3.Row:
        row: sqlite3.Row | None = self._db.execute("SELECT tasks.*, 'task' AS kind FROM tasks WHERE id = ?", (number,)).fetchone()
        if row is None:
            raise NotFound("Unknown task")
        return row

    def _event(self, number: int) -> Event:
        return self._events([number])[0]

    def _events(self, numbers: Sequence[int]) -> list[Event]:
        return read_events(self._db, numbers)

    def _append(
        self, task: sqlite3.Row, kind: str, author: str | None, now: float,
        data: dict[str, EventValue], *, cause: int | None = None, text: Sequence[str] = (),
        targets: Sequence[str] | None = None,
    ) -> Event:
        if task["kind"] == "room":
            recipients = store_threads.room_recipients(self._db, task["channel"], text)
            recipients.update(targets or ())
            addressed = store_actions.room_mentions(self._db, task["channel"], text) if kind == "post" else set()
        else:
            recipients = set(targets) if targets is not None else self._recipients(task, kind)
            addressed = self._mentioned(task["channel"], text)
            recipients.update(addressed)
            recipients.intersection_update(store_threads.task_recipients(self._db, task["channel"], recipients))
        if kind == "post":
            data = {**data, "mentions": sorted(n for n in addressed & recipients if n is not None and n != author)}
        return self._write_event(task["id"], kind, author, task["state"], now, data, recipients, cause=cause)

    def _write_event(
        self, thread_id: int, kind: str, author: str | None, state: str, now: float,
        data: dict[str, EventValue], recipients: set[str | None], *, cause: int | None = None,
    ) -> Event:
        number = _new_id(self._db.execute(
            """INSERT INTO events(thread_id, type, author, state, created_at, cause, data)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (thread_id, stored_event_type(kind), author, state, now, cause, json.dumps(data)),
        ))
        if self._event_fault is not None:
            self._event_fault(f"e-{number}")
        self._db.executemany(
            "INSERT INTO inbox(agent, event_id) VALUES (?, ?)",
            ((name, number) for name in sorted(name for name in recipients if name is not None and name != author)),
        )
        self._written.append((number, thread_id))
        return self._event(number)

    def _recipients(self, task: sqlite3.Row, kind: str) -> set[str | None]:
        recipients = {row["author"] for row in self._db.execute(
            "SELECT DISTINCT author FROM events WHERE thread_id = ? AND type IN ('task.create', 'post')",
            (task["id"],),
        )} | {task["builder"], task["reviewer"]}
        if kind == "task.create":
            recipients.update(store_roles.task_targets(self._db, task))
        if kind == "verdict" and task["state"] == "passed_review":
            recipients.add(self._coordinator(task["channel"]))
        if kind == "pr.opened":
            recipients.add(self._coordinator(task["channel"]))
        if kind == "state.stale":
            team = task["team"]
            holder = store_roles.team_slot(self._db, task["channel"], team)["holder"] if team else None
            recipients.add(holder or self._coordinator(task["channel"]))
        return recipients

    def _mentioned(self, channel: str, text: Sequence[str]) -> set[str | None]:
        recipients: set[str | None] = set()
        mentions = {mention.lower() for value in text for mention in _MENTION.findall(value)}
        if _COORDINATOR in mentions:
            mentions.remove(_COORDINATOR)
            recipients.add(self._coordinator(channel))
        names = sorted(mentions)
        batch_size = self._db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        for start in range(0, len(names), batch_size):
            batch = names[start:start + batch_size]
            placeholders = ", ".join("?" for _ in batch)
            recipients.update(
                row["name"] for row in self._db.execute(
                    f"SELECT name FROM agents WHERE name IN ({placeholders})", batch,
                )
            )
        return recipients

    def _cause(
        self, task: sqlite3.Row, actor: str, action: str, cause: str | None,
        payload: dict[str, EventValue],
    ) -> tuple[int | None, Event | None]:
        if cause is None:
            return None, None
        number = _id_number(cause, "e-")
        source = self._db.execute("SELECT thread_id FROM events WHERE id = ?", (number,)).fetchone()
        if source is None:
            raise NotFound("Unknown cause event")
        if source["thread_id"] != task["id"]:
            raise InvalidInput("Cause belongs to a different task")
        saved = self._saved_result(actor, action, number)
        if saved is not None:
            self._check_replay(saved, payload)
        return number, saved

    def _check_replay(self, saved: Event, payload: dict[str, EventValue]) -> None:
        for key, value in payload.items():
            if key in saved.data:
                previous = saved.data[key]
            elif key == "findings" and saved.type == "verdict":
                previous = []
            elif key == "into" and saved.type == "task.done" and saved.task_id:
                previous = self._db.execute(
                    "SELECT branch FROM tasks JOIN channels USING(channel) WHERE id=?",
                    (_id_number(saved.task_id, "T"),),
                ).fetchone()[0]
            else:
                raise CauseReused()
            if previous != value:
                raise CauseReused()

    def _saved_result(self, actor: str, action: str, cause: int) -> Event | None:
        existing = self._db.execute(
            "SELECT result_event_id FROM action_results WHERE agent = ? AND cause = ? AND action = ?",
            (actor, cause, stored_event_type(action)),
        ).fetchone()
        return self._event(existing["result_event_id"]) if existing else None

    def _record_result(self, actor: str, event: Event, cause: int | None) -> Event:
        if cause is not None:
            self._db.execute(
                "INSERT INTO action_results(agent, cause, action, result_event_id) VALUES (?, ?, ?, ?)",
                (actor, cause, stored_event_type(event.type), _id_number(event.id, "e-")),
            )
        return event

    def up(self, name: str | None, kind: str | None, channel: str, repository: Repository, *,
           branch: str | None = None, proof: Session | None = None) -> Startup:
        """Bind one channel, join the caller and fill its empty lead slot atomically."""
        candidate = store_repo.working_branch(repository, branch, deadline=monotonic() + store_repo.PREFLIGHT_SECONDS)
        return store_repo.up(self, name, kind, channel, repository, branch, proof, candidate)

    def control_lead(self) -> tuple[str, str | None] | None:
        """Read the board control channel and its current lead together."""
        with self._read():
            row = self._db.execute(
                "SELECT channel,lead FROM board_control JOIN channels USING (channel) WHERE singleton=1"
            ).fetchone()
            return (row["channel"], row["lead"]) if row is not None else None

    def authorize_down(self, actor: str) -> None:
        """Require the current control channel lead before stopping the board."""
        control = self.control_lead()
        if control is None:
            raise NotAllowed()
        if control[1] != actor:
            raise NotAllowed(control_channel=control[0])

    def coordinator(self, channel: str) -> str | None:
        """Read the channel lead."""
        with self._read():
            return self._coordinator(channel)

    def _coordinator(self, channel: str) -> str | None:
        return store_roles.lead(self._db, channel)

    def _require_coordinator(self, actor: str, channel: str) -> None:
        with explain_not_allowed("not_lead"):
            self._require_role(actor, self._coordinator(channel))

    def coordinator_take(self, actor: str, channel: str, *, replace: bool = False, expect: str | None = None) -> str:
        """Take the lead slot using the coordinator command alias."""
        return self.lead_take(actor, channel, replace=replace, expect=expect).holder

    def coordinator_take_status(self, actor: str, channel: str, *, replace: bool = False,
                                expect: str | None = None) -> bool:
        """Take the channel lead and report whether the caller already held it."""
        return self.lead_take(actor, channel, replace=replace, expect=expect).already_held

    def lead_take(self, actor: str, channel: str, *, replace: bool = False,
                  expect: str | None = None) -> store_roles.Role:
        """Take the lead slot or replace its expected generation."""
        return store_roles.take(self, actor, channel, None, replace, expect)

    def team_take(self, actor: str, channel: str, team: str, *, replace: bool = False,
                  expect: str | None = None) -> store_roles.Role:
        """Take a coordinator slot in the caller's team."""
        return store_roles.take(self, actor, channel, team, replace, expect)

    def team_create(self, actor: str, channel: str, team: str) -> None:
        """Create a named team as the channel lead."""
        store_roles.create(self, actor, channel, team)

    def create_task(self, actor: str, channel: str, brief: str, *, builder: str | None = None,
                    reviewer: str | None = None, owned_files: Sequence[str] = (), team: str | None = None,
                    group: str | None = None, brief_path: str | None = None) -> Event:
        """Create a task in a team the caller manages."""
        return store_tasks.create(self, actor, channel, brief, builder, reviewer, owned_files, team, group, brief_path)

    def task_cancel(self, actor: str, task_id: str, reason: str, *, cause: str | None = None) -> Event:
        """Close an unfinished task managed by the caller and record the reason."""
        return store_tasks.cancel(self, actor, task_id, reason, cause)

    def task_assign(self, actor: str, task_id: str, *, builder: str | None = None,
                    reviewer: str | None = None, team: str | None = None, claim_id: str | None = None) -> Event:
        """Assign or route a task under its current binding."""
        return store_tasks.assign(self, actor, task_id, builder, reviewer, team, claim_id)

    def move_snapshot(self, actor: str, task_id: str) -> MoveSnapshot:
        """Observe the state, claim and team a lead proposes to move."""
        with explain_not_allowed("not_lead"), self._task_view(actor, task_id, None, True) as (task, now):
            self._require_coordinator(actor, task["channel"])
            current = self._current_claim(task)
            previous = store_threads.last_move_id(self._db, task["id"])
            return MoveSnapshot(self._visible_state(task, now), f"c-{current['id']}" if current else None,
                                task["team"], previous)

    def task_move(
        self, actor: str, task_id: str, *, team: str, cause: str, builder: str | None = None,
        reviewer: str | None = None, expected: MoveSnapshot | None = None, proof: Session | None = None,
    ) -> Event:
        """Move a task on behalf of the channel lead, fencing the observed assignment."""
        snapshot = expected if expected is not None else self.move_snapshot(actor, task_id)
        return store_tasks.move(self, actor, task_id, team, builder, reviewer, cause, snapshot, proof)

    def task_next(self, actor: str, *, channel: str | None = None) -> list[TaskSummary]:
        """Return up to twenty eligible tasks, prioritizing the caller's named assignments."""
        with self._read():
            if self._agent(actor).kind == "owner":
                raise NotAllowed()
            return [self._summary(row, row["state"]) for row in store_eligibility.ready(self._db, actor, channel, 20)]

    def unrouted_tasks(self, actor: str, channel: str, *, before: str | None = None) -> list[TaskOverview]:
        """Read one lead-only page of unrouted tasks."""
        return store_tasks.unrouted(self, actor, channel, before)

    @staticmethod
    def _summary(row: sqlite3.Row, state: str) -> TaskSummary:
        return store_sidebar.task_summary(row, state)

    def list_channels(self, actor: str, *, limit: int = MAX_PAGE_SIZE) -> list[str]:
        """List sorted memberships, including all active channels for the owner."""
        size = _limit(limit)
        with _translate_busy(), self._lock:
            agent = self._agent(actor)
            if actor != _OWNER:
                return sorted(set(agent.channels))[:size]
            return [row["channel"] for row in self._db.execute("""
                SELECT channel FROM tasks UNION SELECT channel FROM channels
                UNION SELECT value AS channel FROM agents, json_each(agents.channels)
                ORDER BY channel LIMIT ?
            """, (size,))]

    @contextmanager
    def _read(self) -> Iterator[float]:
        with _translate_busy(), self._lock, self._db:
            self._db.execute("BEGIN")
            yield self._clock.now()

    def list_tasks(
        self, actor: str, channel: str, *, limit: int = MAX_PAGE_SIZE, snapshot: bool = False,
    ) -> list[TaskSummary]:
        """List the newest tasks in a channel the caller belongs to, or any channel as owner."""
        size = _limit(limit)
        with (self._read() if snapshot else self._write()) as now:
            agent = self._agent(actor)
            if actor != _OWNER and channel not in agent.channels:
                raise NotAllowed("Identity cannot list this channel")
            rows = self._db.execute(
                """SELECT tasks.*, (SELECT data FROM events
                                    WHERE thread_id = tasks.id AND type = 'task.create'
                                    ORDER BY id LIMIT 1) AS brief_event
                   FROM tasks WHERE channel = ? ORDER BY id DESC LIMIT ?""",
                (channel, size),
            ).fetchall()
            summaries: list[TaskSummary] = []
            for row in rows:
                state = self._visible_state(row, now) if snapshot else self._expire(row, now)["state"]
                summaries.append(self._summary(row, state))
            return summaries

    def task_overview(
        self, actor: str, *, channel: str | None = None, include_done: bool = False,
    ) -> list[TaskOverview]:
        """Read the newest tasks on the caller's channels with their open discussion counts."""
        return store_sidebar.task_overview(self, actor, channel=channel, include_done=include_done)

    def sidebar_rooms(self, channels: Sequence[str]) -> dict[str, str]:
        """Read up to one page of channel-to-room links for the owner sidebar."""
        with self._read():
            return store_sidebar.sidebar_rooms(self._db, store_threads.AllBoards(), channels)

    def sidebar_tasks(self, channels: Sequence[str]) -> dict[str, list[TaskSummary]]:
        """Read bounded task pages for the owner without writing expiry events."""
        with self._read() as now:
            return store_sidebar.sidebar_tasks(self._db, store_threads.AllBoards(), channels, now=now)

    def sidebar_pending(self, channels: Sequence[str]) -> dict[str, tuple[str | None, list[PendingItem]]]:
        """Read the holders and pending sidebar links in a single snapshot."""
        with self._read():
            return store_sidebar.sidebar_pending(self._db, store_threads.AllBoards(), channels)

    def channel_pending(self, channel: str) -> tuple[str | None, list[Event]]:
        """Read the coordinator and newest open question or decision events for one channel."""
        with self._read():
            holder, pending = store_sidebar.sidebar_pending(self._db, store_threads.AllBoards(), (channel,))[channel]
            return holder, self._events([item.event_number for item in pending])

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

    def _new_claim(self, task: sqlite3.Row, actor: str, worktree: str, now: float) -> Claim:
        deadline = now + LEASE_SECONDS
        number = _new_id(self._db.execute(
            "INSERT INTO claims(task_id, agent, worktree, lease_until) VALUES (?, ?, ?, ?)",
            (task["id"], actor, worktree, deadline),
        ))
        return Claim(f"c-{number}", f"T{task['id']}", actor, worktree, deadline)

    def _set_state(
        self, task: sqlite3.Row, state: str, *, resume_state: str | None = None,
    ) -> sqlite3.Row:
        self._db.execute(
            "UPDATE tasks SET state = ?, resume_state = ? WHERE id = ?", (state, resume_state, task["id"]),
        )
        return self._task(task["id"])

    def _set_lease(self, task: sqlite3.Row, now: float, *, seconds: int = LEASE_SECONDS) -> None:
        self._db.execute(
            "UPDATE claims SET lease_until = ? WHERE task_id = ? AND superseded = 0",
            (now + seconds if lease_runs(task["state"]) else None, task["id"]),
        )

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

    def _select_thread(
        self, actor: str, task_id: str | None, ready_channel: str | None, decision_id: str | None, question_id: str | None,
        discussion: bool,
    ) -> sqlite3.Row:
        if question_id is not None:
            if question_id.startswith("DOC-"):
                task_id = question_id
            else:
                question = store_discussion.question_row(self, question_id)
                task_id = thread_subject(question["thread_kind"], question["thread_id"])
        if task_id is not None:
            return store_threads.lookup(self, actor, task_id, discussion=discussion)
        if decision_id is not None:
            decision = store_discussion.decision_row(self, decision_id)
            return store_threads.lookup(self, actor, f"T{decision['task_id']}", discussion=discussion)
        row = next(store_eligibility.ready(self._db, actor, ready_channel, 1), None)
        if row is None:
            raise NotFound("No assigned ready task in the channel")
        return row

    @contextmanager
    def _thread_write(
        self, actor: str, task_id: str | None = None, *,
        ready_channel: str | None = None, decision_id: str | None = None, question_id: str | None = None,
        discussion: bool = False, proof: Session | None = None,
    ) -> Iterator[tuple[sqlite3.Row, float]]:
        # Expiry belongs to the clock, even if the requested operation is refused.
        refusal: BoardError | None = None
        with self._write() as now:
            if proof is not None and self.authenticate(proof).name != actor:
                raise NotAllowed()
            self._agent(actor)
            task = self._select_thread(actor, task_id, ready_channel, decision_id, question_id, discussion)
            if task["kind"] == "task":
                task = self._expire(task, now)
            prior_ends = len(self._ended_claims)
            prior_writes = len(self._written)
            self._db.execute("SAVEPOINT task_action")
            try:
                yield task, now
            except BoardError as error:
                self._db.execute("ROLLBACK TO task_action")
                del self._ended_claims[prior_ends:]
                del self._written[prior_writes:]
                refusal = error
            self._db.execute("RELEASE task_action")
        if refusal is not None:
            raise refusal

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
            raise InvalidInput("Specify a task or a ready channel")
        if cause is not None and task_id is None:
            raise InvalidInput("A caused claim must name its task")
        path = _canonical(worktree)
        prepared = store_repo.checkout_preflight(self, actor, task_id, ready_channel, path, public=public)
        continuation = store_transfer.prepare_continuation(self, actor, task_id, ready_channel, path)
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
            store_eligibility.check(self._db, actor, task["channel"], task["team"], task["reviewer"],
                                    named=task["builder"], first=True)
            store_eligibility.check_files(self._db, task["channel"], json.loads(task["owned_files"]),
                                          exclude=task["id"], reservations_only=True)
            state = transition(task["state"], "claim")
            base = store_transfer.fence_continuation(self, task, path, continuation)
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
                task = store_threads.lookup(self, actor, task_id, discussion=False)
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

    def post(
        self, actor: str, task_id: str, text: str, *,
        cause: str | None = None, claim_id: str | None = None,
    ) -> Event:
        """Append a comment, including from an agent whose claim was lost."""
        _check_message(text)
        with self._thread_write(actor, task_id, discussion=True) as (task, now):
            payload: dict[str, EventValue] = {"text": text}
            cause_number, saved = self._cause(task, actor, "post", cause, payload)
            if saved is not None:
                return saved
            if task["kind"] == "task":
                self._renew_if_held(task, actor, claim_id, now)
            event = self._append(task, "post", actor, now, payload, cause=cause_number, text=(text,))
            return self._record_result(actor, event, cause_number)

    @contextmanager
    def _task_view(
        self, actor: str, task_id: str, claim_id: str | None, snapshot: bool, *, discussion: bool = False,
    ) -> Iterator[tuple[sqlite3.Row, float]]:
        if snapshot or (discussion and task_id.startswith(("R", "DOC-"))):
            with self._read() as now:
                self._agent(actor)
                yield store_threads.lookup(self, actor, task_id, discussion=discussion, reading=True), now
        else:
            with self._thread_write(actor, task_id) as (task, now):
                self._renew_if_held(task, actor, claim_id, now)
                yield task, now

    def read_thread(
        self, actor: str, task_id: str, *, limit: int = 20, before: str | None = None,
        claim_id: str | None = None, snapshot: bool = False,
    ) -> list[Event]:
        """Read the latest page in ascending order, optionally before an exclusive cursor."""
        with self._task_view(actor, task_id, claim_id, snapshot, discussion=True) as (task, _):
            return store_threads._thread_events(self._db, task["id"], limit=limit, before=before)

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

    @staticmethod
    def _inbox_filter(
        event_types: Sequence[str] | None, task_id: str | None = None,
    ) -> tuple[str, tuple[str | int, ...]]:
        if event_types is None and task_id is None:
            return "", ()
        condition = " AND EXISTS (SELECT 1 FROM events WHERE events.id = inbox.event_id"
        args: tuple[str | int, ...] = ()
        if task_id is not None:
            if not isinstance(task_id, str):
                raise InvalidInput()
            # Task, room and document subjects occupy the same numeric namespace.
            condition += " AND events.thread_id = (SELECT id FROM tasks WHERE id = ?)"
            args += (_id_number(task_id, "T"),)
        if event_types is not None:
            if not isinstance(event_types, Sequence) or isinstance(event_types, str):
                raise InvalidInput()
            if len(event_types) > MAX_PAGE_SIZE:
                raise TooLarge("Too many items", limit=MAX_PAGE_SIZE)
            if any(not isinstance(event_type, str) or not event_type.strip() for event_type in event_types):
                raise InvalidInput()
            _check_text(*event_types)
            condition += " AND events.type IN (SELECT value FROM json_each(?))"
            args += (json.dumps([stored_event_type(kind) for kind in event_types]),)
        return condition + ")", args

    pending_actions = store_actions.pending_actions
    wait_page = store_actions.wait_page


    def inbox(
        self, actor: str, *, limit: int = MAX_PAGE_SIZE, event_types: Sequence[str] | None = None, task_id: str | None = None,
    ) -> list[Event]:
        """Read the oldest unacknowledged deliveries matching optional type and task filters."""
        size = _limit(limit)
        clause, args = self._inbox_filter(event_types, task_id)
        query = "SELECT event_id FROM inbox WHERE agent = ? AND acked_at IS NULL" + clause
        self.expire_due()
        with _translate_busy(), self._lock, self._db:
            self._db.execute("BEGIN")
            self._agent(actor)
            numbers = self._db.execute(query + " ORDER BY event_id LIMIT ?", (actor, *args, size)).fetchall()
            return self._events([row["event_id"] for row in numbers])

    def ack(self, actor: str, event_ids: Sequence[str]) -> int:
        """Acknowledge the caller's matching entries and return the number newly acknowledged."""
        return self.ack_counts(actor, event_ids)[0]

    def ack_counts(self, actor: str, event_ids: Sequence[str]) -> tuple[int, int]:
        """Count newly acknowledged and absent distinct IDs. Already acknowledged IDs count toward neither."""
        _check_sequence(event_ids)
        numbers = {_id_number(event_id, "e-") for event_id in event_ids}
        condition = " WHERE agent=? AND event_id IN (SELECT value FROM json_each(?))"
        args = (actor, json.dumps(list(numbers)))
        with self._write() as now:
            self._agent(actor)
            matched = self._db.execute("SELECT count(*) FROM inbox" + condition, args).fetchone()[0]
            count = self._db.execute("UPDATE inbox SET acked_at=?" + condition + " AND acked_at IS NULL", (now, *args)).rowcount
            return count, len(numbers) - matched

    def ack_all(
        self, actor: str, *, event_types: Sequence[str] | None = None, task_id: str | None = None,
    ) -> int:
        """Acknowledge matching unread entries up to the newest delivery at transaction start."""
        clause, args = self._inbox_filter(event_types, task_id)
        with self._write() as now:
            self._agent(actor)
            newest = self._db.execute("SELECT max(event_id) FROM inbox WHERE agent=? AND acked_at IS NULL", (actor,)).fetchone()[0]
            if newest is None:
                return 0
            return self._db.execute(
                "UPDATE inbox SET acked_at=? WHERE agent=? AND acked_at IS NULL AND event_id<=?" + clause,
                (now, actor, newest, *args),
            ).rowcount

    def review_request(
        self, actor: str, task_id: str, claim_id: str, commit: str, *, cause: str | None = None,
    ) -> Event:
        """Request review for a commit with the current builder claim."""
        with self._thread_write(actor, task_id) as (task, now):
            if task["state"] == "cancelled":
                raise InvalidTransition("Review is closed for this task")
            self._require_claim(task, actor=actor, claim_id=claim_id)
            if _COMMIT.fullmatch(commit) is None:
                raise InvalidInput("Expected a 7–64 character hexadecimal commit SHA")
            commit = commit.lower()
            payload: dict[str, EventValue] = {"commit": commit}
            cause_number, saved = self._cause(task, actor, "review.request", cause, payload)
            if saved is not None:
                return saved
            if task["reviewer"] is None:
                raise NoReviewer()
            state = transition(task["state"], "review_request")
            if task["state"] in {"in_review", "fixing"} and same_commit(task["review_commit"], commit):
                raise InvalidInput("The new review request needs a different commit")
            task = self._set_state(task, state)
            self._set_lease(task, now)
            event = self._append(task, "review.request", actor, now, payload, cause=cause_number)
            self._db.execute(
                "UPDATE tasks SET review_commit = ?, review_request_id = ? WHERE id = ?",
                (commit, _id_number(event.id, "e-"), task["id"]),
            )
            return self._record_result(actor, event, cause_number)

    def verdict(
        self, actor: str, task_id: str, commit: str, result: str, text: str, *, cause: str | None = None,
    ) -> Event:
        """Record the assigned reviewer's verdict for the named request and SHA."""
        with self._thread_write(actor, task_id) as (task, now):
            self._require_role(actor, task["reviewer"])
            if cause is None or _COMMIT.fullmatch(commit) is None:
                raise StaleVerdict()
            commit = commit.lower()
            try:
                request_id = _id_number(cause, "e-")
            except InvalidInput as error:
                raise StaleVerdict() from error
            payload: dict[str, EventValue] = {"commit": commit, "result": result, "text": text}
            saved = self._saved_result(actor, "verdict", request_id)
            if saved is not None and saved.task_id == task_id and same_commit(saved.data["commit"], commit):
                self._check_replay(saved, payload)
                return saved
            if task["state"] == "cancelled":
                raise InvalidTransition("Review is closed for this task")
            if (
                task["state"] != "in_review" or task["review_request_id"] != request_id
                or not same_commit(task["review_commit"], commit)
            ):
                raise StaleVerdict()
            if result not in {"pass", "findings"}:
                raise InvalidInput("Verdict must be pass or findings")
            _check_text(text)
            task = self._set_state(task, transition(task["state"], result))
            self._set_lease(task, now, seconds=FINDINGS_GRACE_SECONDS if result == "findings" else LEASE_SECONDS)
            event = self._append(
                task, "verdict", actor, now, payload,
                cause=request_id, text=(text,),
            )
            self._db.execute(
                "INSERT INTO verdicts(request_id, event_id, commit_sha, result) VALUES (?, ?, ?, ?)",
                (request_id, _id_number(event.id, "e-"), commit, result),
            )
            return self._record_result(actor, event, request_id)

    open_pickups = store_pickup_action.open_pickups
    pickup_due = store_pickup_action.pickup_due
    pickup = store_pickup_action.pickup

    def ask(
        self, actor: str, task_id: str, target: str, text: str, *, cause: str | None = None,
    ) -> Event:
        """Open a directed question without changing the task workflow."""
        return store_discussion.ask(self, actor, task_id, target, text, cause=cause)

    def answer(self, actor: str, question_id: str, text: str, *, cause: str | None = None) -> Event:
        """Close a question as its asker, target, or current coordinator."""
        return store_discussion.answer(self, actor, question_id, text, cause=cause)

    def decision_ask(
        self, actor: str, task_id: str, question: str, recommendation: str, options: Sequence[str], *,
        cause: str, claim_id: str | None = None,
    ) -> Event:
        """Ask the owner a question as coordinator, pausing any live claim."""
        return store_discussion.decision_ask(
            self, actor, task_id, question, recommendation, options, cause=cause, claim_id=claim_id,
        )

    def decision_answer(self, actor: str, decision_id: str, answer: str) -> Event:
        """Relay the owner's words as coordinator, returning the same event on a repeat."""
        return store_discussion.decision_answer(self, actor, decision_id, answer)

    def owner_decisions(
        self, actor: str, *, answered: bool = False, before: str | None = None,
        limit: int = MAX_PAGE_SIZE,
    ) -> list[Event]:
        """List open or answered decision ask events newest first, before an exclusive event ID."""
        return store_discussion.owner_decisions(self, actor, answered=answered, before=before, limit=limit)

    def task_reclaim(
        self, actor: str, task_id: str, worktree: str | Path, *,
        from_claim: str, proof: Session, cause: str | None = None,
    ) -> tuple[Claim, Session]:
        """Atomically replace a stale builder claim and the builder's window."""
        return store_reclaim.reclaim(self, actor, task_id, worktree, from_claim=from_claim, proof=proof, cause=cause)

    def takeover(
        self, actor: str, task_id: str, worktree: str | Path, *, cause: str | None = None, from_claim: str | None = None,
        base: str | None = None, target_head: str | None = None, public: bool = False,
        generated: bool = False, proof: Session | None = None,
    ) -> Claim:
        """Supersede a stale claim and resume editing with a different builder and worktree."""
        return store_transfer.takeover(self, actor, task_id, worktree, cause=cause, from_claim=from_claim,
                                       base=base, target_head=target_head, public=public, generated=generated, proof=proof)

    def record_pr(self, actor: str, task_id: str, *, url: str, head: str) -> Event:
        """Record a GitHub pull request for the task's current passing review."""
        with self._thread_write(actor, task_id) as (task, now):
            self._require_role(actor, task["builder"], self._coordinator(task["channel"]))
            if task["state"] != "passed_review":
                raise InvalidTransition("A pull request requires a passing review")
            if _PULL_URL.fullmatch(url) is None:
                raise InvalidInput("Expected an HTTPS GitHub pull request URL")
            if _COMMIT.fullmatch(head) is None:
                raise InvalidInput("Expected a 7–64 character hexadecimal head SHA")
            head = head.lower()
            if not same_commit(task["review_commit"], head):
                raise StalePass()
            cause = self._passing_verdict(task)
            url = url.removesuffix("/")
            saved = self._db.execute(
                """SELECT id FROM events WHERE thread_id=? AND type='pr.opened' AND cause=?
                   AND json_extract(data, '$.url')=? LIMIT 1""",
                (task["id"], cause, url),
            ).fetchone()
            if saved is not None:
                return self._event(saved["id"])
            return self._append(task, "pr.opened", actor, now, {"url": url, "head": head}, cause=cause)

    def _passing_verdict(self, task: sqlite3.Row) -> int:
        verdict = self._db.execute(
            "SELECT event_id FROM verdicts WHERE request_id = ? AND result = 'pass'",
            (task["review_request_id"],),
        ).fetchone()
        if verdict is None:
            raise StalePass()
        return int(verdict["event_id"])

    def _require_merge_authority(self, actor: str, task: sqlite3.Row) -> None:
        # All channel leads are on the host's side in the local identity model.
        # When guests exist, check the task's owning side here before authorizing its lead.
        self._require_coordinator(actor, task["channel"])

    def _merge_basis(self, task: sqlite3.Row) -> tuple[int, str, str]:
        verdict = self._passing_verdict(task)
        reviewed = task["review_commit"]
        if not isinstance(reviewed, str) or _COMMIT.fullmatch(reviewed) is None:
            raise StalePass()
        git_dir = store_repo.bound_git_dir(self._db, task["channel"])
        if git_dir is None:
            raise WrongRepo()
        return verdict, reviewed.lower(), git_dir

    def mark_merged(
        self, actor: str, task_id: str, *, merge_sha: str, proof: Session | None = None, deadline: float | None = None,
    ) -> Event:
        """Close the task after verifying that the reviewed change reached the integration branch."""
        with self._read():
            if proof is not None and self.authenticate(proof).name != actor:
                raise NotAllowed()
            task = self._select_thread(actor, task_id, None, None, None, False)
            self._require_merge_authority(actor, task)
            if task["state"] != "done":
                transition(task["state"], "mark_done")
            if _COMMIT.fullmatch(merge_sha) is None:
                raise InvalidInput("Expected a 7–64 character hexadecimal merged SHA")
            basis = self._merge_basis(task)
        if deadline is None:
            deadline = monotonic() + store_repo.PREFLIGHT_SECONDS
        if not isfinite(deadline):
            raise InvalidInput("Expected a finite Git preflight deadline")
        verdict, reviewed, git_dir = basis
        commit = _verified_merge(git_dir, reviewed, merge_sha.lower(), deadline)
        with self._thread_write(actor, task_id, proof=proof) as (task, now):
            self._require_merge_authority(actor, task)
            if self._merge_basis(task) != basis:
                raise StalePass()
            return self._close_merged_task(task, actor, commit, f"e-{verdict}", now)

    def mark_done(self, actor: str, task_id: str, *, merged: str, cause: str, proof: Session | None = None) -> Event:
        """Record the lead's merge confirmation, resolving its SHA locally when available."""
        with self._read():
            if proof is not None and self.authenticate(proof).name != actor:
                raise NotAllowed()
            task = self._select_thread(actor, task_id, None, None, None, False)
            self._require_merge_authority(actor, task)
            if cause != f"e-{self._passing_verdict(task)}":
                raise StalePass()
            if _COMMIT.fullmatch(merged) is None:
                raise InvalidInput("Expected a 7–64 character hexadecimal merged SHA")
            git_dir = store_repo.bound_git_dir(self._db, task["channel"])
        commit = merged.lower()
        # Manual confirmation also supports repos where the attested SHA is unavailable locally.
        if git_dir is not None and task["merged_commit"] != commit:
            with suppress(NotGitRoot):
                commit = _resolve_merge_commit(git_dir, commit, monotonic() + store_repo.PREFLIGHT_SECONDS)
        with self._thread_write(actor, task_id, proof=proof) as (task, now):
            self._require_merge_authority(actor, task)
            if cause != f"e-{self._passing_verdict(task)}":
                raise StalePass()
            if store_repo.bound_git_dir(self._db, task["channel"]) != git_dir:
                raise WrongRepo()
            return self._close_merged_task(task, actor, commit, cause, now)

    def _close_merged_task(self, task: sqlite3.Row, actor: str, merged: str, cause: str, now: float) -> Event:
        payload: dict[str, EventValue] = {"text": "merged", "merged_commit": merged}
        cause_number, saved = self._cause(task, actor, "task.done", cause, payload)
        if saved is not None:
            return saved
        state = transition(task["state"], "mark_done")
        self._db.execute("UPDATE tasks SET state = ?, merged_commit = ? WHERE id = ?", (state, merged, task["id"]))
        event = self._append(self._task(task["id"]), "task.done", actor, now, payload, cause=cause_number)
        claim = self._current_claim(task)
        if claim is not None:
            self._ended_claims.append(self._claim_record(claim))
        return self._record_result(actor, event, cause_number)

    def handoff(self, actor: str, task_id: str, *, claim_id: str | None = None, snapshot: bool = False) -> Handoff:
        """Read the task handoff, including this caller's unread count."""
        with self._task_view(actor, task_id, claim_id, snapshot) as (task, now):
            return store_threads._handoff(self._db, task, task_id, actor, now if snapshot else None)
