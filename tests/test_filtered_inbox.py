"""Check that filtering narrows a read without changing inbox delivery."""

import pytest

from agent_board.errors import InvalidInput, TooLarge
from agent_board.store_common import MAX_PAGE_SIZE
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER


def test_filters_before_limit_and_preserves_unacked_events(board):
    store = board.store
    task, claim = board.start()
    noise = [
        store.post(COORDINATOR, task, f"@{REVIEWER} progress {number}")
        for number in range(MAX_PAGE_SIZE + 1)
    ]
    observer = store.ask(COORDINATOR, task, f"@{OBSERVER}", "Observer question")
    reviewer = store.ask(COORDINATOR, task, f"@{REVIEWER}", "Reviewer question")
    request = store.review_request(BUILDER, task, claim.id, "1234567" + "0" * 33)
    types = ["review.request", "question.ask"]

    assert request.id not in {event.id for event in store.inbox(REVIEWER)}
    assert [event.id for event in store.inbox(REVIEWER, event_types=types, limit=1)] == [reviewer.id]
    for _ in range(2):
        assert [event.id for event in store.inbox(REVIEWER, event_types=types)] == [reviewer.id, request.id]
    assert [event.id for event in store.inbox(OBSERVER, event_types=types)] == [observer.id]
    assert noise[0].id in {event.id for event in store.inbox(REVIEWER)}
    assert store.ack(REVIEWER, [reviewer.id]) == 1
    assert [event.id for event in store.inbox(REVIEWER, event_types=types)] == [request.id]


def test_filtered_inbox_sweeps_due_claims_and_maps_public_aliases(board):
    store = board.store
    task, _ = board.start()
    board.clock.advance(600)

    stale, = store.inbox(COORDINATOR, event_types=["state.stale"])
    assert (stale.task_id, stale.type, stale.state) == (task, "state.stale", "stale")
    assert store.inbox(COORDINATOR, event_types=["claim.stale", "state.stale"]) == [stale]


@pytest.mark.parametrize("event_types", ["post", [""], [1], ["\ud800"]])
def test_filtered_inbox_rejects_invalid_type_input(board, event_types):
    with pytest.raises(InvalidInput):
        board.store.inbox(REVIEWER, event_types=event_types)


def test_filtered_inbox_reuses_list_bound_and_matches_no_types_for_empty_list(board):
    task, _ = board.start()
    with pytest.raises(TooLarge):
        board.store.inbox(REVIEWER, event_types=["post"] * (MAX_PAGE_SIZE + 1))
    assert board.store.inbox(REVIEWER, event_types=[]) == []
    assert any(event.task_id == task for event in board.store.inbox(REVIEWER))
