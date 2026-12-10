"""Claim recovery uses one transaction for the claim and acting window."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError, ClaimChanged, ClaimLost, NotAllowed, SessionReplaced
from agent_board.store import Claim, Store
from agent_board.store_identity import Session
from agent_board.store_repo import Repository, head
from conftest import BUILDER, COORDINATOR, OWNER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git


CHANNEL = "#reclaim"
DAY = 24 * 60 * 60
OTHER_REVIEWER = "claude-reviewer-2"


@dataclass
class Recovery:
    store: Store
    clock: FakeClock
    database: Path
    checkout: Path
    replacement: Path
    task: str
    claim: Claim
    proof: Session = field(repr=False)
    ended: list[Claim]

    def reclaim(self, store=None, *, claim=None, proof=None, checkout=None):
        return (self.store if store is None else store).task_reclaim(
            BUILDER, self.task, self.checkout if checkout is None else checkout,
            from_claim=(self.claim if claim is None else claim).id,
            proof=self.proof if proof is None else proof,
        )

    def expire(self, claim=None, *, delay=0):
        deadline = (self.claim if claim is None else claim).lease_until
        assert deadline is not None
        self.clock.advance(deadline + delay - self.clock.now())

    def handoff(self):
        return self.store.handoff(OWNER, self.task)

    def events(self, kind):
        return [event for event in self.store.read_thread(OWNER, self.task, limit=50) if event.type == kind]


@pytest.fixture
def recovery(tmp_path):
    checkout = tmp_path / "primary"
    init_committed_git(checkout)
    replacement = add_worktree(checkout, tmp_path / "replacement")
    database = tmp_path / "board.sqlite"
    clock = FakeClock(100)
    repository = Repository.inspect(checkout)
    ended: list[Claim] = []
    with closing(Store(database, clock=clock, on_claim_end=ended.append)) as store:
        store.bootstrap_owner("claude", channels=[CHANNEL])
        store.join(COORDINATOR, "claude", channels=[CHANNEL], repository=repository)
        proof = store.join(BUILDER, "codex", channels=[CHANNEL], team="claude", repository=repository)
        store.join(REVIEWER, "claude", channels=[CHANNEL], repository=repository)
        store.join(REPLACEMENT, "codex", channels=[CHANNEL], team="claude", repository=repository)
        store.coordinator_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Recover work", builder=BUILDER, reviewer=REVIEWER).task_id
        claim = store.claim(BUILDER, task, worktree=checkout)
        yield Recovery(store, clock, database, checkout, replacement, task, claim, proof, ended)


def test_recover_at_expiry_fences_original_window_and_claim(recovery):
    with pytest.raises(ClaimChanged):
        recovery.reclaim()
    assert recovery.store.authenticate(recovery.proof).name == BUILDER
    assert recovery.handoff().claim_id == recovery.claim.id

    recovery.expire()
    dirty = recovery.checkout / "draft.txt"
    dirty.write_text("local work")
    new_claim, new_proof = recovery.reclaim()
    assert new_claim.id != recovery.claim.id
    assert new_claim.worktree == str(recovery.checkout)
    assert new_claim.lease_until > recovery.clock.now()
    assert recovery.store.authenticate(new_proof).name == BUILDER
    assert dirty.read_text() == "local work"

    with pytest.raises(SessionReplaced):
        recovery.reclaim()
    with pytest.raises(SessionReplaced):
        recovery.store.authenticate(recovery.proof)
    with pytest.raises(ClaimLost):
        recovery.store.renew(BUILDER, recovery.task, recovery.claim.id)

    assert recovery.handoff().state == "building"
    assert recovery.handoff().claim_id == new_claim.id
    assert recovery.ended == [recovery.claim]
    expired, = recovery.events("state.stale")
    assert expired.data["claim_id"] == recovery.claim.id
    assert expired.data["lease_until"] == recovery.claim.lease_until
    reclaimed, = recovery.events("claim.reclaimed")
    assert reclaimed.data["reclaimed_from"] == recovery.claim.id
    assert reclaimed.data["claim_id"] == new_claim.id
    assert reclaimed.data["head"] == head(recovery.checkout)
    assert "previous_claim" not in reclaimed.data
    assert all(new_proof.secret not in repr(event) for event in (expired, reclaimed))


@pytest.mark.parametrize("delay,allowed", [(DAY - 1, True), (DAY, False)])
def test_stale_age_uses_lease_deadline_even_when_detection_is_late(recovery, delay, allowed):
    recovery.expire(delay=delay)
    if allowed:
        claim, _ = recovery.reclaim()
        assert claim.id != recovery.claim.id
    else:
        with pytest.raises(NotAllowed) as refusal:
            recovery.reclaim()
        assert refusal.value.details.get("reason") == "stale_too_old"
        assert recovery.handoff().state == "stale"
        assert len(recovery.events("state.stale")) == 1
        assert recovery.store.authenticate(recovery.proof).name == BUILDER


def test_reclaim_refuses_legacy_expiry_without_deadline(recovery):
    recovery.expire()
    assert recovery.store.expire_due() == 1
    # Model an older expiry audit record that cannot prove when the lease ended.
    with closing(sqlite3.connect(recovery.database)) as db, db:
        db.execute("UPDATE events SET data=json_remove(data, '$.lease_until') WHERE type='claim.stale'")
    with pytest.raises(NotAllowed) as refusal:
        recovery.reclaim()
    assert refusal.value.details.get("reason") == "stale_too_old"
    assert recovery.handoff().state == "stale"
    assert recovery.events("claim.reclaimed") == []
    assert recovery.store.authenticate(recovery.proof).name == BUILDER


@pytest.mark.parametrize("state", ["in_review", "blocked_owner"])
def test_reclaim_refuses_paused_claims(recovery, state):
    store, task, claim = recovery.store, recovery.task, recovery.claim
    if state == "in_review":
        store.review_request(BUILDER, task, claim.id, head(recovery.checkout))
    else:
        question = store.post(BUILDER, task, "@coordinator Need an owner decision?")
        store.decision_ask(COORDINATOR, task, "Continue?", "Continue", ["Continue", "Stop"],
                           claim_id=claim.id, cause=question.id)
    recovery.expire(delay=DAY)
    with pytest.raises(ClaimChanged):
        recovery.reclaim()
    assert recovery.handoff().state == state
    assert recovery.handoff().claim_id == claim.id
    assert recovery.events("state.stale") == []
    assert store.authenticate(recovery.proof).name == BUILDER


def test_three_recoveries_per_cycle_and_review_resets_count(recovery):
    claim, proof = recovery.claim, recovery.proof
    for _ in range(3):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)

    # Let review pause the third recovery and open a new cycle.
    store, task = recovery.store, recovery.task
    request = store.review_request(BUILDER, task, claim.id, head(recovery.checkout))
    finding = store.verdict(REVIEWER, task, request.data["commit"], "findings", "Keep this finding", cause=request.id)
    fixing_claim = store.renew(BUILDER, task, claim.id)
    recovery.expire(fixing_claim)
    fresh, _ = recovery.reclaim(claim=fixing_claim, proof=proof)
    assert recovery.handoff().state == "fixing"
    assert recovery.handoff().claim_id == fresh.id
    assert recovery.handoff().open_findings == (finding,)
    assert len(recovery.events("claim.reclaimed")) == 4


def test_fourth_recovery_in_same_cycle_refused(recovery):
    claim, proof = recovery.claim, recovery.proof
    for _ in range(3):
        recovery.expire(claim)
        claim, proof = recovery.reclaim(claim=claim, proof=proof)
    recovery.expire(claim)
    with pytest.raises(NotAllowed) as refusal:
        recovery.reclaim(claim=claim, proof=proof)
    assert refusal.value.details.get("reason") == "reclaim_limit"
    assert recovery.handoff().state == "stale"
    assert len(recovery.events("claim.reclaimed")) == 3
    assert recovery.store.authenticate(proof).name == BUILDER


def test_other_live_claim_prevents_window_replacement(recovery):
    recovery.expire()
    store = recovery.store
    other_task = store.create_task(COORDINATOR, CHANNEL, "Independent task",
                                   builder=BUILDER, reviewer=REVIEWER).task_id
    other_claim = store.claim(BUILDER, other_task, worktree=recovery.replacement)
    with pytest.raises(NotAllowed) as refusal:
        recovery.reclaim()
    assert refusal.value.details.get("reason") == "holds_claim"
    assert store.authenticate(recovery.proof).name == BUILDER
    assert store.handoff(OWNER, other_task).claim_id == other_claim.id
    assert recovery.handoff().claim_id == recovery.claim.id


def test_reclaim_refuses_different_checkout_in_same_repository(recovery):
    recovery.expire()
    with pytest.raises(BoardError):
        recovery.reclaim(checkout=recovery.replacement)
    assert recovery.handoff().state == "stale"
    assert recovery.store.authenticate(recovery.proof).name == BUILDER


def test_reviewer_assignment_after_acquisition_keeps_stale_reclaim(recovery):
    recovery.store.join(OTHER_REVIEWER, "claude", channels=[CHANNEL], team=recovery.handoff().team)
    recovery.expire()
    recovery.store.task_assign(COORDINATOR, recovery.task, reviewer=OTHER_REVIEWER)
    claim, proof = recovery.reclaim()
    assert recovery.handoff().state == "building"
    assert recovery.handoff().claim_id == claim.id
    assert recovery.store.authenticate(proof).name == BUILDER


def test_same_reviewer_assignment_is_refused_and_keeps_stale_reclaim(recovery):
    recovery.expire()
    with pytest.raises(BoardError) as refusal:
        recovery.store.task_assign(COORDINATOR, recovery.task, reviewer=REVIEWER)
    assert refusal.value.details.get("why") == "noop_assign"
    claim, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == claim.id


def test_cancellation_refuses_explicit_reclaim(recovery):
    recovery.expire()
    recovery.store.task_cancel(COORDINATOR, recovery.task, "Superseded")
    with pytest.raises(ClaimChanged):
        recovery.reclaim()
    with pytest.raises(ClaimLost):
        recovery.store.renew(BUILDER, recovery.task, recovery.claim.id)
    assert recovery.handoff().state == "cancelled"
    assert recovery.handoff().claim_id is None
    assert recovery.store.authenticate(recovery.proof).name == BUILDER


def test_reclaim_rolls_back_on_failed_event_append(recovery, monkeypatch):
    store = recovery.store
    recovery.expire()
    assert store.expire_due() == 1
    before = store.read_thread(OWNER, recovery.task)
    inbox = store.inbox(BUILDER)
    append = store._append

    def fail_reclaimed(task, kind, *args, **kwargs):
        if kind == "claim.reclaimed":
            raise RuntimeError("fixture append failure")
        return append(task, kind, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_append", fail_reclaimed)
        with pytest.raises(RuntimeError, match="fixture append failure"):
            recovery.reclaim()

    assert store.authenticate(recovery.proof).name == BUILDER
    assert recovery.handoff().state == "stale"
    assert recovery.handoff().claim_id == recovery.claim.id
    assert store.read_thread(OWNER, recovery.task) == before
    assert store.inbox(BUILDER) == inbox

    fresh, _ = recovery.reclaim()
    assert recovery.handoff().claim_id == fresh.id
    assert len(recovery.events("claim.reclaimed")) == 1


@pytest.mark.parametrize("other", ["reclaim", "takeover", "assign", "cancel"])
def test_reclaim_races_other_task_writes(recovery, other):
    recovery.store.join(OTHER_REVIEWER, "claude", channels=[CHANNEL], team=recovery.handoff().team)
    recovery.expire()
    barrier = Barrier(2, timeout=5)

    def run(operation):
        with closing(Store(recovery.database, clock=recovery.clock)) as store:
            barrier.wait()
            try:
                if operation == "reclaim":
                    return recovery.reclaim(store)
                if operation == "takeover":
                    return store.takeover(
                        REPLACEMENT, recovery.task, recovery.replacement,
                        from_claim=recovery.claim.id, base=head(recovery.checkout),
                    )
                if operation == "assign":
                    return store.task_assign(COORDINATOR, recovery.task, reviewer=OTHER_REVIEWER)
                return store.task_cancel(COORDINATOR, recovery.task, "Superseded")
            except BoardError as error:
                return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run, "reclaim")
        second = executor.submit(run, other)
        first_result = first.result(timeout=10)
        second_result = second.result(timeout=10)

    reclaimed = recovery.events("claim.reclaimed")
    assert len(reclaimed) == int(not isinstance(first_result, BoardError)) + int(
        other == "reclaim" and not isinstance(second_result, BoardError)
    )
    if other == "reclaim":
        assert len(reclaimed) == 1
        assert any(isinstance(result, SessionReplaced) for result in (first_result, second_result))
    elif other == "takeover":
        assert len(reclaimed) + len(recovery.events("takeover")) == 1
    elif other == "assign":
        # A reviewer change leaves the builder's claim recoverable in either order.
        assignment, = recovery.events("task.assign")
        assert assignment.data["reviewer"] == OTHER_REVIEWER
        assert len(reclaimed) == 1 and recovery.handoff().state == "building"
        with pytest.raises(BoardError):
            recovery.reclaim()
    else:
        assert not isinstance(second_result, BoardError)
        assert recovery.handoff().state == "cancelled"
        assert recovery.handoff().claim_id is None
