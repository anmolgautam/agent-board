"""Fixtures for the wake recovery contract tests."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from threading import Barrier
from typing import cast

import pytest

from agent_board import api_wake, server_wait, store_actions, store_wake
from agent_board import store_wake_dispatch as dispatch
from agent_board.clock import FakeClock
from agent_board.pickup_runtime import _Doorbells
from agent_board.store import Claim, Event, Store
from agent_board.store_discussion import MAX_OPEN_QUESTIONS
from agent_board.store_repo import Repository
from agent_board.wake_channel_registry import ChannelRegistry
from waits import MUST_HAPPEN


def begin_emitting(db: sqlite3.Connection, key: dispatch.BindingKey, now: float) -> dispatch.Dispatch:
    """Simulate the caller's real transition before a host can receive the attempt."""
    job = dispatch.begin(db, key, now)
    assert job is not None and dispatch.mark_emitting(db, job, now)
    return job


@dataclass(frozen=True)
class RecoveryPolicy:
    """Configurable starting values approved in D-18."""

    retry_delays: tuple[int, ...] = (120, 600, 1800)
    codex_retry_delays: tuple[int, ...] = (600, 1800)
    minute_budget: int = 2
    minute_window: int = 60
    hourly_budget: int = 10
    daily_budget: int = 200
    read_quiet: int = 60
    max_read_delay: int = 300
    pickup_hold: int = 1800
    stall_after: int = 3600
    older_share: int = 50
    grant_lifetime: int = 20
    transport_retries: int = 2
    hour_window: int = 3600


@dataclass(frozen=True)
class RecoveryTiming:
    """Fake-clock increments and observation intervals used by the fixtures."""

    tick: int = 1
    scan_interval: int = 30
    status_interval: int = 45

    def spacing(self, window: str) -> int:
        policy = WAKE_RECOVERY_POLICY
        if window == "hour":
            return policy.minute_window + self.tick
        return policy.hour_window // policy.hourly_budget + policy.minute_window


WAKE_RECOVERY_POLICY = RecoveryPolicy()
WAKE_RECOVERY_TIMING = RecoveryTiming()
WAKE_RECOVERY_PAGE = 50
WAKE_RECOVERY_TURN = 200
_RECOVERY_CHANNEL = "general"
_RECOVERY_THREAD = "13131313-1313-4313-8313-131313131313"


@dataclass(frozen=True)
class PendingPage:
    ids: tuple[str, ...]
    cursor: str | None


class RecoveryBoard:
    """Drive real dispatch and wake reads without a running worker or host."""

    def __init__(self, path: Path, method: str, repository: Repository | None = None) -> None:
        self.path = path
        self.method = method
        self.clock = FakeClock(100)
        self.store = Store(path, clock=self.clock)
        self.sender = self.store.join("recovery-sender", "codex", channels=[_RECOVERY_CHANNEL], repository=repository).name
        kind = "codex" if method == "codex_queue" else "claude"
        self.window = self.store.join("recovery-window", kind, channels=[_RECOVERY_CHANNEL])
        self.store.coordinator_take(self.sender, _RECOVERY_CHANNEL)
        self.notices: list[tuple[float, dispatch.Dispatch, int]] = []
        self.send_outcome: dispatch.Outcome = "sent"
        self.on_send: Callable[[dispatch.Dispatch], None] = lambda _: None
        self.bind(1)
        self.doorbells = self.wire(self.store)

    def bind(self, generation: int) -> None:
        # Fixture-only setup of a verified binding. Tasks and dispatch use the normal store paths.
        with self.store._write() as now:
            self.store._db.execute("UPDATE channels SET git_dir=coalesce(git_dir,'fixture.git') WHERE channel=?", (_RECOVERY_CHANNEL,))
            if generation > 1:
                self.store._db.execute(
                    "UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL WHERE agent=?",
                    (self.window.name,),
                )
            self.store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                   generation,generation_floor,channel,repo_id,expires_at)
                   SELECT ?,?,?,'verified',?,?,?,?,channel,repo_id,?
                   FROM channels WHERE channel=?
                   ON CONFLICT(agent) DO UPDATE SET state=excluded.state, set_at=excluded.set_at,
                   generation=excluded.generation, generation_floor=excluded.generation_floor,
                   channel=excluded.channel, repo_id=excluded.repo_id, expires_at=excluded.expires_at""",
                (self.window.name, self.method, _RECOVERY_THREAD, self.window.handle, now, generation, generation,
                 now + store_wake.BINDING_LEASE_SECONDS, _RECOVERY_CHANNEL),
            )
        self.key = dispatch.BindingKey(self.window.name, generation)

    def wire(self, store: Store) -> _Doorbells:
        def send(job: dispatch.Dispatch, count: int, timeout: float) -> dispatch.Outcome:
            self.notices.append((self.clock.now(), job, count))
            self.on_send(job)
            return self.send_outcome

        return _Doorbells(store, store_actions.wake_duty_ids, store_actions.wake_duty_count,
                          lambda *_: False, lambda *_: True, send)

    def restart(self) -> None:
        self.store.close()
        self.store = Store(self.path, clock=self.clock)
        self.doorbells = self.wire(self.store)
        with self.store._write() as now:
            dispatch.recover(self.store._db, now)

    def questions(self, count: int) -> list[Event]:
        events = []
        for start in range(0, count, MAX_OPEN_QUESTIONS):
            task = self.store.create_task(self.sender, _RECOVERY_CHANNEL, "Recovery fixture", team="codex")
            for index in range(start, min(start + MAX_OPEN_QUESTIONS, count)):
                events.append(self.store.ask(self.sender, task.task_id, self.window.name, f"Question {index}"))
        return events

    def assigned_task_with_question(self) -> tuple[Event, Event]:
        """Give the bound window an assignment and a separate question on the same task."""
        team = "codex" if self.method == "codex_queue" else "claude"
        task = self.store.create_task(
            self.sender, _RECOVERY_CHANNEL, "Recovery claim fixture", team=team, builder=self.window.name,
        )
        question = self.store.ask(self.sender, task.task_id, self.window.name, "Still open after the claim?")
        return task, question

    def claim(self, task: Event, worktree: Path) -> Claim:
        """Claim with a real disposable checkout attached to the fixture channel."""
        return self.store.claim(self.window.name, task.task_id, worktree=worktree)

    def resolve(self, question: Event) -> None:
        self.store.answer(self.window.name, cast(str, question.data["question_id"]), "Resolved")

    def read_initial(self, count: int = 1) -> list[Event]:
        questions = self.questions(count)
        self.tick(dispatch.COALESCE_SECONDS)
        assert self.notices[-1][2] == count
        assert self.page().ids == tuple(question.id for question in questions)
        return questions

    def schedule(self, seconds: float = 0) -> list[dispatch.BindingKey]:
        """Advance the fixture clock and observe one scheduler scan without delivering."""
        self.clock.advance(seconds)
        return self.doorbells._scan()

    def tick(self, seconds: float = 0) -> None:
        for key in self.schedule(seconds):
            self.deliver(key)

    def deliver(self, key: dispatch.BindingKey) -> bool:
        return self.doorbells.deliver(key)

    def after_next_reservation(self, monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> list[bool]:
        write = self.store._write
        triggered: list[bool] = []

        @contextmanager
        def inject() -> Iterator[float]:
            with write() as now:
                yield now
            if not triggered:
                with self.store._read():
                    leased = self.store._db.execute(
                        "SELECT 1 FROM wake_dispatch_attempts WHERE agent=? AND state='dispatching'", (self.window.name,),
                    ).fetchone()
                if leased:
                    triggered.append(True)
                    action()

        monkeypatch.setattr(self.store, "_write", inject)
        return triggered

    def reserve(self, store: Store | None = None) -> dispatch.Dispatch | None:
        current = self.store if store is None else store
        with current._write() as now:
            return dispatch.begin(current._db, self.key, now)

    def reserve_concurrently(self) -> list[dispatch.Dispatch]:
        gate = Barrier(2)
        with closing(Store(self.path, clock=self.clock)) as peer, ThreadPoolExecutor(max_workers=2) as pool:
            def request(store: Store) -> dispatch.Dispatch | None:
                gate.wait(timeout=MUST_HAPPEN)
                return self.reserve(store)

            contenders = [pool.submit(request, store) for store in (self.store, peer)]
            offers = [future.result(timeout=5) for future in contenders]
        return [offer for offer in offers if offer is not None]

    def may_emit(self, offer: dispatch.Dispatch) -> bool:
        with self.store._read() as now:
            return dispatch.can_send(self.store._db, offer, now)

    def mark_emitting(self, offer: dispatch.Dispatch) -> bool:
        """Adapt the baseline pre-send seam to the eventual explicit emitting report."""
        with self.store._write() as now:
            return dispatch.mark_emitting(self.store._db, offer, now)

    def finish(self, offer: dispatch.Dispatch, outcome: dispatch.Outcome) -> bool:
        with self.store._write() as now:
            return dispatch.finish(self.store._db, offer, outcome, now)

    def charged(self) -> int:
        """Read the baseline durable accounting through one fixture seam."""
        with self.store._read():
            return self.store._db.execute(
                "SELECT count(*) FROM wake_budget_charges WHERE agent=?",
                (self.window.name,),
            ).fetchone()[0]

    @staticmethod
    def notice_id(job: dispatch.Dispatch) -> int:
        """Adapt the current Channel notice identifier independently of a delivery grant."""
        return job.reminder_notice_id or job.attempt_id

    def page(self, cursor: str | None = None) -> PendingPage:
        query = {"mode": "wake", "limit": str(WAKE_RECOVERY_PAGE)}
        if cursor is not None:
            query["after"] = cursor
        pages: list[PendingPage] = []

        def send(payload: dict[str, object]) -> bool:
            rows = cast(list[dict[str, object]], payload["entries"])
            pages.append(PendingPage(tuple(cast(str, row["id"]) for row in rows), cast(str | None, payload["next_after"])))
            return True

        server_wait.drain_pending(self.store, self.window, query, send)
        page, = pages
        return page

    def receipt_mark(self) -> int:
        with self.store._read():
            return self.store._db.execute(
                "SELECT received_event_id FROM wake_dispatch WHERE agent=? AND generation=?",
                (self.key.agent, self.key.generation),
            ).fetchone()[0]

    def latest_read_time(self) -> float:
        """Read the baseline timestamp through a seam for v2's separate last-read time."""
        with self.store._read():
            return self.store._db.execute(
                "SELECT received_at FROM wake_dispatch WHERE agent=? AND generation=?",
                (self.key.agent, self.key.generation),
            ).fetchone()[0]

    def record_forward_receipt(self, mark: int, *, when: float | None = None) -> bool:
        with self.store._write() as now:
            return dispatch.receipt(self.store._db, self.window.name, self.window.handle, mark, now if when is None else when)

    def pending_read(self) -> None:
        """Exercise an authenticated pending read through the response path."""
        self.page()

    def event_total(self) -> int:
        with self.store._read():
            return self.store._db.execute("SELECT count(*) FROM events").fetchone()[0]

    def delivery_state(self) -> str | None:
        """Read the structured state, with one seam for new recovery diagnostics."""
        channels = ChannelRegistry(clock=self.clock.now)
        channels.register(self.window.name, self.window.handle, _RECOVERY_THREAD, _RECOVERY_THREAD, capacity=1)
        view, _ = api_wake.dispatch(
            self.store, self.window.name, self.window.handle, "GET", "/wake", {}, wake_available=True, channels=channels,
        )
        state = view.get("delivery_state")
        return state.replace(" ", "_") if isinstance(state, str) else None

    def budget_held(self) -> bool:
        """Check that the wake status names the limit that holds the wake."""
        return self.delivery_state() in ("daily_wake_limit_reached", "hourly_wake_limit_reached")

    def needs_owner(self) -> bool:
        """Check that the wake status requires an owner to intervene."""
        return self.delivery_state() == "needs_owner"

    def stall_visible(self) -> bool:
        """Adapter for the independent owner-visible alarm in the wake view."""
        return self.delivery_state() == "stalled"

    def clear_permission_hold(self) -> None:
        """Adapt the authenticated activity seam to v2's explicit permission resolution."""
        self.send_outcome = "sent"
        self.page()


@pytest.fixture
def wake_recovery(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[RecoveryBoard]:
    repo = Repository.inspect(request.getfixturevalue("git_root")) if "git_root" in request.fixturenames else None
    board = RecoveryBoard(tmp_path / "recovery.sqlite", getattr(request, "param", "claude_channel"), repo)
    try:
        yield board
    finally:
        board.store.close()
