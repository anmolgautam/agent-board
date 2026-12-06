"""Reviewer pools, lead-accepted deltas and the shared review-authority gate."""

import multiprocessing
import time

import pytest

from agent_board import api, store_eligibility
from agent_board.errors import CauseReused, InvalidInput, NotAllowed, NotFound, NotInTeam, StaleVerdict, TooLarge
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER

CHANNEL = "#ctx-fix"
DESK = "claude-desk-2"  # same kind as the reviewer, a different model from the codex builder
CURSOR = "cursor-desk"
CODEX_DESK = "codex-desk"  # same model as the builder
GUEST = "guest-claude"  # stand-in for a guest owner's agent until guest identities exist
COMMIT = "a1b2c30"


def _call(store, actor, method, path, **values):
    return api.dispatch(store, store._agent(actor), method, path, values)


def _pool(store, actor, task, *members):
    return _call(store, actor, "POST", f"/tasks/{task}/reviewer-pool", members=list(members))


def _accept(store, actor, task, commit=COMMIT, reason="One-line delta, reviewed in the thread"):
    return _call(store, actor, "POST", f"/tasks/{task}/review/accept", commit=commit, reason=reason)


@pytest.fixture
def review(board):
    for name, kind in [(DESK, "claude"), (CURSOR, "cursor"), (CODEX_DESK, "codex"), (GUEST, "claude")]:
        board.store.join(name, kind, channels=[CHANNEL], team="claude")
    task, claim = board.start()
    return board, task, claim


def _request(board, task, claim, commit=COMMIT):
    return board.store.review_request(BUILDER, task, claim.id, commit)


def test_same_model_is_one_predicate_for_create_assign_and_claim(board, monkeypatch):
    monkeypatch.setattr(store_eligibility, "_same_model", lambda db, left, right: "0", raising=False)
    created = board.store.create_task(COORDINATOR, CHANNEL, "codex pair", builder=BUILDER, reviewer=REPLACEMENT,
                                      owned_files=["pair/a.py"])
    other = board.create()
    assigned = board.store.task_assign(COORDINATOR, other, reviewer=REPLACEMENT)
    claim = board.store.claim(BUILDER, other, worktree=board.worktree)
    assert created.data["reviewer"] == REPLACEMENT
    assert assigned.data == {"builder": BUILDER, "reviewer": REPLACEMENT, "team": "claude"}
    assert claim.task_id == other


def test_same_model_compares_agent_kinds(board):
    db = board.store._db
    assert store_eligibility.same_model(db, BUILDER, REPLACEMENT)
    assert not store_eligibility.same_model(db, BUILDER, REVIEWER)


# Setting a pool.

def test_lead_sets_pool_and_first_member_becomes_the_reviewer(review):
    board, task, _ = review
    event = _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    assert event["type"] == "review.pool" and event["author"] == COORDINATOR
    assert event["data"] == {"reviewer": REVIEWER, "members": [REVIEWER, DESK, CURSOR]}
    assert {DESK, CURSOR} <= set(event["recipients"])
    assert board.store.handoff(BUILDER, task).reviewer == REVIEWER
    with board.store._read():
        row = board.store._task(int(task[1:]))
        assert store_eligibility.reviewer_pool(board.store._db, row) == (REVIEWER, DESK, CURSOR)


def test_pool_primary_must_be_another_model_than_the_bound_builder(review):
    board, task, _ = review
    with pytest.raises(NotAllowed) as refused:
        _pool(board.store, COORDINATOR, task, CODEX_DESK, DESK)
    assert refused.value.details["reason"] == "reviewer_kind"
    # A same-model member may sit later in the pool; the verdict path refuses it on its own.
    assert _pool(board.store, COORDINATOR, task, DESK, CODEX_DESK)["data"]["reviewer"] == DESK


def test_pool_members_are_validated(review):
    board, task, _ = review
    board.store.join("claude-elsewhere", "claude", channels=["#other"])
    with pytest.raises(NotInTeam):
        _pool(board.store, COORDINATOR, task, REVIEWER, "claude-elsewhere")
    with pytest.raises(NotFound):
        _pool(board.store, COORDINATOR, task, REVIEWER, "nobody-here")
    with pytest.raises(InvalidInput):
        _pool(board.store, COORDINATOR, task, REVIEWER, DESK, REVIEWER)
    with pytest.raises(InvalidInput):
        _pool(board.store, COORDINATOR, task)
    with pytest.raises(InvalidInput):
        _call(board.store, COORDINATOR, "POST", f"/tasks/{task}/reviewer-pool", members=REVIEWER)


def test_pool_size_limit_refuses_one_over_and_takes_ten_times_a_realistic_pool(review):
    board, task, _ = review
    limit = store_eligibility.MAX_REVIEWER_POOL
    assert limit == 32  # a realistic pool is two or three review desks
    names = [f"claude-desk-x{number}" for number in range(limit + 1)]
    for name in names:
        board.store.join(name, "claude", channels=[CHANNEL], team="claude")
    with pytest.raises(TooLarge):
        _pool(board.store, COORDINATOR, task, *names)
    assert len(_pool(board.store, COORDINATOR, task, *names[:limit])["data"]["members"]) == limit


def test_pool_on_a_closed_task_is_refused(review):
    board, task, _ = review
    board.store.task_cancel(COORDINATOR, task, "superseded")
    with pytest.raises(Exception) as refused:
        _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    assert refused.value.code == "invalid_transition"


def test_review_request_reaches_every_pool_member(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    assert {REVIEWER, DESK, CURSOR} <= set(request.recipients)


def test_pool_set_during_review_hands_the_open_request_to_new_members(review):
    board, task, claim = review
    request = _request(board, task, claim)
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    assert request.id in [event.id for event in board.store.inbox(DESK)]


def test_reassigning_a_single_reviewer_ends_the_pool(review):
    board, task, _ = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    board.store.task_assign(COORDINATOR, task, reviewer=REVIEWER)
    with board.store._read():
        assert store_eligibility.reviewer_pool(board.store._db, board.store._task(int(task[1:]))) == ()


def test_assigning_only_a_builder_keeps_the_pool(board):
    for name, kind in [(DESK, "claude")]:
        board.store.join(name, kind, channels=[CHANNEL], team="claude")
    task = board.create()
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, builder=REPLACEMENT)
    with board.store._read():
        assert store_eligibility.reviewer_pool(board.store._db, board.store._task(int(task[1:]))) == (REVIEWER, DESK)


# Owner and guest: one gate decides who shapes a task's review.

def test_guest_agent_cannot_add_itself_to_a_host_task_pool(review):
    board, task, _ = review
    for actor in (GUEST, DESK, BUILDER):
        with pytest.raises(NotAllowed) as refused:
            _pool(board.store, actor, task, REVIEWER, actor)
        assert refused.value.details["reason"] == "not_lead"
    assert _pool(board.store, COORDINATOR, task, REVIEWER, DESK)["type"] == "review.pool"


# Verdicts from pool members.

def test_any_eligible_pool_member_posts_the_verdict(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    verdict = board.store.verdict(DESK, task, COMMIT, "pass", "delta reviewed", cause=request.id)
    assert (verdict.type, verdict.author, verdict.state) == ("verdict", DESK, "passed_review")
    assert board.store.verdict(DESK, task, COMMIT, "pass", "delta reviewed", cause=request.id) == verdict


def test_pool_member_of_the_builders_model_is_refused(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, CODEX_DESK)
    request = _request(board, task, claim)
    with pytest.raises(NotAllowed) as refused:
        board.store.verdict(CODEX_DESK, task, COMMIT, "pass", "", cause=request.id)
    assert refused.value.details["reason"] == "reviewer_kind"
    assert board.store.verdict(REVIEWER, task, COMMIT, "pass", "", cause=request.id).author == REVIEWER


def test_builder_in_the_pool_never_reviews_its_own_task(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, BUILDER, DESK)
    with board.store._write():  # DESK once held a claim on this task, as a replaced builder would
        board.store._db.execute(
            "INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)", (int(task[1:]), DESK),
        )
    request = _request(board, task, claim)
    for former in (BUILDER, DESK):
        with pytest.raises(NotAllowed) as refused:
            board.store.verdict(former, task, COMMIT, "pass", "", cause=request.id)
        assert refused.value.details["reason"] == "same_builder"


def test_agent_outside_the_pool_is_refused(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    request = _request(board, task, claim)
    for outsider in (OBSERVER, GUEST, COORDINATOR):
        with pytest.raises(NotAllowed):
            board.store.verdict(outsider, task, COMMIT, "pass", "", cause=request.id)


def test_pool_members_lose_review_rights_when_a_single_reviewer_replaces_the_pool(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    request = _request(board, task, claim)
    with pytest.raises(NotAllowed):
        board.store.verdict(DESK, task, COMMIT, "pass", "", cause=request.id)
    assert board.store.verdict(OBSERVER, task, COMMIT, "pass", "", cause=request.id).author == OBSERVER


def test_second_pool_verdict_on_the_same_request_is_stale(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    board.store.verdict(CURSOR, task, COMMIT, "findings", "P2 naming", cause=request.id)
    with pytest.raises(StaleVerdict):
        board.store.verdict(DESK, task, COMMIT, "pass", "", cause=request.id)
    assert board.store._db.execute("SELECT count(*) FROM verdicts").fetchone()[0] == 1


def _verdict_worker(path, task, actor, commit, cause, barrier, results):
    from agent_board.clock import FakeClock
    from agent_board.errors import BoardError
    from agent_board.store import Store

    store = Store(path, clock=FakeClock(100), busy_timeout=15)
    try:
        barrier.wait(timeout=15)
        try:
            event = store.verdict(actor, task, commit, "pass", f"{actor} looked", cause=cause)
        except BoardError as error:
            results.put((actor, error.code))
        else:
            results.put((actor, event.id))
    finally:
        store.close()


def test_six_pool_members_race_in_real_processes_and_one_verdict_counts(review):
    board, task, claim = review
    desks = [f"claude-race-{number}" for number in range(6)]
    for name in desks:
        board.store.join(name, "claude", channels=[CHANNEL], team="claude")
    _pool(board.store, COORDINATOR, task, *desks)
    request = _request(board, task, claim)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(len(desks))
    results = context.Queue()
    workers = [
        context.Process(target=_verdict_worker, args=(board.path, task, name, COMMIT, request.id, barrier, results))
        for name in desks
    ]
    try:
        for process in workers:
            process.start()
        deadline = time.monotonic() + 30
        for process in workers:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
            assert process.exitcode == 0
        outcomes = dict(results.get(timeout=max(0.0, deadline - time.monotonic())) for _ in workers)
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
    winners = {actor: outcome for actor, outcome in outcomes.items() if outcome.startswith("e-")}
    assert len(winners) == 1, outcomes
    assert sorted(outcome for outcome in outcomes.values() if not outcome.startswith("e-")) == ["stale_verdict"] * 5
    (winner, event_id), = winners.items()
    rows = board.store._db.execute("SELECT request_id, event_id FROM verdicts").fetchall()
    assert [tuple(row) for row in rows] == [(int(request.id[2:]), int(event_id[2:]))]
    verdicts = [event for event in board.store.read_thread(BUILDER, task, limit=50) if event.type == "verdict"]
    assert [(event.id, event.author) for event in verdicts] == [(event_id, winner)]
