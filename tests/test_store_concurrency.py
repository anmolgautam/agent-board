import multiprocessing
import time

from agent_board.errors import AlreadyClaimed
from conftest import BUILDER


def _claim_worker(path, task, worktree, barrier, results):
    from agent_board.clock import FakeClock
    from agent_board.store import Store

    store = Store(path, clock=FakeClock(100))
    try:
        barrier.wait(timeout=15)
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
