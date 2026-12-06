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
