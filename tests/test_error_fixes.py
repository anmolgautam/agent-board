"""Exercise J1 routing and error behavior with disposable board fixtures."""

import pytest

from agent_board.errors import InvalidInput, NoRoute, NoTeam
from agent_board.store_roles import team_slot
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401


def _take_team(store, actor):
    slot = team_slot(store._db, CHANNEL, "claude")
    store.team_take(actor, CHANNEL, "claude", replace=True, expect=f"{slot['holder']}:{slot['generation']}")


@pytest.mark.parametrize(("target", "expected"), [
    (REVIEWER, REVIEWER), (f"@{REVIEWER}", REVIEWER),
    ("lead", COORDINATOR), ("@lead", COORDINATOR),
    ("coordinator", OBSERVER), ("@coordinator", OBSERVER),
    ("team:claude", OBSERVER), ("@team:claude", OBSERVER),
    ("coordinator:claude", OBSERVER), ("@coordinator:claude", OBSERVER),
])
def test_ask_targets_resolve_in_the_requested_channel(board, target, expected):
    store = board.store
    task = board.create()
    _take_team(store, OBSERVER)
    store.join("other-coordinator", "claude", channels=["other"])
    question = store.ask(BUILDER, task, target, "Where should the fixture go?")
    assert question.data["target"] == target.removeprefix("@")
    assert question.recipients == (expected,)


def test_bare_ask_uses_same_cause_as_at_form(board):
    store = board.store
    task = board.create()
    cause = store.post(BUILDER, task, "A fixture request")
    first = store.ask(BUILDER, task, REVIEWER, "Where should this go?", cause=cause.id)
    repeat = store.ask(BUILDER, task, f"@{REVIEWER}", "Where should this go?", cause=cause.id)
    assert repeat.id == first.id


def test_explicit_coordinator_question_follows_handover(board):
    store = board.store
    task = board.create()
    _take_team(store, OBSERVER)
    question = store.ask(BUILDER, task, "@coordinator:claude", "Where should this go?")
    assert question.recipients == (OBSERVER,)

    _take_team(store, REVIEWER)

    assert question.id in {item.id for item in store.inbox(REVIEWER)}
    pickup = store.pickup(REVIEWER, question.id)
    assert pickup.cause == question.id
    answer = store.answer(REVIEWER, question.data["question_id"], "Use the fixture folder.")
    assert BUILDER in answer.recipients


def test_socket_ask_accepts_a_bare_direct_target(http_board):
    task = http_board.create()["task_id"]
    result = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body={
        "target": REVIEWER, "text": "Where should this go?",
    })
    assert result["recipients"] == [REVIEWER]
    assert result["data"]["target"] == REVIEWER


def test_explicit_coordinator_refuses_vacant_slot_without_falling_back(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, "empty")
    task = board.create()
    with pytest.raises(NoRoute):
        store.ask(BUILDER, task, "coordinator:empty", "Where should this go?")
    legacy = store.ask(BUILDER, task, "@team:empty", "Where should this go?")
    assert legacy.recipients == (COORDINATOR,)


def test_explicit_coordinator_refuses_the_caller_as_sole_holder(board):
    store = board.store
    task = board.create()
    _take_team(store, BUILDER)
    with pytest.raises(NoRoute):
        store.ask(BUILDER, task, "@coordinator:claude", "Where should this go?")
    legacy = store.ask(BUILDER, task, "@coordinator", "Where should this go?")
    assert legacy.recipients == (COORDINATOR,)


def test_explicit_coordinator_unknown_team_does_not_use_fallback(board):
    with pytest.raises(NoTeam):
        board.store.ask(BUILDER, board.create(), "coordinator:unknown-team", "Where should this go?")


@pytest.mark.parametrize("target", ["@@claude-reviewer", "coordinator:"])
def test_malformed_ask_target_is_still_refused(board, target):
    with pytest.raises(InvalidInput):
        board.store.ask(BUILDER, board.create(), target, "Where should this go?")
