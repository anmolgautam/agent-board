"""Recovery contracts for lost and unfinished wake deliveries."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from agent_board import api_wake, cli_pickup, server_wait, store_actions, store_wake
from agent_board import store_wake_dispatch as dispatch
from agent_board.clock import FakeClock
from agent_board.pickup_runtime import _Doorbells
from agent_board.store import Event, Store
from agent_board.store_discussion import MAX_OPEN_QUESTIONS
from agent_board.wake_channel_registry import ChannelRegistry


@dataclass(frozen=True)
class RecoveryPolicy:
    """Configurable starting values approved in D-18."""

    retry_delays: tuple[int, ...] = (120, 600, 1800)
    hourly_budget: int = 10
    daily_budget: int = 50
    read_quiet: int = 60
    max_read_delay: int = 300
    stall_after: int = 3600
    older_share: int = 50
    grant_lifetime: int = 20


POLICY = RecoveryPolicy()
PAGE = 50
TURN = 200
_CHANNEL = "general"
_THREAD = "13131313-1313-4313-8313-131313131313"


@dataclass(frozen=True)
class PendingPage:
    ids: tuple[str, ...]
    cursor: str | None


class RecoveryBoard:
    """Drive real dispatch and wake reads without a running worker or host."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.clock = FakeClock(100)
        self.store = Store(path, clock=self.clock)
        self.sender = self.store.join("recovery-sender", "codex", channels=[_CHANNEL]).name
        self.window = self.store.join("recovery-window", "claude", channels=[_CHANNEL])
        self.key = dispatch.BindingKey(self.window.name, 1)
        self.store.coordinator_take(self.sender, _CHANNEL)
        self.notices: list[tuple[float, dispatch.Dispatch, int]] = []
        # Fixture-only setup of a verified binding. Tasks and dispatch use the normal store paths.
        with self.store._write() as now:
            self.store._db.execute("UPDATE channels SET git_dir='fixture.git' WHERE channel=?", (_CHANNEL,))
            self.store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                   generation,generation_floor,channel,repo_id,expires_at)
                   SELECT ?,'claude_channel',?,'verified',?,?,1,1,channel,repo_id,?
                   FROM channels WHERE channel=?""",
                (self.window.name, _THREAD, self.window.handle, now, now + store_wake.BINDING_LEASE_SECONDS, _CHANNEL),
            )
        self.doorbells = self.wire(self.store)

    def wire(self, store: Store) -> _Doorbells:
        def send(job: dispatch.Dispatch, count: int, timeout: float) -> dispatch.Outcome:
            self.notices.append((self.clock.now(), job, count))
            return "sent"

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
            task = self.store.create_task(self.sender, _CHANNEL, "Recovery fixture", team="codex")
            for index in range(start, min(start + MAX_OPEN_QUESTIONS, count)):
                events.append(self.store.ask(self.sender, task.task_id, self.window.name, f"Question {index}"))
        return events

    def resolve(self, question: Event) -> None:
        self.store.answer(self.window.name, cast(str, question.data["question_id"]), "Resolved")

    def tick(self, seconds: float = 0) -> None:
        self.clock.advance(seconds)
        for key in self.doorbells._scan():
            self.doorbells.deliver(key)

    def page(self, cursor: str | None = None) -> PendingPage:
        query = {"mode": "wake", "limit": str(PAGE)}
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

    def receipt(self) -> tuple[int, float]:
        with self.store._read():
            mark, read_at = self.store._db.execute(
                "SELECT received_event_id,received_at FROM wake_dispatch WHERE agent=? AND generation=?",
                (self.key.agent, self.key.generation),
            ).fetchone()
        return mark, read_at

    def event_total(self) -> int:
        with self.store._read():
            return self.store._db.execute("SELECT count(*) FROM events").fetchone()[0]

    def show(self) -> str:
        channels = ChannelRegistry(clock=self.clock.now)
        channels.register(self.window.name, self.window.handle, _THREAD, _THREAD, capacity=1)
        view, _ = api_wake.dispatch(
            self.store, self.window.name, self.window.handle, "GET", "/wake", {}, wake_available=True, channels=channels,
        )
        return cli_pickup._wake_format("show", view)[0].casefold()


@pytest.fixture
def recovery(tmp_path: Path) -> Iterator[RecoveryBoard]:
    board = RecoveryBoard(tmp_path / "recovery.sqlite")
    try:
        yield board
    finally:
        board.store.close()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: unreceived accepted notice strands newer duties")
def test_lost_send_then_new_work_is_recovered_after_restart(recovery: RecoveryBoard) -> None:
    original, = recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    assert [(job.event_id, count) for _, job, count in recovery.notices] == [(int(original.id[2:]), 1)]

    newer, = recovery.questions(1)
    recovery.restart()
    recovery.tick(POLICY.retry_delays[0])

    assert [job.event_id for _, job, _ in recovery.notices[1:]] == [int(newer.id[2:])], (
        "The newer duty needs a notice despite a lost earlier send"
    )
    assert newer.id in recovery.page().ids


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no reminders below the forward receipt")
def test_read_unanswered_questions_receive_a_reminder_without_new_events(recovery: RecoveryBoard) -> None:
    original = recovery.questions(3)
    recovery.tick(dispatch.COALESCE_SECONDS)
    assert len(recovery.notices) == 1
    assert recovery.page().ids == tuple(event.id for event in original)
    received, read_at = recovery.receipt()
    before = recovery.event_total()
    assert received == int(original[-1].id[2:])

    recovery.tick(max(POLICY.retry_delays[0], POLICY.read_quiet))

    assert [count for _, _, count in recovery.notices] == [3, 3], "Open, already-read questions need a reminder"
    first, reminder = (notice[1] for notice in recovery.notices)
    assert reminder.attempt_id != first.attempt_id
    assert recovery.receipt() == (received, read_at)
    assert recovery.event_total() == before
    assert recovery.page().ids == tuple(event.id for event in original)
    latest_mark, latest_read = recovery.receipt()
    assert latest_mark == received
    assert latest_read > read_at


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: final send check ignores just-resolved duties")
def test_resolving_the_last_duty_after_reservation_keeps_the_host_silent(
    recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    question, = recovery.questions(1)
    write = recovery.store._write
    resolved = False

    @contextmanager
    def resolve_after_lease() -> Iterator[float]:
        nonlocal resolved
        with write() as now:
            yield now
        with recovery.store._read():
            leased = recovery.store._db.execute(
                "SELECT 1 FROM wake_dispatch_attempts WHERE agent=? AND state='dispatching'",
                (recovery.window.name,),
            ).fetchone()
        if leased and not resolved:
            resolved = True
            recovery.resolve(question)

    monkeypatch.setattr(recovery.store, "_write", resolve_after_lease)
    recovery.tick(dispatch.COALESCE_SECONDS)

    assert resolved, "The question must resolve after the worker's lease commits"
    assert not recovery.notices, "A completed duty must not reach the transport"


@pytest.mark.parametrize("observation", ["reminder", "needs owner", "stall"], ids=["bounded-delay", "owner-escalation", "stall-alarm"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no reminder or visible stall under unrelated activity")
def test_unrelated_posts_do_not_prevent_reminders_or_owner_visibility(
    recovery: RecoveryBoard, observation: str,
) -> None:
    question, = recovery.questions(1)
    recovery.tick(dispatch.COALESCE_SECONDS)
    assert recovery.page().ids == (question.id,)
    started = recovery.clock.now()
    noise_interval = 45

    for _ in range((POLICY.stall_after - 1) // noise_interval):
        recovery.store.post(recovery.window.name, question.task_id, "Unrelated status update")
        recovery.tick(noise_interval)

    if observation == "stall":
        assert "stall" not in recovery.show(), "The independent alarm must wait for the stall deadline"
    recovery.store.post(recovery.window.name, question.task_id, "Unrelated status update")
    recovery.tick(noise_interval)

    if observation == "reminder":
        latest = started + POLICY.retry_delays[0] + POLICY.max_read_delay + noise_interval
        assert any(at <= latest for at, _, _ in recovery.notices[1:]), "Chatter delayed the reminder past its bound"
    else:
        assert observation in recovery.show(), f"Wake show did not surface {observation!r} after the stall deadline"
