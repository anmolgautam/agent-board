"""Task cancellation through the public transport and CLI handler."""
import argparse
from unittest.mock import Mock
from urllib.error import URLError

import pytest

from agent_board import client
from agent_board.store_identity import Session
from conftest import BUILDER, COORDINATOR
from helpers_server import http_board  # noqa: F401
from test_client import transport  # noqa: F401


def test_cancel_returns_one_event_and_removes_pending_handoff(http_board):
    task, claim = http_board.start()
    base = f"/tasks/{task}"
    http_board.question(task, claim)
    before = http_board.ok("GET", base + "/handoff", as_agent=COORDINATOR)
    assert before["open_decisions"]
    body = {"reason": "  Superseded by T17  "}
    event = http_board.ok("POST", base + "/cancel", as_agent=COORDINATOR, body=body)
    assert event["type"] == "task.cancel"
    assert event["data"]["reason"] == "Superseded by T17"
    assert http_board.ok("POST", base + "/cancel", as_agent=COORDINATOR, body=body) == event
    after = http_board.ok("GET", base + "/handoff", as_agent=COORDINATOR)
    assert after["state"] == "cancelled"
    assert after["open_decisions"] == []
    assert after["next_to_act"] is None
    assert http_board.ok("GET", "/wait?timeout=0&type=task.cancel", as_agent=BUILDER) == {"entries": [event]}


def test_cancel_refuses_member_without_management_role(http_board):
    task = http_board.create()["task_id"]
    reply = http_board.call("POST", f"/tasks/{task}/cancel", as_agent=BUILDER, body={"reason": "obsolete"})
    assert reply.status == 403
    assert reply.data["reason"] == "not_lead"


@pytest.mark.parametrize("body", [{}, {"reason": 17}, {"reason": "obsolete", "unknown": True}])
def test_cancel_requires_reason_and_rejects_unknown_fields(http_board, body):
    task = http_board.create()["task_id"]
    reply = http_board.call("POST", f"/tasks/{task}/cancel", as_agent=COORDINATOR, body=body)
    assert (reply.status, reply.data) == (400, {"error": "invalid_input"})


def test_cancel_client_retries_lost_reply_without_cause(transport, monkeypatch):
    calls, outcomes = transport
    monkeypatch.setattr(client, "sleep", lambda seconds: None)
    outcomes.extend((lambda request: URLError(ConnectionResetError()), {"id": "e-7"}))
    selected = client.Client(session=Session("lead", "abc", "fixture-proof"))
    assert selected.request("POST", "/tasks/T1/cancel", reason="obsolete") == {"id": "e-7"}
    assert len(calls) == 2
    assert calls[0].data == calls[1].data


def test_cli_handler_passes_reason_and_optional_cause():
    from agent_board.cli_tasks import cancel
    session = Mock()
    args = argparse.Namespace(task="T1", reason="Superseded by T17", cause="e-6")
    assert cancel(session, args) is session.task_request.return_value
    session.task_request.assert_called_once_with("POST", "T1", "cancel", reason=args.reason, cause="e-6")


def test_new_review_request_refused_after_cancel(http_board):
    task, claim = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/cancel", as_agent=COORDINATOR, body={"reason": "obsolete"})
    reply = http_board.call("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"claim_id": claim, "commit": "abc1234"})
    assert reply.data["error"] == "invalid_transition"
