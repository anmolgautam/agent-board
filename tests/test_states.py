import pytest

from agent_board.errors import InvalidTransition
from agent_board.states import STATES, lease_runs, transition


TRANSITIONS = [
    ("ready", "park", None, "backlog"),
    ("backlog", "promote", None, "ready"),
    ("backlog", "cancel", None, "cancelled"),
    ("ready", "claim", None, "building"),
    ("ready", "decision_ask", None, "blocked_owner"),
    ("building", "review_request", None, "in_review"),
    ("building", "decision_ask", None, "blocked_owner"),
    ("building", "expire", None, "stale"),
    ("fixing", "review_request", None, "in_review"),
    ("fixing", "decision_ask", None, "blocked_owner"),
    ("fixing", "expire", None, "stale"),
    ("blocked_owner", "decision_answer", "ready", "ready"),
    ("blocked_owner", "decision_answer", "building", "building"),
    ("blocked_owner", "decision_answer", "fixing", "fixing"),
    ("in_review", "decision_ask", None, "blocked_owner"),
    ("blocked_owner", "decision_answer", "in_review", "in_review"),
    ("in_review", "findings", None, "fixing"),
    ("in_review", "pass", None, "passed_review"),
    ("in_review", "review_request", None, "in_review"),
    ("passed_review", "review_request", None, "in_review"),
    ("passed_review", "mark_done", None, "done"),
    ("stale", "takeover", "building", "building"),
    ("stale", "takeover", "fixing", "fixing"),
]


@pytest.mark.parametrize("state,action,resume,expected", TRANSITIONS)
def test_transitions(state, action, resume, expected):
    assert transition(state, action, resume_state=resume) == expected


@pytest.mark.parametrize("state,action", [
    (state, action) for state in STATES
    for action in ["claim", "review_request", "decision_ask", "decision_answer", "expire", "findings", "pass", "mark_done", "takeover", "park", "promote", "unknown"]
    if (state, action) not in {(s, a) for s, a, _, _ in TRANSITIONS}
])
def test_refused_transitions(state, action):
    with pytest.raises(InvalidTransition) as error:
        transition(state, action)
    assert error.value.code == "invalid_transition"


@pytest.mark.parametrize("state,action,resume", [
    ("blocked_owner", "decision_answer", None),
    ("blocked_owner", "decision_answer", "done"),
    ("stale", "takeover", None),
    ("stale", "takeover", "ready"),
    ("stale", "takeover", "done"),
])
def test_resume_refuses_unrelated_state(state, action, resume):
    with pytest.raises(InvalidTransition):
        transition(state, action, resume_state=resume)


@pytest.mark.parametrize("state", STATES)
def test_lease_runs_only_while_editing(state):
    assert lease_runs(state) == (state in {"building", "fixing"})


def test_takeover_does_not_resume_in_review():
    with pytest.raises(InvalidTransition):
        transition("stale", "takeover", resume_state="in_review")


def test_unknown_state_is_typed_error():
    with pytest.raises(InvalidTransition):
        transition("unknown", "claim")
    with pytest.raises(InvalidTransition):
        lease_runs("unknown")
