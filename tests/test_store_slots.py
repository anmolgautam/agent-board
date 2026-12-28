"""Exercise shared slot leases with independent SQLite connections and clocks."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
import json
import multiprocessing
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from pathlib import Path
from threading import Barrier
from typing import Any
from queue import Empty

import pytest

from agent_board import store_slots as slots
from agent_board.clock import FakeClock
from agent_board.errors import AlreadyExists, InvalidInput, InvalidSlotConfig, NotAllowed, SlotExpired, SlotFull
from agent_board.store import Store
from conftest import Board, BUILDER, COORDINATOR, OBSERVER, OWNER, REVIEWER
from waits import MUST_HAPPEN


def require_ticket(row: slots.Ticket | None) -> slots.Ticket:
    assert row is not None
    return row


def events(store: Store) -> list[tuple[str, str | None, dict[str, object]]]:
    return [(kind, author, json.loads(data)) for kind, author, data in store._db.execute(
        "SELECT type,author,data FROM events WHERE type LIKE 'slot.%' ORDER BY id"
    )]


def test_holder_release_and_independent_names(board: Board) -> None:
    first = require_ticket(slots.take(board.store, BUILDER, "suite"))
    assert (first.name, first.agent, first.status, first.expires_at) == ("suite", BUILDER, "held", 700)
    with pytest.raises(AlreadyExists):
        slots.take(board.store, BUILDER, "suite")
    assert require_ticket(slots.take(board.store, REVIEWER, "build", ttl=10)).status == "held"
    with pytest.raises(NotAllowed):
        slots.release(board.store, COORDINATOR, "suite")
    slots.release(board.store, BUILDER, "suite")
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.take", REVIEWER), ("slot.release", BUILDER)]
    assert events(board.store)[-1][2] == {"slot": "suite", "ticket": first.ticket, "holder": BUILDER}


def test_expiry_survives_restart_and_late_release(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite", ttl=10)
    board.clock.advance(10)
    with closing(Store(board.path, clock=board.clock)) as restarted:
        with pytest.raises(SlotExpired):
            slots.release(restarted, BUILDER, "suite")
        assert [e[0] for e in events(restarted)] == ["slot.take", "slot.expire"]
        assert require_ticket(slots.take(restarted, REVIEWER, "suite")).status == "held"
    assert [e[0] for e in events(board.store)] == ["slot.take", "slot.expire", "slot.take"]


def test_fifo_polls_cannot_barge_or_replay_expired_ticket(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite", ttl=5)
    head = require_ticket(slots.take(board.store, REVIEWER, "suite", ttl=7, wait=20))
    tail = require_ticket(slots.take(board.store, OBSERVER, "suite"))
    assert head.status == tail.status == "waiting" and head.ticket < tail.ticket
    assert require_ticket(slots.take(board.store, REVIEWER, "suite")).ticket == head.ticket
    board.clock.advance(3)
    assert require_ticket(slots.poll(board.store, REVIEWER, "suite", head.ticket)).status == "waiting"
    board.clock.advance(2)
    assert require_ticket(slots.poll(board.store, OBSERVER, "suite", tail.ticket)).status == "waiting"
    assert slots.take(board.store, COORDINATOR, "suite", wait=0) is None
    assert slots.poll(board.store, OBSERVER, "suite", head.ticket) is None
    grant = require_ticket(slots.poll(board.store, REVIEWER, "suite", head.ticket))
    assert grant.expires_at == 112 and grant.status == "held"
    board.clock.advance(1)
    assert slots.poll(board.store, REVIEWER, "suite", head.ticket) == grant
    slots.release(board.store, REVIEWER, "suite")
    assert require_ticket(slots.poll(board.store, OBSERVER, "suite", tail.ticket)).status == "held"
    assert slots.poll(board.store, REVIEWER, "suite", head.ticket) is None


def test_abandoned_waiter_expires_without_taking_or_delaying_successor(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite", ttl=10)
    slots.take(board.store, COORDINATOR, "suite", wait=5)
    last = require_ticket(slots.take(board.store, REVIEWER, "suite", wait=20))
    board.clock.advance(10)
    assert require_ticket(slots.poll(board.store, REVIEWER, "suite", last.ticket)).status == "held"
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.expire", None), ("slot.take", REVIEWER)]


def test_guest_reads_own_channel_and_only_host_forces_release(board: Board) -> None:
    guest = board.store.join("guest-worker", "codex", channels=["guest-channel"]).name
    slots.take(board.store, BUILDER, "suite")
    own = require_ticket(slots.take(board.store, guest, "build"))
    assert slots.who(board.store, guest).slots == [own]
    with pytest.raises(NotAllowed):
        slots.release(board.store, guest, "suite")
    slots.release(board.store, OWNER, "suite")
    assert events(board.store)[-1][:2] == ("slot.release", OWNER)


def test_fault_rolls_back_lease_and_audit_together(board: Board) -> None:

    def fail(_: str) -> None:
        raise RuntimeError("injected")

    for action in ("take", "release", "expire"):
        board.store._event_fault = fail
        with pytest.raises(RuntimeError, match="injected"):
            if action == "take":
                slots.take(board.store, BUILDER, "suite", ttl=1)
            elif action == "release":
                slots.release(board.store, BUILDER, "suite")
            else:
                slots.who(board.store, BUILDER)
        board.store._event_fault = None
        if action == "take":
            assert events(board.store) == []
            slots.take(board.store, BUILDER, "suite", ttl=1)
        elif action == "release":
            assert slots.who(board.store, BUILDER).slots[0].agent == BUILDER
            board.clock.advance(1)
    assert slots.who(board.store, BUILDER).slots == []
    assert [e[0] for e in events(board.store)] == ["slot.take", "slot.expire"]


@pytest.mark.parametrize("options", [
    {"ttl": 0}, {"ttl": 14401}, {"ttl": True}, {"wait": -1}, {"wait": 3601},
])
def test_refuse_bad_duration(board: Board, options: dict[str, Any]) -> None:
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "suite", **options)
    assert events(board.store) == []


def test_bounds_queue_names_pages_and_capacity(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOARD_SLOT_QUEUE_LIMIT", "40")
    monkeypatch.setenv("BOARD_SLOT_CAPACITY", "42")
    board: Board = request.getfixturevalue("board")
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "private\nmessage")
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "x" * 65)
    slots.take(board.store, BUILDER, "suite")
    for i in range(40):
        agent = board.store.join(f"worker-{i}", "codex", channels=["#ctx-fix"]).name
        assert require_ticket(slots.take(board.store, agent, "suite")).status == "waiting"
    with pytest.raises(SlotFull):
        slots.take(board.store, OBSERVER, "suite")
    slots.take(board.store, OBSERVER, "build")
    with pytest.raises(SlotFull):
        slots.take(board.store, OBSERVER, "other")
    with pytest.raises(InvalidInput):
        slots.who(board.store, BUILDER, limit=51)
    first = slots.who(board.store, BUILDER, limit=40)
    assert first.next_after is not None
    second = slots.who(board.store, BUILDER, after=first.next_after, limit=40)
    assert len(first.slots) == 40 and len(second.slots) == 2 and second.next_after is None
    assert len({row.ticket for row in first.slots + second.slots}) == 42


def race_results[T](workers: Sequence[BaseProcess], results: Queue[T]) -> list[T]:
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(20)
            assert worker.exitcode == 0
        outcomes = [results.get(timeout=MUST_HAPPEN) for _ in workers]
        with pytest.raises(Empty):
            results.get_nowait()
        return outcomes
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(5)
        results.close()


def race_worker(path: Path, name: str, barrier: Barrier, results: Queue[bool]) -> None:
    with closing(Store(path, clock=FakeClock(200))) as store:
        barrier.wait(MUST_HAPPEN)
        grant = slots.take(store, name, "suite", wait=0)
        results.put(grant is not None)


def test_barrier_processes_exactly_one_wins_after_expiry(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite", ttl=100)
    actors = (BUILDER, REVIEWER, OBSERVER, COORDINATOR)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(actors))
    results: Queue[bool] = ctx.Queue()
    workers = [ctx.Process(target=race_worker, args=(board.path, name, barrier, results)) for name in actors]
    assert sum(race_results(workers, results)) == 1
    assert [e[0] for e in events(board.store)] == ["slot.take", "slot.expire", "slot.take"]


@pytest.mark.parametrize(("key", "value"), [
    ("BOARD_SLOT_QUEUE_LIMIT", "501"), ("BOARD_SLOT_QUEUE_LIMIT", "wrong"),
    ("BOARD_SLOT_CAPACITY", "0"), ("BOARD_SLOT_CAPACITY", "5001"),
    ("BOARD_SLOT_NAME_LIMIT", "129"), ("BOARD_SLOT_AGENT_LIMIT", "0"),
])
def test_hostile_server_limit_refused(board: Board, monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    monkeypatch.setenv(key, value)
    with pytest.raises(InvalidSlotConfig):
        Store(board.path).close()
    assert events(board.store) == []


def test_name_limit_override_applies_to_admission_only(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "a" * 100
    monkeypatch.setenv("BOARD_SLOT_NAME_LIMIT", "100")
    board: Board = request.getfixturevalue("board")
    assert require_ticket(slots.take(board.store, BUILDER, name, ttl=6000, wait=600)).status == "held"
    monkeypatch.setenv("BOARD_SLOT_NAME_LIMIT", "10")
    with closing(Store(board.path, clock=board.clock)) as reopened:
        with pytest.raises(InvalidInput):
            slots.take(reopened, REVIEWER, name)
        slots.release(reopened, BUILDER, name)


def test_default_queue_limit_under_tenfold_contender_load(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite")
    for i in range(500):
        agent = board.store.join(f"contender-{i}", "codex", channels=["#ctx-fix"]).name
        if i < 50:
            assert require_ticket(slots.take(board.store, agent, "suite")).status == "waiting"
        else:
            with pytest.raises(SlotFull):
                slots.take(board.store, agent, "suite")
    assert len(slots.who(board.store, BUILDER).slots) == 50
    assert board.store._db.execute("SELECT count(*) FROM slot_tickets").fetchone()[0] == 51


def crashed_holder(path: Path) -> None:
    import os
    store = Store(path, clock=FakeClock(100))
    slots.take(store, BUILDER, "suite", ttl=10)
    os._exit(17)  # Leave the committed lease without a release or connection cleanup.


def poll_worker(path: Path, name: str, ticket: int, barrier: Barrier, results: Queue[tuple[str, str]]) -> None:
    with closing(Store(path, clock=FakeClock(110))) as store:
        barrier.wait(MUST_HAPPEN)
        row = require_ticket(slots.poll(store, name, "suite", ticket))
        results.put((name, row.status))


def test_crashed_holder_then_simultaneous_fifo_polls(board: Board) -> None:
    ctx = multiprocessing.get_context("spawn")
    holder = ctx.Process(target=crashed_holder, args=(board.path,))
    holder.start()
    holder.join(15)
    try:
        assert holder.exitcode == 17
    finally:
        if holder.is_alive():
            holder.terminate()
            holder.join(5)

    actors = (REVIEWER, COORDINATOR, OBSERVER)
    tickets = [require_ticket(slots.take(board.store, name, "suite")).ticket for name in actors]
    for _ in range(3):
        board.clock.advance(3)
        for actor, ticket in zip(actors, tickets, strict=True):
            assert require_ticket(slots.poll(board.store, actor, "suite", ticket)).status == "waiting"
    barrier = ctx.Barrier(len(actors))
    results: Queue[tuple[str, str]] = ctx.Queue()
    workers = [ctx.Process(target=poll_worker, args=(board.path, name, ticket, barrier, results))
               for name, ticket in reversed(list(zip(actors, tickets, strict=True)))]
    assert dict(race_results(workers, results)) == {REVIEWER: "held", COORDINATOR: "waiting", OBSERVER: "waiting"}
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.expire", None), ("slot.take", REVIEWER)]


def test_capacity_sweep_recovers_five_hundred_crashed_jobs(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOARD_SLOT_AGENT_LIMIT", "500")
    board: Board = request.getfixturevalue("board")
    for i in range(500):
        slots.take(board.store, BUILDER, f"job-{i}", ttl=1)
    with pytest.raises(SlotFull):
        slots.take(board.store, BUILDER, "overflow")
    board.clock.advance(1)
    successor = require_ticket(slots.take(board.store, REVIEWER, "suite", wait=0))
    assert slots.who(board.store, REVIEWER).slots == [successor]
    assert board.store._db.execute("SELECT count(*) FROM events WHERE type='slot.expire'").fetchone()[0] == 500


def test_dead_head_yields_to_a_live_waiter(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite")
    slots.take(board.store, REVIEWER, "suite", wait=600)
    live = require_ticket(slots.take(board.store, OBSERVER, "suite", wait=600))
    slots.release(board.store, BUILDER, "suite")
    for _ in range(5):
        board.clock.advance(1)
        live = require_ticket(slots.poll(board.store, OBSERVER, "suite", live.ticket))
    assert live.status == "held"


def test_retake_keeps_ticket_and_original_wait_deadline(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite")
    first = require_ticket(slots.take(board.store, REVIEWER, "suite", wait=8))
    board.clock.advance(3)
    assert require_ticket(slots.take(board.store, REVIEWER, "suite", wait=100)).ticket == first.ticket
    board.clock.advance(3)
    assert require_ticket(slots.poll(board.store, REVIEWER, "suite", first.ticket)).expires_at == 108
    board.clock.advance(2)
    assert slots.poll(board.store, REVIEWER, "suite", first.ticket) is None


def test_host_helper_controls_both_powers(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    guest = board.store.join("guest-worker", "codex", channels=["guest-channel"]).name
    ticket = require_ticket(slots.take(board.store, BUILDER, "suite"))
    monkeypatch.setattr(board.store, "_is_host", lambda actor: actor == guest)
    assert slots.who(board.store, guest).slots == [ticket]
    slots.release(board.store, guest, "suite")


def test_private_renewal_and_stale_release_are_fenced(board: Board) -> None:
    first = require_ticket(slots.take(board.store, BUILDER, "suite", ttl=3))
    for _ in range(10):
        board.clock.advance(2)
        renewed = slots.renew(board.store, BUILDER, "suite", first.ticket)
        assert renewed.expires_at == board.clock.now() + 3
        assert slots.take(board.store, REVIEWER, "suite", wait=0) is None
    board.clock.advance(3)
    successor = require_ticket(slots.take(board.store, REVIEWER, "suite"))
    with pytest.raises(SlotExpired):
        slots.release(board.store, BUILDER, "suite")
    with pytest.raises(SlotExpired):
        slots.renew(board.store, BUILDER, "suite", first.ticket)
    assert slots.who(board.store, REVIEWER).slots == [successor]


def test_default_agent_cap_counts_waiters_without_starving_others(board: Board) -> None:
    for i in range(7):
        slots.take(board.store, BUILDER, f"job-{i}")
    slots.take(board.store, REVIEWER, "suite")
    queued = require_ticket(slots.take(board.store, BUILDER, "suite"))
    for i in range(80):
        with pytest.raises(SlotFull):
            slots.take(board.store, BUILDER, f"extra-{i}")
    assert require_ticket(slots.take(board.store, BUILDER, "suite")).ticket == queued.ticket
    assert require_ticket(slots.take(board.store, OBSERVER, "independent")).status == "held"


def test_agent_cap_override_and_startup_snapshot(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOARD_SLOT_AGENT_LIMIT", "80")
    with closing(Store(board.path, clock=board.clock)) as store:
        monkeypatch.setenv("BOARD_SLOT_AGENT_LIMIT", "1")
        for i in range(80):
            slots.take(store, BUILDER, f"job-{i}")
        with pytest.raises(SlotFull):
            slots.take(store, BUILDER, "overflow")


def test_server_configuration_refused_before_database_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board.errors import BoardError
    path = tmp_path / "invalid.sqlite"
    monkeypatch.setenv("BOARD_SLOT_CAPACITY", "10000")
    with pytest.raises(BoardError) as error:
        Store(path).close()
    assert error.value.code == "invalid_slot_config" and not path.exists()


def test_expired_holder_has_typed_release_after_takeover(board: Board) -> None:
    from agent_board.errors import BoardError
    slots.take(board.store, BUILDER, "suite", ttl=1)
    board.clock.advance(1)
    slots.take(board.store, REVIEWER, "suite")
    with pytest.raises(BoardError) as error:
        slots.release(board.store, BUILDER, "suite")
    assert error.value.code == "slot_expired"


def test_resumed_wait_cannot_launch_or_withdraw_from_replaced_attempt(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite")
    old = require_ticket(slots.take(board.store, REVIEWER, "suite", attempt="a" * 32))
    new = require_ticket(slots.take(board.store, REVIEWER, "suite", attempt="b" * 32))
    assert old.ticket == new.ticket
    slots.withdraw(board.store, REVIEWER, "suite", attempt="a" * 32)
    slots.release(board.store, BUILDER, "suite")
    assert slots.poll(board.store, REVIEWER, "suite", old.ticket, attempt="a" * 32) is None
    assert require_ticket(slots.poll(board.store, REVIEWER, "suite", new.ticket, attempt="b" * 32)).status == "held"


def resume_worker(path: Path, attempt: str, barrier: Barrier, results: Queue[tuple[int, bool]]) -> None:
    with closing(Store(path, clock=FakeClock(101))) as store:
        req = require_ticket(slots.take(store, REVIEWER, "suite", attempt=attempt))
        barrier.wait(MUST_HAPPEN)
        grant = slots.poll(store, REVIEWER, "suite", req.ticket, attempt=attempt)
        if grant is None:
            slots.withdraw(store, REVIEWER, "suite", attempt=attempt)
        results.put((req.ticket, grant is not None))


def test_concurrent_resumers_only_one_can_start_work(board: Board) -> None:
    slots.take(board.store, BUILDER, "suite")
    waiting = require_ticket(slots.take(board.store, REVIEWER, "suite"))
    slots.release(board.store, BUILDER, "suite")
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    results: Queue[tuple[int, bool]] = ctx.Queue()
    workers = [ctx.Process(target=resume_worker, args=(board.path, tag * 32, barrier, results)) for tag in ("a", "b")]
    assert sorted(race_results(workers, results)) == [(waiting.ticket, False), (waiting.ticket, True)]
    holder, = slots.who(board.store, REVIEWER).slots
    assert holder.agent == REVIEWER and holder.status == "held"


def test_slot_limits_import_does_not_load_store() -> None:
    import subprocess
    import sys
    probe = """import sys
from agent_board.store_slots import SlotLimits
assert 'agent_board.store' not in sys.modules
from agent_board.store import Store
"""
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr
