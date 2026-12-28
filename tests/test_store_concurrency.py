from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import multiprocessing
from threading import Barrier
import time

import pytest

# Load the store before store_tasks: spawned workers import this module first.
from agent_board.store import Store
from agent_board import store_tasks
from agent_board.errors import AlreadyClaimed, BoardError
from conftest import BUILDER, COORDINATOR, REPLACEMENT
from test_reclaim_store import recovery as recovery
from test_task_move import contend_in_order
from waits import MUST_HAPPEN


def _claim_worker(path, task, worktree, barrier, results):
    from agent_board.clock import FakeClock
    from agent_board.store import Store

    store = Store(path, clock=FakeClock(100))
    try:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            claim = store.claim(BUILDER, task, worktree=worktree)
        except AlreadyClaimed as error:
            results.put(error.code)
        else:
            results.put(claim.id)
    finally:
        store.close()


def test_eight_real_processes_race_for_one_claim(board):
    task = board.create()
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(8)
    results = context.Queue()
    workers = [
        context.Process(target=_claim_worker, args=(board.path, task, board.worktree, barrier, results))
        for _ in range(8)
    ]
    try:
        for process in workers:
            process.start()
        deadline = time.monotonic() + 20
        for process in workers:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
            assert process.exitcode == 0
        outcomes = [results.get(timeout=max(0.0, deadline - time.monotonic())) for _ in workers]
        assert outcomes.count("already_claimed") == 7
        winner, = [result for result in outcomes if result != "already_claimed"]
        assert board.store.claim_check(BUILDER, task, winner).id == winner
        assert [event.type for event in board.store.read_thread(BUILDER, task)] == [
            "task.create", "claim",
        ]
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()


def _stale_cause(recovery):
    recovery.expire()
    assert recovery.store.expire_due() == 1
    return recovery.events("state.stale")[-1].id


def _route(store, recovery, builder, cause):
    """Route the stale task as the CLI will: with the state and claim the lead observed."""
    return store_tasks.assign(
        store, COORDINATOR, recovery.task, builder, None, None, None,
        cause=cause, expected_state="stale", expected_claim=recovery.claim.id,
    )


def _live_claims(recovery):
    return [tuple(row) for row in recovery.store._db.execute(
        "SELECT agent,superseded FROM claims WHERE task_id=? AND superseded=0", (int(recovery.task[1:]),),
    )]


def _race(recovery, lead):
    """Start the lead's routing and the holder's reclaim together on two connections."""
    barrier = Barrier(2, timeout=5)

    def run(operation):
        with closing(Store(recovery.database, clock=recovery.clock)) as store:
            barrier.wait()
            try:
                return recovery.reclaim(store) if operation == "reclaim" else lead(store)
            except BoardError as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        reclaim = pool.submit(run, "reclaim")
        routed = pool.submit(run, "lead")
        return reclaim.result(timeout=10), routed.result(timeout=10)


def test_lead_handover_races_holder_reclaim_with_one_winner(recovery):
    cause = _stale_cause(recovery)
    reclaimed, moved = _race(recovery, lambda store: _route(store, recovery, REPLACEMENT, cause))
    failures = [result for result in (reclaimed, moved) if isinstance(result, BoardError)]
    assert len(failures) == 1 and failures[0].code == "claim_changed"
    assert len(recovery.events("claim.reclaimed")) + len(recovery.events("task.move")) == 1
    live = _live_claims(recovery)
    if isinstance(moved, BoardError):
        assert live == [(BUILDER, 0)] and recovery.handoff().state == "building"
    else:
        assert live == [] and recovery.handoff().state == "ready"
        assert recovery.handoff().builder == REPLACEMENT


@pytest.mark.parametrize("lead_first", [False, True])
def test_lead_handover_and_holder_reclaim_in_both_orders(recovery, lead_first, monkeypatch):
    cause = _stale_cause(recovery)
    outcome = {}
    with closing(Store(recovery.database, clock=recovery.clock)) as lead, \
            closing(Store(recovery.database, clock=recovery.clock)) as holder:

        def hand_over():
            try:
                outcome["lead"] = _route(lead, recovery, REPLACEMENT, cause)
            except BoardError as error:
                outcome["lead"] = error

        def reclaim():
            try:
                outcome["holder"] = recovery.reclaim(holder)
            except BoardError as error:
                outcome["holder"] = error

        order = [(lead, hand_over), (holder, reclaim)]
        if not lead_first:
            order.reverse()
        contend_in_order(*order, monkeypatch)
    loser = outcome["holder"] if lead_first else outcome["lead"]
    assert isinstance(loser, BoardError) and loser.code == "claim_changed"
    if lead_first:
        assert _live_claims(recovery) == [] and recovery.handoff().builder == REPLACEMENT
    else:
        assert _live_claims(recovery) == [(BUILDER, 0)]


def test_recovery_reset_races_holder_reclaim(recovery):
    cause = _stale_cause(recovery)
    reclaimed, reset = _race(recovery, lambda store: _route(store, recovery, BUILDER, cause))
    assert not isinstance(reclaimed, BoardError)
    if isinstance(reset, BoardError):
        assert reset.code == "claim_changed"
    else:
        assert reset.data["recovery"] == "reset"
    assert _live_claims(recovery) == [(BUILDER, 0)]
    assert recovery.handoff().claim_id == reclaimed[0].id


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize("reset_first", [False, True])
def test_recovery_reset_and_reclaim_in_both_orders(recovery, reset_first, observed, monkeypatch):
    cause = _stale_cause(recovery)
    outcome = {}
    with closing(Store(recovery.database, clock=recovery.clock)) as lead, \
            closing(Store(recovery.database, clock=recovery.clock)) as holder:

        def reset():
            try:
                if observed:
                    outcome["lead"] = _route(lead, recovery, BUILDER, cause)
                else:
                    outcome["lead"] = store_tasks.assign(lead, COORDINATOR, recovery.task, BUILDER, None, None, None,
                                                         cause=cause)
            except BoardError as error:
                outcome["lead"] = error

        def reclaim():
            outcome["holder"] = recovery.reclaim(holder)

        order = [(lead, reset), (holder, reclaim)]
        if not reset_first:
            order.reverse()
        contend_in_order(*order, monkeypatch)
    if reset_first:
        assert outcome["lead"].data["recovery"] == "reset"
    else:
        assert outcome["lead"].code == ("claim_changed" if observed else "invalid_transition")
        assert outcome["lead"].details.get("why") in (None if observed else "builder_active",)
    assert _live_claims(recovery) == [(BUILDER, 0)]
    assert recovery.handoff().claim_id == outcome["holder"][0].id
