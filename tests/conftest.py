from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import cast

import pytest

from agent_board import api_wake, server_wait, store_actions, store_wake
from agent_board import store_wake_dispatch as dispatch
from agent_board.clock import FakeClock
from agent_board.pickup_runtime import _Doorbells
from agent_board.store import Claim, Event, Store
from agent_board.store_discussion import MAX_OPEN_QUESTIONS
from agent_board.wake_channel_registry import ChannelRegistry


pytest_plugins = ("web_v2_fallback_guard",)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Give CLI children a normal Ctrl-C when pytest inherited SIG_IGN."""
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)


BUILDER = "codex-builder-1"
REVIEWER = "claude-reviewer"
REPLACEMENT = "codex-builder-2"
COORDINATOR = "ctx-lead"
OWNER = "owner"
OBSERVER = "observer"


@dataclass
class Board:
    store: Store
    clock: FakeClock
    path: Path
    worktree: Path
    replacement: Path
    primary_task: str | None = None

    created: int = 0

    def create(self, brief: str = "Clear old tool results") -> str:
        self.created += 1
        prefix = "" if self.created == 1 else f"task-{self.created}/"
        return self.store.create_task(
            COORDINATOR, "#ctx-fix", brief, builder=BUILDER, reviewer=REVIEWER,
            owned_files=[prefix + "context/clear.py", prefix + "tests/unit/context/test_clear.py"],
        ).task_id

    def start(self) -> tuple[str, Claim]:
        task = self.create()
        if self.primary_task is None:
            self.primary_task = task
        checkout = self.worktree if task == self.primary_task else self.worktree.parent / task
        init_git(checkout)
        return task, self.store.claim(BUILDER, task, worktree=checkout)

    def question(self, task: str, claim: Claim) -> Event:
        cause = self.store.post(BUILDER, task, "@coordinator per tool or overall?")
        return self.store.decision_ask(
            COORDINATOR, task, "per tool or overall?", "overall",
            ["per tool", "overall"], cause=cause.id, claim_id=claim.id,
        )


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    clock = FakeClock(100)
    db = tmp_path / "board.sqlite"
    worktree = tmp_path / "worktrees" / "ctx-t2"
    replacement = tmp_path / "worktrees" / "ctx-other"
    init_git(worktree)
    init_git(replacement)
    store = Store(db, clock=clock)
    store.bootstrap_owner("claude", channels=["#ctx-fix"])
    for name, kind in [
        (COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude"),
        (REPLACEMENT, "codex"), (OBSERVER, "claude"),
    ]:
        store.join(name, kind, channels=["#ctx-fix"], team=None if name == COORDINATOR else "claude")
    store.coordinator_take(COORDINATOR, "#ctx-fix")
    try:
        yield Board(store, clock, db, worktree.resolve(), replacement.resolve())
    finally:
        store.close()


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """Keep test checkouts and databases in a fresh directory under /tmp."""
    with TemporaryDirectory(dir="/tmp", prefix="j2-test-") as temporary:
        yield Path(temporary).resolve()


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    with TemporaryDirectory(dir="/tmp", prefix="j2-") as short:
        monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
        monkeypatch.setenv("BOARD_STATE", short)
        for key in (
            "BOARD_AS", "BOARD_AGENT", "BOARD_TOKEN", "BOARD_URL",
            "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT",
        ):
            monkeypatch.delenv(key, raising=False)
        yield


@pytest.fixture
def git_root(tmp_path: Path) -> Path:
    """Create a throwaway checkout beneath pytest's temporary root."""
    root = tmp_path / "checkout"
    init_git(root)
    return root.resolve()


def init_git(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, timeout=5)


def init_committed_git(path: Path) -> None:
    init_git(path)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=Board Test",
         "-c", "user.email=board-test@example.invalid", "commit", "-q",
         "--allow-empty", "--no-gpg-sign", "-m", "Initial test commit"],
        check=True, timeout=5,
    )


def add_worktree(repo: Path, path: Path) -> Path:
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(path)],
        check=True, timeout=5,
    )
    return path.resolve()


def legacy_channels(store, agent, channels, *, team=None):
    """Model a migrated window whose v3 channel list contained several channels."""
    import json
    from agent_board.store_identity import ensure_channel

    with store._write():
        kind = team or store._agent(agent).kind
        for channel in channels:
            ensure_channel(store._db, channel)
            store._db.execute("INSERT OR IGNORE INTO teams(channel,name,coordinator,generation) VALUES(?,?,?,1)",
                              (channel, kind, agent))
            store._db.execute("INSERT OR IGNORE INTO team_members(channel,agent,team) VALUES(?,?,?)",
                              (channel, agent, kind))
        store._db.execute("UPDATE agents SET channels=? WHERE name=?", (json.dumps(channels), agent))


@dataclass(frozen=True)
class RecoveryPolicy:
    """Configurable starting values approved in D-18."""

    retry_delays: tuple[int, ...] = (120, 600, 1800)
    codex_retry_delays: tuple[int, ...] = (600, 1800)
    minute_budget: int = 2
    minute_window: int = 60
    hourly_budget: int = 10
    daily_budget: int = 50
    read_quiet: int = 60
    max_read_delay: int = 300
    pickup_hold: int = 1800
    stall_after: int = 3600
    older_share: int = 50
    grant_lifetime: int = 20
    transport_retries: int = 2
    tick: int = 1
    scan_interval: int = 30
    status_interval: int = 45

    def spacing(self, window: str) -> int:
        if window == "hour":
            return self.minute_window + self.tick
        return self.stall_after // self.hourly_budget + 2 * self.minute_window


WAKE_RECOVERY_POLICY = RecoveryPolicy()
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

    def __init__(self, path: Path, method: str) -> None:
        self.path = path
        self.method = method
        self.clock = FakeClock(100)
        self.store = Store(path, clock=self.clock)
        self.sender = self.store.join("recovery-sender", "codex", channels=[_RECOVERY_CHANNEL]).name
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
            self.store._db.execute("UPDATE channels SET git_dir='fixture.git' WHERE channel=?", (_RECOVERY_CHANNEL,))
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

    def resolve(self, question: Event) -> None:
        self.store.answer(self.window.name, cast(str, question.data["question_id"]), "Resolved")

    def read_initial(self, count: int = 1) -> list[Event]:
        questions = self.questions(count)
        self.tick(dispatch.COALESCE_SECONDS)
        assert self.notices[-1][2] == count
        assert self.page().ids == tuple(question.id for question in questions)
        return questions

    def schedule(self, seconds: float = 0) -> list[dispatch.BindingKey]:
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
                gate.wait(timeout=3)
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
            return dispatch.can_send(self.store._db, offer, now)

    def finish(self, offer: dispatch.Dispatch, outcome: dispatch.Outcome) -> bool:
        with self.store._write() as now:
            return dispatch.finish(self.store._db, offer, outcome, now)

    def charged(self) -> int:
        """Read the baseline durable accounting through one fixture seam."""
        with self.store._read():
            return self.store._db.execute(
                """SELECT count(*) FROM wake_dispatch_attempts
                   WHERE agent=? AND state IN ('sent','uncertain','needs_permission')""",
                (self.window.name,),
            ).fetchone()[0]

    @staticmethod
    def notice_id(job: dispatch.Dispatch) -> int:
        """Adapt the current Channel notice identifier independently of a delivery grant."""
        return job.attempt_id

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

    def empty_forward_read(self) -> PendingPage:
        """Request the current forward page, where no unread work has arrived."""
        return self.page(f"e-{self.receipt_mark()}")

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

    def stall_visible(self) -> bool:
        """Adapter for the independent owner-visible alarm in the wake view."""
        return self.delivery_state() == "stalled"

    def clear_permission_hold(self) -> None:
        """Adapt the authenticated activity seam to v2's explicit permission resolution."""
        self.send_outcome = "sent"
        self.doorbells.seen(self.window)


@pytest.fixture
def recovery(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[RecoveryBoard]:
    board = RecoveryBoard(tmp_path / "recovery.sqlite", getattr(request, "param", "claude_channel"))
    try:
        yield board
    finally:
        board.store.close()
