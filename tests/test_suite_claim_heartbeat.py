"""Exercise suite heartbeats over the Unix socket and abandon real client processes."""

from contextlib import closing, contextmanager
import multiprocessing
from uuid import uuid4

import pytest

from agent_board import store_slots
from agent_board.errors import SessionReplaced
from agent_board.store import Store
from agent_board.store_repo import head
from conftest import BUILDER, REVIEWER
from helpers_server import http_board
from test_reclaim_store import recovery
from waits import MUST_HAPPEN


def slot_client(board, pipe, ttl):
    attempt = uuid4().hex
    with pipe:
        def request(action, **fields):
            return board.ok("POST", "/slots/" + action, as_agent=BUILDER, body={"name": "suite", "attempt": attempt, **fields})

        grant = request("take", ttl=ttl)
        pipe.send(grant["status"])
        while pipe.recv() == "renew":
            renewed = request("renew", ticket=grant["ticket"])
            pipe.send(renewed["status"])


@contextmanager
def running_client(board, ttl, status):
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=slot_client, args=(board, child, ttl))
    with parent, child:
        process.start()
        child.close()
        try:
            assert parent.poll(MUST_HAPPEN) and parent.recv() == status
            yield parent
        finally:
            process.kill()
            process.join(timeout=5)
            assert not process.is_alive()
            process.close()


@pytest.mark.parametrize("ttl", [1200, 1800, 14400])
def test_suite_process_pulses_keep_claim_and_death_stops_renewal(http_board, ttl):
    board = http_board
    task, claim_id = board.start()
    with closing(Store(board.database, clock=board.clock)) as store:
        with running_client(board, ttl, "held") as parent:
            for elapsed in (0, ttl / 3, ttl / 3):
                board.clock.advance(elapsed)
                parent.send("renew")
                assert parent.poll(MUST_HAPPEN) and parent.recv() == "held"
                assert store.handoff(REVIEWER, task, snapshot=True).state == "building"
            until = store.claim_status(BUILDER, task, claim_id).lease_until
            assert until == board.clock.now() + max(600, ttl / 3) + 30

        # Other callers see the abandoned holder while its ticket is valid.
        # Their reads cannot move the dead process's claim deadline.
        board.clock.advance(until - board.clock.now() - 1)
        row, = board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]
        assert row["agent"] == BUILDER and row["status"] == "held"
        stray = board.call("POST", "/slots/renew", as_agent=BUILDER,
                           body={"name": "suite", "ticket": row["ticket"], "attempt": uuid4().hex})
        assert stray.data["error"] == "slot_lost"
        assert store.claim_status(BUILDER, task, claim_id).lease_until == until
        board.clock.advance(1)
        assert store.expire_due() == 1
        assert store.handoff(REVIEWER, task, snapshot=True).state == "stale"


def test_abandoned_suite_queue_and_refused_heartbeat_cannot_extend_claim(http_board):
    board = http_board
    task, claim_id = board.start()
    holder = board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite"})
    with running_client(board, 14400, "waiting"):
        pass  # Kill the process immediately after it acquires a queue ticket.
    with closing(Store(board.database, clock=board.clock)) as store:
        board.clock.advance(1)
        rows = board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]
        assert [row["status"] for row in rows] == ["held", "waiting"]
        until = store.claim_status(BUILDER, task, claim_id).lease_until
        for ticket in (holder["ticket"], rows[1]["ticket"]):
            reply = board.call("POST", "/slots/renew", as_agent=BUILDER, body={"name": "suite", "ticket": ticket})
            assert reply.data["error"] == "slot_lost"
            assert store.claim_status(BUILDER, task, claim_id).lease_until == until
        board.clock.advance(until - board.clock.now())
        assert store.expire_due() == 1


@pytest.mark.parametrize("phase", ["in_review", "passed_review", "fixing"])
def test_suite_pulse_follows_review_transitions(recovery, phase):
    r = recovery
    grant = store_slots.take(r.store, BUILDER, "suite", ttl=14400)
    commit = head(r.checkout)
    review = r.store.review_request(BUILDER, r.task, r.claim.id, commit)
    if phase != "in_review":
        result = "pass" if phase == "passed_review" else "findings"
        r.store.verdict(REVIEWER, r.task, commit, result, "Reviewed", cause=review.id)
    r.clock.advance(30)
    store_slots.renew(r.store, BUILDER, "suite", grant.ticket, proof=r.proof)
    assert r.handoff().state == phase
    assert r.store.claim_status(BUILDER, r.task, r.claim.id).lease_until == (r.clock.now() + 4830 if phase == "fixing" else None)


def test_ended_window_cannot_pulse_a_still_held_suite_ticket(recovery):
    r = recovery
    grant = store_slots.take(r.store, BUILDER, "suite", ttl=14400)
    r.clock.advance(1)
    store_slots.renew(r.store, BUILDER, "suite", grant.ticket, proof=r.proof)
    until = r.store.claim_status(BUILDER, r.task, r.claim.id).lease_until
    r.store.resume(r.proof, "codex", cwd=r.checkout)
    r.clock.advance(100)
    with pytest.raises(SessionReplaced):
        store_slots.renew(r.store, BUILDER, "suite", grant.ticket, proof=r.proof)
    assert r.store.claim_status(BUILDER, r.task, r.claim.id).lease_until == until
