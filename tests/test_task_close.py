"""Closing a task as done without a merge."""

import pytest

from agent_board.errors import ClaimLost, FilesOverlap, InvalidInput, InvalidTransition, NotAllowed, TooLarge
from conftest import BUILDER, COORDINATOR, REVIEWER

REASON = "Nothing to merge: the fix was already on dev"


def test_close_without_merge_marks_done_with_null_merge_and_frees_files(board):
    store = board.store
    task, claim = board.start()
    with pytest.raises(FilesOverlap):
        store.create_task(COORDINATOR, "#ctx-fix", "Use the file", owned_files=["context/clear.py"])
    event = store.close_unmerged(COORDINATOR, task, REASON)
    assert (event.type, event.state, event.author) == ("task.done", "done", COORDINATOR)
    assert event.data["merged_commit"] is None
    assert event.data["reason"] == REASON
    assert store.handoff(COORDINATOR, task).state == "done"
    assert store.handoff(COORDINATOR, task).merged_commit is None
    assert store.create_task(COORDINATOR, "#ctx-fix", "Use the file", owned_files=["context/clear.py"]).task_id != task
    with pytest.raises(ClaimLost):
        store.claim_check(BUILDER, task, claim.id)
    assert event.id in {e.id for e in store.inbox(BUILDER)}


def test_close_without_merge_works_from_a_ready_task_and_is_idempotent(board):
    store = board.store
    task = board.create()
    event = store.close_unmerged(COORDINATOR, task, REASON)
    assert store.close_unmerged(COORDINATOR, task, REASON) == event
    with pytest.raises(InvalidTransition):
        store.close_unmerged(COORDINATOR, task, "A different reason")


def test_close_without_merge_refuses_when_a_commit_is_under_review(board):
    store = board.store
    task, claim = board.start()
    store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    before = store.read_thread(COORDINATOR, task)
    with pytest.raises(InvalidTransition) as refusal:
        store.close_unmerged(COORDINATOR, task, REASON)
    assert refusal.value.details["why"] == "has_reviewed_commit"
    assert store.read_thread(COORDINATOR, task) == before
    assert store.handoff(COORDINATOR, task).state == "in_review"


def test_close_without_merge_refuses_a_passed_review(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    store.verdict(REVIEWER, task, "abcdef0" + "0" * 33, "pass", "ok", cause=request.id)
    with pytest.raises(InvalidTransition) as refusal:
        store.close_unmerged(COORDINATOR, task, REASON)
    assert refusal.value.details["why"] == "has_reviewed_commit"


def test_close_without_merge_is_lead_only(board):
    store = board.store
    task = board.create()
    for actor in (BUILDER, REVIEWER):
        with pytest.raises(NotAllowed):
            store.close_unmerged(actor, task, REASON)
    assert store.handoff(COORDINATOR, task).state == "ready"


@pytest.mark.parametrize("reason", ["", "   ", "line\nbreak", "x" * 501])
def test_close_without_merge_needs_a_clean_reason(board, reason):
    store = board.store
    task = board.create()
    with pytest.raises((InvalidInput, TooLarge)) as refusal:
        store.close_unmerged(COORDINATOR, task, reason)
    assert refusal.value.code in {"invalid_input", "too_large"}
    assert store.handoff(COORDINATOR, task).state == "ready"
