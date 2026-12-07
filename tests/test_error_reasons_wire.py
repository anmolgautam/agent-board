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
