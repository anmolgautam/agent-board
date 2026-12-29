"""Verify scoped wake tools over the MCP board transport."""

import pytest

from agent_board.mcp_context import Binding, ToolContext
from agent_board.store_identity import Session

from test_mcp_tools import Fake, run


_UNTRUSTED_HOST = "identity_conflict"
_MODEL_THREAD = "01234567-89ab-4cde-8f01-23456789abcd"


class WakeBoard(Fake):
    def __init__(self):
        super().__init__()
        self.receipt = {}
        self.helper_fields = {
            "helper_duties": [{"agent": "claude-helper", "helper_unavailable": True, "session": "private-window"}],
            "helper_duties_more": 2,
        }

    def request(self, session, method, path, fields, *, op_key=None):
        if path == "/pending" and fields.get("mode") == "wake":
            self.calls.append((session, method, path, fields, op_key))
            return {"entries": [{"id": "e-2", "type": "post", "task_id": "T1", "data": {"text": "thread prose"},
                                 **self.helper_fields}],
                    "next_after": "e-2", **self.receipt}
        if path in {"/wake", "/wake/disable"}:
            self.calls.append((session, method, path, fields, op_key))
            if path == "/wake":
                return {"agent": session.name, "wake": "verified", "handshake": "sent", "thread": "private-id"}
            return {"agent": session.name, "state": "off", "approval": "kept", "thread": "private-id"}
        return super().request(session, method, path, fields, op_key=op_key)


@pytest.fixture
def bound_context():
    client = WakeBoard()
    ctx = ToolContext(client, "/project", "/project", "/project/.git", None)
    for kind in ("claude", "codex", "cursor"):
        name = f"{kind}-builder"
        ctx.bindings[name] = Binding(Session(name, "123456789abc", "private-proof"), kind, "builder", ("demo",), None)
    return ctx


def test_only_explicit_pending_tool_requests_wake_receipt(bound_context):
    actor = {"as": "codex-builder"}
    assert run(bound_context, "status", **actor)["ok"]
    assert run(bound_context, "inbox", **actor)["ok"]
    discovery = [call[3] for call in bound_context.client.calls if call[2] == "/pending"]
    assert discovery == [{}] * 2
    result = run(bound_context, "pending", **actor, after="e-1")
    assert result["data"] == {"entries": [{"id": "e-2", "type": "post", "task_id": "T1",
                                         "helper_duties": [{"agent": "claude-helper", "helper_unavailable": True}],
                                         "helper_duties_more": 2}], "next_after": "e-2"}
    assert "thread prose" not in str(result) and "private-window" not in str(result)
    assert bound_context.client.calls[-2][1:] == (
        "GET", "/pending", {"mode": "wake", "limit": 50, "after": "e-1"}, None,
    )
    assert bound_context.client.calls[-1][3] == {}


@pytest.mark.parametrize("metadata", [
    {"helper_duties": [{"agent": "claude-helper", "helper_unavailable": "true"}], "helper_duties_more": 0},
    {"helper_duties": [{"agent": "claude-helper", "helper_unavailable": True}] * 9, "helper_duties_more": 0},
    {"helper_duties": [{"agent": "claude-helper", "helper_unavailable": True}], "helper_duties_more": -1},
    {"helper_duties": [{"agent": "claude-helper", "helper_unavailable": True}], "helper_duties_more": 0, "own_duty": "no"},
])
def test_pending_rejects_out_of_contract_helper_metadata(bound_context, metadata):
    bound_context.client.helper_fields = metadata
    assert run(bound_context, "pending", **{"as": "codex-builder"})["error"] == "invalid_response"


@pytest.mark.parametrize("own", [False, True])
def test_pending_says_what_an_ack_does_to_a_helpers_item(bound_context, own):
    bound_context.client.helper_fields["own_duty"] = own
    result = run(bound_context, "pending", **{"as": "codex-builder"})
    assert result["data"]["entries"][0]["own_duty"] is own
    said = "ends only your copy of an answer or a verdict" in result["next"]
    assert said and "stays until the helper finishes it or it is reassigned" in result["next"]
    bound_context.client.helper_fields = {}
    assert "helper" not in run(bound_context, "pending", **{"as": "codex-builder"})["next"]


@pytest.mark.parametrize("kind", ["review.pool", "task.assign"])
def test_pending_points_a_newly_named_reviewer_at_the_review_request(bound_context, kind):
    bound_context.client.helper_fields = {"type": kind}
    step = run(bound_context, "pending", **{"as": "codex-builder"})["next"]
    assert "board_read" in step and "review.request" in step and "board_review" in step


@pytest.mark.parametrize("args", [{"after": "bad"}, {"limit": True}, {"limit": 51}, {"mode": "wake"}])
def test_pending_validates_cursor_and_limit_before_board_io(bound_context, args):
    assert run(bound_context, "pending", **{"as": "codex-builder", **args})["error"] == "invalid_input"
    assert not bound_context.client.calls


@pytest.mark.parametrize("tool", ["pending", "wake_enable", "wake_show", "wake_disable"])
def test_wake_tools_refuse_unbound_actors_before_board_io(bound_context, tool):
    result = run(bound_context, tool, **{"as": "unbound"})
    assert result["reason"] == "not_bound_here"
    assert not bound_context.client.calls


@pytest.mark.parametrize(("kind", "guidance"), [
    ("claude", "board wake channel-setup"), ("cursor", "manual pickup"),
])
def test_wake_enable_gives_setup_guidance_without_mutating(bound_context, kind, guidance):
    result = run(bound_context, "wake_enable", **{"as": f"{kind}-builder"})
    assert result["data"]["state"] == "setup_required"
    assert guidance in result["data"]["setup"]
    assert "private-proof" not in str(result) and "123456789abc" not in str(result)
    assert all(call[1] == "GET" and call[2] == "/pending" for call in bound_context.client.calls)


def test_codex_wake_enable_requires_trusted_host_context(bound_context):
    result = run(bound_context, "wake_enable", **{"as": "codex-builder"})
    assert all(call[1] == "GET" and call[2] == "/pending" for call in bound_context.client.calls)
    assert "private-proof" not in str(result) and "123456789abc" not in str(result)
    assert result.get("error") == _UNTRUSTED_HOST
    assert result.get("fix")


@pytest.mark.parametrize("kind", ["claude", "codex", "cursor"])
def test_wake_enable_ignores_model_supplied_thread(bound_context, kind):
    actor = {"as": f"{kind}-builder"}
    calls = bound_context.client.calls
    start = len(calls)
    without_thread = run(bound_context, "wake_enable", **actor)
    between = len(calls)
    with_thread = run(bound_context, "wake_enable", **actor, thread=_MODEL_THREAD)
    assert _MODEL_THREAD not in str(with_thread)
    assert with_thread == without_thread
    assert calls[between:] == calls[start:between]


@pytest.mark.parametrize(("tool", "method", "path"), [
    ("wake_show", "GET", "/wake"), ("wake_disable", "POST", "/wake/disable"),
])
def test_wake_show_and_disable_are_self_scoped(bound_context, tool, method, path):
    result = run(bound_context, tool, **{"as": "codex-builder"})
    assert result["data"]["agent"] == "codex-builder" and "private-id" not in str(result)
    assert result["data"].get("wake" if method == "GET" else "state") == ("verified" if method == "GET" else "off")
    assert bound_context.client.calls[0] == (bound_context.bindings["codex-builder"].session, method, path, {}, None)
    before = list(bound_context.client.calls)
    invalid = run(bound_context, tool, **{"as": "codex-builder", "agent": "claude-builder"})
    assert invalid["error"] == "invalid_input" and bound_context.client.calls == before


@pytest.mark.parametrize("kind", ["claude", "codex", "opencode"])
def test_wake_show_names_the_limit_and_the_next_possible_wake(bound_context, monkeypatch, kind):
    from agent_board import mcp_tools

    reply = {"agent": f"{kind}-builder", "method": "opencode_session", "thread": "…1Aab", "wake": "verified", "handshake": "confirmed",
             "parent_route": None, "binding_state": "ready", "delivery_state": "daily wake limit reached", "expires_at": 1000090.0,
             "wake_limit": "day", "next_wake_at": 1000050.0}
    monkeypatch.setattr(bound_context.client, "request", lambda *_args, **_options: dict(reply))
    if kind == "opencode":
        data = mcp_tools._chat_wake(bound_context, bound_context.bindings["codex-builder"].session, "board_wake_show", {})
    else:
        data = run(bound_context, "wake_show", **{"as": f"{kind}-builder"})["data"]
    assert (data["delivery_state"], data["wake_limit"], data["next_wake_at"]) == ("daily wake limit reached", "day", 1000050.0)
    assert kind != "opencode" or "daily wake limit reached, next wake possible at " in data["reach"]


@pytest.mark.parametrize(("reason", "words"), [
    ("codex_too_old", "Codex is too old for wake: it needs Codex CLI 0.171.0 or later. "
                      "Ask your owner to update Codex, and then to run board down and board up."),
    ("codex_no_answer", "Codex did not answer in time. The board checks again by itself."), ("codex_newer", None), (None, None),
])
def test_a_codex_chat_reads_why_it_cannot_be_woken(bound_context, monkeypatch, reason, words):
    reply = {"agent": "codex-builder", "wake": "unavailable", **({"unavailable_reason": reason} if reason else {})}
    monkeypatch.setattr(bound_context.client, "request", lambda *_args, **_options: dict(reply))
    output = run(bound_context, "wake_show", **{"as": "codex-builder"})
    assert output.get("next") == words
    assert output["data"] == {**reply, "host_mode": output["data"]["host_mode"]}


@pytest.mark.parametrize("status", ["binding_unavailable", "unbound"])
def test_pending_keeps_the_read_only_receipt_reason(bound_context, status):
    bound_context.client.receipt = {"receipt_status": status}
    output = run(bound_context, "pending", **{"as": "codex-builder"})
    assert output["data"]["receipt_status"] == status
