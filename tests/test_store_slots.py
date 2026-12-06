"""Exercise shared slot leases with independent SQLite connections and clocks."""

from contextlib import closing
import json
import multiprocessing
from queue import Empty

import pytest

from agent_board import store_slots as slots
from agent_board.clock import FakeClock
from agent_board.errors import AlreadyExists, InvalidInput, NotAllowed, NotFound, SlotFull
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REVIEWER


def events(store):
    return [(kind, author, json.loads(data)) for kind, author, data in store._db.execute(
        "SELECT type,author,data FROM events WHERE type LIKE 'slot.%' ORDER BY id"
    )]


def test_holder_release_and_independent_names(board):
    first = slots.take(board.store, BUILDER, "suite")
    assert (first.name, first.agent, first.status, first.expires_at) == ("suite", BUILDER, "held", 700)
    with pytest.raises(AlreadyExists):
        slots.take(board.store, BUILDER, "suite")
    assert slots.take(board.store, REVIEWER, "build", ttl=10).status == "held"
    with pytest.raises(NotAllowed):
        slots.release(board.store, COORDINATOR, "suite")
    slots.release(board.store, BUILDER, "suite")
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.take", REVIEWER), ("slot.release", BUILDER)]
    assert events(board.store)[-1][2] == {"slot": "suite", "ticket": first.ticket, "holder": BUILDER}


def test_expiry_survives_restart_and_late_release(board):
    slots.take(board.store, BUILDER, "suite", ttl=10)
    board.clock.advance(10)
    with closing(Store(board.path, clock=board.clock)) as restarted:
        with pytest.raises(NotFound):
            slots.release(restarted, BUILDER, "suite")
        assert [e[0] for e in events(restarted)] == ["slot.take", "slot.expire"]
        assert slots.take(restarted, REVIEWER, "suite").status == "held"
    assert [e[0] for e in events(board.store)] == ["slot.take", "slot.expire", "slot.take"]


def test_fifo_polls_cannot_barge_or_replay_expired_ticket(board):
    slots.take(board.store, BUILDER, "suite", ttl=5)
    head = slots.take(board.store, REVIEWER, "suite", ttl=7, wait=20)
    tail = slots.take(board.store, OBSERVER, "suite")
    assert head.status == tail.status == "waiting" and head.ticket < tail.ticket
    with pytest.raises(AlreadyExists):
        slots.take(board.store, REVIEWER, "suite")
    board.clock.advance(5)
    assert slots.poll(board.store, OBSERVER, "suite", tail.ticket).status == "waiting"
    assert slots.take(board.store, COORDINATOR, "suite", wait=0) is None
    assert slots.poll(board.store, OBSERVER, "suite", head.ticket) is None
    grant = slots.poll(board.store, REVIEWER, "suite", head.ticket)
    assert grant.expires_at == 112 and grant.status == "held"
    board.clock.advance(1)
    assert slots.poll(board.store, REVIEWER, "suite", head.ticket) == grant
    slots.release(board.store, REVIEWER, "suite")
    assert slots.poll(board.store, OBSERVER, "suite", tail.ticket).status == "held"
    assert slots.poll(board.store, REVIEWER, "suite", head.ticket) is None


def test_abandoned_waiter_expires_without_taking_or_delaying_successor(board):
    slots.take(board.store, BUILDER, "suite", ttl=10)
    slots.take(board.store, COORDINATOR, "suite", wait=5)
    last = slots.take(board.store, REVIEWER, "suite", wait=20)
    board.clock.advance(10)
    assert slots.poll(board.store, REVIEWER, "suite", last.ticket).status == "held"
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.expire", None), ("slot.take", REVIEWER)]


def test_guest_reads_own_channel_and_only_host_forces_release(board):
    guest = board.store.join("guest-worker", "codex", channels=["guest-channel"]).name
    slots.take(board.store, BUILDER, "suite")
    own = slots.take(board.store, guest, "build")
    assert slots.who(board.store, guest).slots == [own]
    with pytest.raises(NotAllowed):
        slots.release(board.store, guest, "suite")
    slots.release(board.store, OWNER, "suite")
    assert events(board.store)[-1][:2] == ("slot.release", OWNER)


def test_fault_rolls_back_lease_and_audit_together(board):

    def fail(_):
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
def test_refuse_bad_duration(board, options):
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "suite", **options)
    assert events(board.store) == []


def test_bounds_queue_names_pages_and_capacity(board, monkeypatch):
    monkeypatch.setenv("BOARD_SLOT_QUEUE_LIMIT", "40")
    monkeypatch.setenv("BOARD_SLOT_CAPACITY", "42")
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "private\nmessage")
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "x" * 65)
    slots.take(board.store, BUILDER, "suite")
    for i in range(40):
        agent = board.store.join(f"worker-{i}", "codex", channels=["#ctx-fix"]).name
        assert slots.take(board.store, agent, "suite").status == "waiting"
    with pytest.raises(SlotFull):
        slots.take(board.store, OBSERVER, "suite")
    slots.take(board.store, OBSERVER, "build")
    with pytest.raises(SlotFull):
        slots.take(board.store, OBSERVER, "other")
    with pytest.raises(InvalidInput):
        slots.who(board.store, BUILDER, limit=51)
    first = slots.who(board.store, BUILDER, limit=40)
    second = slots.who(board.store, BUILDER, after=first.next_after, limit=40)
    assert len(first.slots) == 40 and len(second.slots) == 2 and second.next_after is None
    assert len({row.ticket for row in first.slots + second.slots}) == 42


def race_results(workers, results):
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(20)
            assert worker.exitcode == 0
        outcomes = [results.get(timeout=2) for _ in workers]
        with pytest.raises(Empty):
            results.get_nowait()
        return outcomes
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(5)
        results.close()


def race_worker(path, name, barrier, results):
    with closing(Store(path, clock=FakeClock(200))) as store:
        barrier.wait(15)
        grant = slots.take(store, name, "suite", wait=0)
        results.put(grant is not None)


def test_barrier_processes_exactly_one_wins_after_expiry(board):
    slots.take(board.store, BUILDER, "suite", ttl=100)
    actors = (BUILDER, REVIEWER, OBSERVER, COORDINATOR)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(actors))
    results = ctx.Queue()
    workers = [ctx.Process(target=race_worker, args=(board.path, name, barrier, results)) for name in actors]
    assert sum(race_results(workers, results)) == 1
    assert [e[0] for e in events(board.store)] == ["slot.take", "slot.expire", "slot.take"]


@pytest.mark.parametrize(("key", "value"), [
    ("BOARD_SLOT_QUEUE_LIMIT", "501"), ("BOARD_SLOT_QUEUE_LIMIT", "wrong"),
    ("BOARD_SLOT_CAPACITY", "0"), ("BOARD_SLOT_CAPACITY", "5001"),
    ("BOARD_SLOT_NAME_LIMIT", "129"),
])
def test_hostile_server_limit_refused(board, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(InvalidInput):
        slots.take(board.store, BUILDER, "suite")
    assert events(board.store) == []


def test_name_limit_override_applies_to_admission_only(board, monkeypatch):
    name = "a" * 100
    monkeypatch.setenv("BOARD_SLOT_NAME_LIMIT", "100")
    assert slots.take(board.store, BUILDER, name, ttl=6000, wait=600).status == "held"
    monkeypatch.setenv("BOARD_SLOT_NAME_LIMIT", "10")
    with pytest.raises(InvalidInput):
        slots.take(board.store, REVIEWER, name)
    slots.release(board.store, BUILDER, name)


def test_default_queue_limit_under_tenfold_contender_load(board):
    slots.take(board.store, BUILDER, "suite")
    for i in range(500):
        agent = board.store.join(f"contender-{i}", "codex", channels=["#ctx-fix"]).name
        if i < 50:
            assert slots.take(board.store, agent, "suite").status == "waiting"
        else:
            with pytest.raises(SlotFull):
                slots.take(board.store, agent, "suite")
    assert len(slots.who(board.store, BUILDER).slots) == 50
    assert board.store._db.execute("SELECT count(*) FROM slot_tickets").fetchone()[0] == 51


def crashed_holder(path):
    import os
    store = Store(path, clock=FakeClock(100))
    slots.take(store, BUILDER, "suite", ttl=10)
    os._exit(17)  # Leave the committed lease without a release or connection cleanup.


def poll_worker(path, name, ticket, barrier, results):
    with closing(Store(path, clock=FakeClock(110))) as store:
        barrier.wait(15)
        row = slots.poll(store, name, "suite", ticket)
        results.put((name, row.status))


def test_crashed_holder_then_simultaneous_fifo_polls(board):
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
    tickets = [slots.take(board.store, name, "suite").ticket for name in actors]
    barrier = ctx.Barrier(len(actors))
    results = ctx.Queue()
    workers = [ctx.Process(target=poll_worker, args=(board.path, name, ticket, barrier, results))
               for name, ticket in reversed(list(zip(actors, tickets, strict=True)))]
    assert dict(race_results(workers, results)) == {REVIEWER: "held", COORDINATOR: "waiting", OBSERVER: "waiting"}
    assert [e[:2] for e in events(board.store)] == [("slot.take", BUILDER), ("slot.expire", None), ("slot.take", REVIEWER)]


def test_capacity_sweep_recovers_five_hundred_crashed_jobs(board):
    for i in range(500):
        slots.take(board.store, BUILDER, f"job-{i}", ttl=1)
    with pytest.raises(SlotFull):
        slots.take(board.store, BUILDER, "overflow")
    board.clock.advance(1)
    successor = slots.take(board.store, REVIEWER, "suite", wait=0)
    assert slots.who(board.store, REVIEWER).slots == [successor]
    assert board.store._db.execute("SELECT count(*) FROM events WHERE type='slot.expire'").fetchone()[0] == 500
