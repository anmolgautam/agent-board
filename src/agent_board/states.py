"""Pure pilot workflow transitions."""

import json

from .errors import InvalidTransition

CLOSED_STATES = ("done", "cancelled")
STATES = ("ready", "backlog", "building", "blocked_owner", "in_review", "fixing", "stale", "passed_review", *CLOSED_STATES)

_TRANSITIONS = {
    ("ready", "park"): "backlog",
    ("backlog", "promote"): "ready",
    ("ready", "claim"): "building",
    ("ready", "decision_ask"): "blocked_owner",
    ("building", "review_request"): "in_review",
    ("building", "decision_ask"): "blocked_owner",
    ("building", "expire"): "stale",
    ("fixing", "review_request"): "in_review",
    ("fixing", "decision_ask"): "blocked_owner",
    ("fixing", "expire"): "stale",
    ("in_review", "decision_ask"): "blocked_owner",
    ("in_review", "findings"): "fixing",
    ("in_review", "pass"): "passed_review",
    ("in_review", "review_request"): "in_review",
    ("in_review", "review_withdraw"): "building",
    ("passed_review", "review_request"): "in_review",
    ("passed_review", "mark_done"): "done",
}


def transition(state: str, action: str, *, resume_state: str | None = None) -> str:
    """Return the next state or refuse the action."""
    if action == "cancel" and state in STATES and not is_closed(state):
        return "cancelled"
    if (state, action) == ("blocked_owner", "decision_answer") and resume_state in {
        "ready", "building", "fixing", "in_review",
    }:
        return resume_state
    if state == "stale" and action in {"takeover", "reclaim"} and resume_state in {"building", "fixing"}:
        return resume_state
    if (state, action) in _TRANSITIONS:
        return _TRANSITIONS[state, action]
    raise InvalidTransition(state=state, action=action)


def closed_states_json() -> str:
    """Encode all terminal states for a single SQLite json_each parameter."""
    return json.dumps(CLOSED_STATES)


def is_closed(state: str) -> bool:
    """Return whether the task has reached a terminal workflow state."""
    return state in CLOSED_STATES


def lease_runs(state: str) -> bool:
    """Return whether editing in this state consumes the lease."""
    if state not in STATES:
        raise InvalidTransition(state=state)
    return state in {"building", "fixing"}
