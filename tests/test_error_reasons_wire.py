"""Approved error reasons on the authenticated Unix listener."""

import pytest

from agent_board.errors import NotAllowed
from agent_board.store import Store
from agent_board.store_repo import head
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT
from helpers_server import http_board as http_board


@pytest.mark.parametrize(
    ("actor", "same_checkout", "reason"),
    [
        (BUILDER, False, "same_builder"),
        (BUILDER, True, "same_builder"),
        (REPLACEMENT, True, "other_worktree"),
        (OBSERVER, False, "reviewer_kind"),
    ],
)
def test_takeover_reports_existing_first_refusal(http_board, actor, same_checkout, reason):
    task, claim = http_board.start()
    http_board.clock.advance(601)
    checkout = http_board.replacement.parent / "ctx-t2" if same_checkout else http_board.replacement
    reply = http_board.call(
        "POST", f"/tasks/{task}/takeover", as_agent=actor,
        body={"from_claim": claim, "worktree": str(checkout), "base": head(http_board.repo)},
    )
    assert (reply.status, reply.data) == (403, {"error": "not_allowed", "reason": reason})


def test_current_lead_guard_reports_not_lead_only_for_that_condition(http_board):
    task, _ = http_board.start()
    lead_only = http_board.call(
        "POST", f"/tasks/{task}/done", as_agent=BUILDER, body={"merged": "abc1234", "cause": "e-1"},
    )
    assert (lead_only.status, lead_only.data) == (403, {"error": "not_allowed", "reason": "not_lead"})
    reviewer_only = http_board.call(
        "POST", f"/tasks/{task}/review/verdict", as_agent=OBSERVER,
        body={"commit": "abc1234", "cause": "e-1", "result": "pass", "text": ""},
    )
    assert (reviewer_only.status, reviewer_only.data) == (403, {"error": "not_allowed"})


@pytest.mark.parametrize(
    ("value", "reason"),
    [("not_lead", {"reason": "not_lead"}), ("other_window", {}), ("fixture-private-text", {}), (["not_lead"], {}), (None, {})],
)
def test_wire_validates_reason_and_preserves_legacy_details(http_board, monkeypatch, value, reason):
    def refuse(*args, **kwargs):
        raise NotAllowed("fixture-private-message", reason=value, control_channel="fixture-channel")

    monkeypatch.setattr(Store, "mark_done", refuse)
    task = http_board.create()["task_id"]
    reply = http_board.call(
        "POST", f"/tasks/{task}/done", as_agent=COORDINATOR, body={"merged": "abc1234", "cause": "e-1"},
    )
    assert (reply.status, reply.data) == (403, {"error": "not_allowed", "control_channel": "fixture-channel", **reason})


@pytest.mark.parametrize("field", ["expected_state", "expected_claim"])
def test_assign_checks_client_snapshot_before_changing_task(http_board, field):
    created = http_board.create()
    task = created["task_id"]
    path = f"/tasks/{task}"
    snapshot = http_board.ok("GET", path + "/handoff", as_agent=COORDINATOR)
    if field == "expected_state":
        value = snapshot["state"]
        assert value == "ready"
        http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))
    else:
        value = "c-999"
    before = http_board.ok("GET", path + "/thread", as_agent=COORDINATOR)
    reply = http_board.call("POST", path + "/assign", as_agent=COORDINATOR,
                            body={"builder": REPLACEMENT, field: value})
    assert (reply.status, reply.data) == (409, {"error": "claim_changed"})
    assert http_board.ok("GET", path + "/thread", as_agent=COORDINATOR) == before


@pytest.mark.parametrize("route,restart,event_type", [
    ("assign", False, "task.assign"), ("assign", True, "task.move"), ("move", True, "task.move"),
])
def test_stale_routing_round_trips_and_replays(http_board, route, restart, event_type):
    task, claim = http_board.start()
    http_board.clock.advance(601)
    path = f"/tasks/{task}"
    source = http_board.ok("GET", path + "/handoff", as_agent=COORDINATOR)
    cause = http_board.ok("GET", path + "/thread", as_agent=COORDINATOR)["events"][-1]["id"]
    body = dict(builder=BUILDER, restart=restart, cause=cause, expected_state="stale", expected_claim=claim)
    if route == "move":
        body.update(team=source["team"], expected_team=source["team"])
    event = http_board.ok("POST", f"{path}/{route}", as_agent=COORDINATOR, body=body)
    assert event["type"] == event_type and event["cause"] == cause
    if restart:
        assert event["data"]["retired_claim"] == claim
    else:
        assert event["data"]["recovery"] == "reset"
    assert http_board.ok("POST", f"{path}/{route}", as_agent=COORDINATOR, body=body) == event


def test_pending_round_trip_lists_unacknowledged_actions_on_each_read(http_board):
    created = http_board.create()
    page = http_board.ok("GET", "/pending", as_agent=BUILDER)
    assert [(e["id"], e["delivery"]) for e in page["entries"]] == [(created["id"], "action")]
    assert http_board.ok("GET", "/pending", as_agent=BUILDER) == page
    http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(created["task_id"]))
    assert http_board.ok("GET", "/pending", as_agent=BUILDER) == {"entries": []}


def test_post_reports_unmatched_mentions_on_first_response_and_replay(http_board):
    created = http_board.create()
    path = f"/tasks/{created['task_id']}/post"
    body = {"text": "@lead @unmatched", "cause": created["id"]}
    for _ in range(2):
        assert http_board.ok("POST", path, as_agent=COORDINATOR, body=body)["unmatched_mentions"] == ["unmatched"]


def test_fully_resolved_post_retains_its_event_shape(http_board):
    created = http_board.create()
    posted = http_board.ok("POST", f"/tasks/{created['task_id']}/post", as_agent=BUILDER, body={"text": "@lead done"})
    assert "unmatched_mentions" not in posted
    assert http_board.ok("GET", f"/events/{posted['id']}", as_agent=COORDINATOR) == posted


def test_close_without_merge_round_trips_and_refuses_a_reviewed_commit(http_board):
    post = http_board.ok
    task = http_board.create()["task_id"]
    body = {"reason": "Documentation already covers this"}
    closed = post("POST", f"/tasks/{task}/close", as_agent=COORDINATOR, body=body)
    assert closed["type"] == "task.done"
    assert closed["data"]["merged_commit"] is None and closed["data"]["reason"] == body["reason"]
    assert post("POST", f"/tasks/{task}/close", as_agent=COORDINATOR, body=body) == closed
    reviewed, claim = http_board.start()
    post("POST", f"/tasks/{reviewed}/review/request", as_agent=BUILDER,
         body={"claim_id": claim, "commit": http_board.make_commit("Change awaiting review")})
    refused = http_board.call("POST", f"/tasks/{reviewed}/close", as_agent=COORDINATOR, body=body)
    assert (refused.status, refused.data) == (409, {"error": "invalid_transition", "why": "has_reviewed_commit"})


@pytest.mark.parametrize(("why", "reviewer", "extra"), [
    ("independent_reviewer_available", "agent-two", {"reviewer": "agent-two"}),
    ("independent_reviewer_available", "agent/two", {}),
    ("independent_reviewer_available", ["agent-two"], {}),
    ("signoff_not_owner", "agent-two", {}),
])
def test_wire_limits_reviewer_to_approved_reason_and_name(why, reviewer, extra):
    from agent_board.server_errors import refusal

    _, payload, _ = refusal(NotAllowed(why=why, reviewer=reviewer), "/tasks/T1/done")
    assert payload == {"error": "not_allowed", "why": why, **extra}
