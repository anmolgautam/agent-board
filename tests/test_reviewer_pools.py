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
