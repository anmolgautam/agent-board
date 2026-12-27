"""SQLite storage for the Agent Board pilot."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
import json
from pathlib import Path
import sqlite3
from threading import RLock
from time import monotonic

from . import store_pr, store_reclaim, store_repo, store_review, store_transfer
from .store_repo import Repository
from . import store_actions, store_attachments, store_wake_dispatch
from .attachment_files import BlobFiles
from . import store_discussion, store_eligibility, store_pickup, store_pickup_action, store_roles, store_tasks, store_threads
from .clock import Clock, RealClock
from .errors import (
    BoardError, CauseReused, InvalidInput, NotAllowed, NotFound, TooLarge, explain_not_allowed,
)
from .store_claims import ClaimStore
from .store_common import (
    MAX_BRIEF_BYTES as MAX_BRIEF_BYTES, MAX_MESSAGE_BYTES as MAX_MESSAGE_BYTES,
    MAX_PAGE_SIZE as MAX_PAGE_SIZE, _check_message, _check_sequence, _check_text,
    thread_subject, _id_number, _limit, _new_id, _translate_busy,
)
from .store_identity import Agent as Agent, Session
from .store_records import (
    Claim as Claim, Decision as Decision, Event as Event, EventValue as EventValue,
    Handoff as Handoff, MoveSnapshot, Question as Question, Startup, TaskOverview, TaskSummary as TaskSummary,
    current_provenance, note_event, note_session, read_events, stored_event_type,
)
from .store_migrate import initialize
from .store_presence import PresenceActivity
from .store_slots import SlotLimits
from .store_tx import LOCAL_SCOPE, Scope, Tx, open_transaction
from . import store_sidebar
from .store_sidebar import PendingItem
from .states import lease_runs

LEASE_SECONDS = 600
FINDINGS_GRACE_SECONDS = 1800
_OWNER = "owner"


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


class Store(ClaimStore):
    """One SQLite connection, with serialized transactions and an injectable clock."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Clock | None = None,
        busy_timeout: float = 5.0,
        on_claim_end: Callable[[Claim], None] | None = None,
    ) -> None:
        self.slot_limits = SlotLimits.from_env()
        self.blobs = BlobFiles(Path(path))
        self.attachment_quota_bytes = store_attachments.configured_byte_quota()
        self._clock = clock if clock is not None else RealClock()
        self._event_fault: Callable[[str], None] | None = None
        self._lock = RLock()
        self._on_claim_end = on_claim_end
        self._ended_claims: list[Claim] = []
        self._written: list[store_pickup.Written] = []
        self._wake_projection: tuple[store_wake_dispatch.DutyQuery, Callable[[], None]] | None = None
        with _translate_busy():
            self._db = sqlite3.connect(
                path, timeout=busy_timeout, isolation_level=None, check_same_thread=False,
            )
            try:
                self._db.row_factory = sqlite3.Row
                initialize(self._db, Path(path), self._clock.now())
                # Historical stores used to seed upgrades in tests predate the v14 provenance columns.
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                self._provenance, self._wake_schema = version >= 14, version >= 15
                store_actions.install(self._db)
            except (sqlite3.Error, BoardError):
                self._db.close()
                raise

    def close(self) -> None:
        """Close the store's connection."""
        with self._lock:
            self.blobs.close()
            self._db.close()

    def _issue(self, name: str) -> Session:
        session = super()._issue(name)
        note_session(session)
        return session

    def configure_wake_dispatch(self, duties: store_wake_dispatch.DutyQuery, signal: Callable[[], None]) -> None:
        """Connect transaction-end wake projection to the runtime scheduler."""
        with self._lock:
            self._wake_projection = duties, signal

    def transaction(self, scope: Scope, *, write: bool) -> AbstractContextManager[Tx]:
        """Open one transaction in a workspace; a write commits on success and then runs its hooks."""
        return open_transaction(self, scope, write=write)

    @contextmanager
    def _write(self) -> Iterator[float]:
        with self.transaction(LOCAL_SCOPE, write=True) as tx:
            yield tx.now

    def _reconcile_pickups(self, written: Sequence[store_pickup.Written], now: float) -> None:
        """Settle pickups from a write's own events, as the first step after its work."""
        store_pickup.reconcile(self._db, written, now)

    @staticmethod
    def _is_host(actor: str) -> bool:
        return actor == _OWNER

    def _require_role(self, actor: str, *allowed: str | None) -> None:
        if actor not in allowed:
            raise NotAllowed("Identity cannot perform this action")
        self._agent(actor)

    def _task(self, number: int) -> sqlite3.Row:
        row: sqlite3.Row | None = self._db.execute("SELECT tasks.*, 'task' AS kind FROM tasks WHERE id = ?", (number,)).fetchone()
        if row is None:
            raise NotFound("Unknown task", why="unknown_task")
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
            parked = task["state"] == "backlog"
            recipients = set() if parked else (set(targets) if targets is not None else self._recipients(task, kind))
            resolved = store_threads.resolve_mentions(self, task, author, text) if not parked or kind == "post" else {}
            addressed = set().union(*resolved.values())
            recipients.update(addressed)
            recipients.intersection_update(store_threads.task_recipients(self._db, task["channel"], recipients))
        if kind == "post":
            data = {**data, "mentions": sorted(n for n in addressed & recipients if n is not None and n != author)}
            if task["kind"] != "room":
                reached = recipients | {author}
                unmatched = sorted(token for token, names in resolved.items() if not names & reached)
                if unmatched:
                    data["unmatched_mentions"] = unmatched
        return self._write_event(task["id"], kind, author, task["state"], now, data, recipients, cause=cause)

    def _write_event(
        self, thread_id: int, kind: str, author: str | None, state: str, now: float,
        data: dict[str, EventValue], recipients: set[str | None], *, cause: int | None = None,
    ) -> Event:
        row = (thread_id, stored_event_type(kind), author, state, now, cause, json.dumps(data))
        if self._provenance:
            origin = current_provenance(author)
            insert = self._db.execute(
                """INSERT INTO events(thread_id, type, author, state, created_at, cause, data, via, connection)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (*row, origin.via, origin.connection),
            )
        else:
            insert = self._db.execute(
                "INSERT INTO events(thread_id, type, author, state, created_at, cause, data) VALUES (?, ?, ?, ?, ?, ?, ?)", row,
            )
        number = _new_id(insert)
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
        if kind == "review.request":
            recipients.update(store_eligibility.reviewer_pool(self._db, task))
        if kind == "verdict" and task["state"] == "passed_review":
            recipients.add(self._coordinator(task["channel"]))
        if kind == "pr.opened":
            recipients.add(self._coordinator(task["channel"]))
        if kind == "state.stale":
            team = task["team"]
            holder = store_roles.team_slot(self._db, task["channel"], team)["holder"] if team else None
            recipients.add(holder or self._coordinator(task["channel"]))
        return recipients

    def _cause(
        self, task: sqlite3.Row, actor: str, action: str, cause: str | None,
        payload: dict[str, EventValue],
    ) -> tuple[int | None, Event | None]:
        if cause is None:
            return None, None
        number = _id_number(cause, "e-")
        source = self._db.execute(
            "SELECT e.thread_id, t.channel FROM events e JOIN threads t ON t.id = e.thread_id WHERE e.id = ?",
            (number,),
        ).fetchone()
        # An event in a channel the actor is not in looks the same as a missing one.
        if source is None or (
            source["thread_id"] != task["id"] and store_roles.membership(self._db, source["channel"], actor) is None
        ):
            raise NotFound("Unknown cause event", why="unknown_cause")
        if source["thread_id"] != task["id"]:
            raise InvalidInput("Cause belongs to a different task", why="cause_other_task")
        saved = self._saved_result(actor, action, number)
        if saved is not None:
            self._check_replay(saved, payload)
            # A validated cause replay is the keyed operation's result too, so the key cannot be reused.
            note_event(actor, saved)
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
                raise CauseReused(why="cause_payload_differs")
            if key in {"commit", "merged_commit"} and isinstance(previous, str):
                previous = previous.lower()
            if previous != value:
                raise CauseReused(why="cause_payload_differs")

    def _saved_result(self, actor: str, action: str, cause: int) -> Event | None:
        existing = self._db.execute(
            "SELECT result_event_id FROM action_results WHERE agent = ? AND cause = ? AND action = ?",
            (actor, cause, stored_event_type(action)),
        ).fetchone()
        return self._event(existing["result_event_id"]) if existing else None

    def _record_result(self, actor: str, event: Event, cause: int | None) -> Event:
        note_event(actor, event)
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
                    group: str | None = None, brief_path: str | None = None, initial_state: str = "ready") -> Event:
        """Create a task in a team the caller manages."""
        return store_tasks.create(self, actor, channel, brief, builder, reviewer, owned_files, team, group,
                                  brief_path, initial_state)

    def task_set_state(self, actor: str, task_id: str, state: str, *, cause: str | None = None) -> Event:
        """Park an unclaimed task or move a backlog task to Ready as the channel lead."""
        return store_tasks.set_queue_state(self, actor, task_id, state, cause)

    def task_cancel(self, actor: str, task_id: str, reason: str, *, cause: str | None = None) -> Event:
        """Close an unfinished task managed by the caller and record the reason."""
        return store_tasks.cancel(self, actor, task_id, reason, cause)

    def task_assign(self, actor: str, task_id: str, *, builder: str | None = None,
                    reviewer: str | None = None, team: str | None = None, claim_id: str | None = None,
                    cause: str | None = None, restart: bool = False, expected_state: str | None = None,
                    expected_claim: str | None = None) -> Event:
        """Assign or route a task under its current binding."""
        return store_tasks.assign(self, actor, task_id, builder, reviewer, team, claim_id, cause=cause,
                                  restart=restart, expected_state=expected_state, expected_claim=expected_claim)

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
        restart: bool = False,
    ) -> Event:
        """Move a task on behalf of the channel lead, fencing the observed assignment."""
        snapshot = expected if expected is not None else self.move_snapshot(actor, task_id)
        return store_tasks.move(self, actor, task_id, team, builder, reviewer, cause, snapshot, proof, restart=restart)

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
        with self.transaction(LOCAL_SCOPE, write=False) as tx:
            yield tx.now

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

    def renew(self, actor: str, task_id: str, claim_id: str) -> Claim:
        """Refresh the matching claim's lease if the task is in an editing state."""
        with self._thread_write(actor, task_id) as (task, now):
            claim = self._claim_record(self._require_claim(task, actor=actor, claim_id=claim_id))
            self._set_lease(task, now)
            lease_until = now + LEASE_SECONDS if lease_runs(task["state"]) else None
            return Claim(claim.id, claim.task_id, claim.agent, claim.worktree, lease_until)

    attachment_startup_maintenance = store_attachments.attachment_startup_maintenance
    clean_attachment_staging = store_attachments.clean_attachment_staging
    sweep_attachment_orphans = store_attachments.sweep_attachment_orphans
    prune_attachments = store_attachments.prune_attachments
    stage_attachments = store_attachments.stage_attachments
    open_attachment = store_attachments.open_attachment_record
    attachment_metadata = store_attachments.attachment_metadata

    def post(
        self, actor: str, task_id: str, text: str, *,
        cause: str | None = None, claim_id: str | None = None,
        attachments: Sequence[store_attachments.Prepared] = (),
    ) -> Event:
        """Append a comment, including from an agent whose claim was lost."""
        _check_message(text)
        with self._thread_write(actor, task_id, discussion=True) as (task, now):
            payload: dict[str, EventValue] = {"text": text}
            cause_number, saved = self._cause(task, actor, "post", cause, payload)
            if saved is not None:
                return store_attachments.replay(self, saved, attachments)
            if task["kind"] == "task":
                self._renew_if_held(task, actor, claim_id, now)
            event = self._append(task, "post", actor, now, payload, cause=cause_number, text=(text,))
            store_attachments.attach(self, task, event, attachments)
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

    def show_event(self, actor: str, event_id: str) -> Event:
        """Read one event in full when the caller could read its thread; otherwise it does not exist."""
        number = _id_number(event_id, "e-")
        with self._read():
            self._agent(actor)
            self._authorize_event(actor, number)
            return self._event(number)

    def _authorize_event(self, actor: str, number: int) -> None:
        row = self._db.execute(
            "SELECT e.thread_id, t.kind FROM events e JOIN threads t ON t.id = e.thread_id WHERE e.id = ?",
            (number,),
        ).fetchone()
        try:
            if row is None:
                raise NotFound("Unknown event", why="unknown_event")
            store_threads.lookup(self, actor, thread_subject(row["kind"], row["thread_id"]),
                                 discussion=True, reading=True)
        except NotAllowed as error:
            raise NotFound("Unknown event", why="unknown_event") from error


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
    pending_count = store_actions.pending_count
    classified_page = store_actions.classified_page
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

    def inbox_page(self, actor: str, *, after: str | None = None, limit: int = 20) -> tuple[list[Event], str | None]:
        """Read unacked deliveries oldest first after an exclusive cursor, with the next cursor when more remain.

        A pure read for tools: it registers no wait, replaces no listener and acknowledges nothing.
        """
        size = _limit(limit)
        start = 0 if after is None else _id_number(after, "e-")
        self.expire_due()
        with self._read():
            self._agent(actor)
            numbers = [row["event_id"] for row in self._db.execute(
                "SELECT event_id FROM inbox WHERE agent = ? AND acked_at IS NULL AND event_id > ? ORDER BY event_id LIMIT ?",
                (actor, start, size + 1),
            )]
            events = self._events(numbers[:size])
        return events, events[-1].id if len(numbers) > size else None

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
            if count and self._wake_schema:
                store_actions.ack_progress(self._db, actor, now)
            return count, len(numbers) - matched

    def ack_all(
        self, actor: str, *, event_types: Sequence[str] | None = None, task_id: str | None = None,
    ) -> int:
        """Acknowledge matching unread entries up to the newest delivery at transaction start."""
        clause, args = self._inbox_filter(event_types, task_id)
        with self._write() as now:
            self._agent(actor)
            newest = self._db.execute("SELECT max(event_id) FROM inbox WHERE agent=? AND acked_at IS NULL", (actor,)).fetchone()[0]
            count = self._db.execute(
                "UPDATE inbox SET acked_at=? WHERE agent=? AND acked_at IS NULL AND event_id<=?" + clause,
                (now, actor, newest, *args),
            ).rowcount
            if count and self._wake_schema:
                store_actions.ack_progress(self._db, actor, now)
            return count

    def review_request(
        self, actor: str, task_id: str, claim_id: str, commit: str, *, cause: str | None = None,
    ) -> Event:
        """Request review for a commit with the current builder claim."""
        return store_review.review_request(self, actor, task_id, claim_id, commit, cause=cause)

    def verdict(
        self, actor: str, task_id: str, commit: str, result: str, text: str, *, cause: str | None = None,
        attachments: Sequence[store_attachments.Prepared] = (),
    ) -> Event:
        """Record a verdict from the assigned reviewer or an eligible pool member."""
        return store_review.verdict(self, actor, task_id, commit, result, text, cause=cause, attachments=attachments)

    open_pickups = store_pickup_action.open_pickups
    pickup_due = store_pickup_action.pickup_due
    pickup = store_pickup_action.pickup

    ask = store_discussion.ask
    answer = store_discussion.answer

    decision_ask = store_discussion.decision_ask
    decision_answer = store_discussion.decision_answer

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
        return store_pr.record_pr(self, actor, task_id, url=url, head=head)

    def mark_merged(
        self, actor: str, task_id: str, *, merge_sha: str, proof: Session | None = None, deadline: float | None = None,
    ) -> Event:
        """Close the task after verifying that the reviewed change reached the integration branch."""
        return store_pr.mark_merged(self, actor, task_id, merge_sha=merge_sha, proof=proof, deadline=deadline)

    def close_unmerged(self, actor: str, task_id: str, reason: str) -> Event:
        """Close an open task as done with no merge, when no reviewed commit is waiting."""
        return store_pr.close_unmerged(self, actor, task_id, reason)

    def mark_done(
        self, actor: str, task_id: str, *, merged: str, cause: str, proof: Session | None = None,
        presence: Callable[[], PresenceActivity] | None = None,
    ) -> Event:
        """Record the lead's merge confirmation using a full commit ID."""
        return store_pr.mark_done(self, actor, task_id, merged=merged, cause=cause, proof=proof, presence=presence)

    def handoff(self, actor: str, task_id: str, *, claim_id: str | None = None, snapshot: bool = False) -> Handoff:
        """Read the task handoff, including this caller's unread count."""
        with self._task_view(actor, task_id, claim_id, snapshot) as (task, now):
            return store_threads._handoff(self._db, task, task_id, actor, now if snapshot else None)
