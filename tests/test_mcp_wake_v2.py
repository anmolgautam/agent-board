"""Record the pending wake v2 MCP contracts before implementation."""

import json

import pytest

from agent_board import mcp_stdio
from agent_board.errors import NotAllowed
from agent_board.mcp_context import Binding, ToolContext
from agent_board.mcp_tools import tool_descriptors
from agent_board.store_identity import Session
from test_mcp_tools import Fake, run

ACTOR = "codex-builder"
NONCE = "w-123456789abcdef0"
HANDSHAKE_THREAD = "01234567-89ab-4cde-8f01-23456789abcd"
OTHER_THREAD = "fedcba98-7654-4321-8fed-cba987654321"
SETUP_REFUSAL = {"pinned_resume": "identity_conflict", "untrusted_host": "identity_conflict"}
WRITE_ACTIONS = (
    ("pickup", {"event": "e-7"}, "/events/e-7/pickup", {}),
    ("pickup", {"event": "e-7", "commit": "a" * 40}, "/events/e-7/pickup", {"commit": "a" * 40}),
    ("answer", {"question": "Q-3", "text": "Done", "cause": "e-7"}, "/questions/Q-3/answer",
     {"text": "Done", "cause": "e-7"}),
    ("ack", {"ids": ["e-8"]}, "/ack", {"event_ids": ["e-8"]}),
)


class WakeTransport(Fake):
    def __init__(self, session):
        super().__init__()
        self.saved[(session.name, session.handle)] = session
        self.wake_state = "pending"
        self.deny = False

    def request(self, session, method, path, fields, *, op_key=None):
        if path == "/join":
            self.calls.append((session, method, path, fields, op_key))
            return {"name": ACTOR, "handle": "987654321abc", "secret": "replacement-proof"}
        if path == "/wake":
            self.calls.append((session, method, path, fields, op_key))
            return {"agent": session.name, "wake": self.wake_state, "thread": HANDSHAKE_THREAD,
                    "binding_state": "ready" if self.wake_state == "verified" else "awaiting_verification"}
        if path == "/wake/enable":
            self.calls.append((session, method, path, fields, op_key))
            if session.name != ACTOR or fields != {"codex_thread": HANDSHAKE_THREAD}:
                raise NotAllowed()
            self.wake_state = "pending"
            return {"agent": ACTOR, "state": "pending", "thread": HANDSHAKE_THREAD}
        if path == "/wake/approve":
            self.calls.append((session, method, path, fields, op_key))
            if session.name != "codex-lead" or fields != {"agent": ACTOR}:
                raise NotAllowed()
            self.wake_state = "approved"
            return {"agent": ACTOR, "state": "approved", "handshake": "queued"}
        if path == "/wake/confirm":
            self.calls.append((session, method, path, fields, op_key))
            if self.wake_state != "approved" or fields != {"nonce": NONCE}:
                raise NotAllowed()
            self.wake_state = "verified"
            return {"agent": ACTOR, "state": "verified"}
        if any(action[2] == path for action in WRITE_ACTIONS):
            self.calls.append((session, method, path, fields, op_key))
            if self.deny:
                raise NotAllowed()
            if path == "/ack":
                return {"acked": 1}
            return {"id": "e-9", "type": "pickup" if path.endswith("/pickup") else "question.answer",
                    "author": session.name, "task_id": "T1", "data": {}}
        return super().request(session, method, path, fields, op_key=op_key)


@pytest.fixture
def bound():
    session = Session(ACTOR, "123456789abc", "existing-proof")
    ctx = ToolContext(WakeTransport(session), "/project", "/project", "/project/.git", "codex")
    ctx.bindings[ACTOR] = Binding(session, "codex", "builder", ("demo",), None)
    return ctx


class TrustedLaunchContext(ToolContext):
    """Test-only stand-in for a launcher that attests its private stdio transport."""

    trusted_codex_transport = True


@pytest.fixture
def trusted(bound):
    ctx = TrustedLaunchContext(bound.client, bound.cwd, bound.repo, bound.git_dir, bound.host_kind)
    ctx.bindings.update(bound.bindings)
    return ctx


def host_call(ctx, request_id, tool, args, *, thread=None, nested=None):
    params = {"name": "board_" + tool, "arguments": args}
    if thread is not None or nested is not None:
        params["_meta"] = {"threadId": thread, "x-codex-turn-metadata": {"thread_id": nested}}
    reply = mcp_stdio._dispatch(mcp_stdio._Request(request_id, "tools/call", params), ctx)
    return json.loads(reply["result"]["content"][0]["text"])


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: the MCP ignores per-call host metadata")
def test_trusted_enable_uses_host_thread_and_keeps_approval_separate(trusted):
    actor = {"as": ACTOR}
    session = trusted.bindings[ACTOR].session
    enabled = host_call(trusted, 1, "wake_enable", actor, thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert enabled["ok"] and enabled["data"]["state"] == "pending"
    assert HANDSHAKE_THREAD not in json.dumps(enabled)
    assert [call[:4] for call in trusted.client.calls if call[1] == "POST"] == [
        (session, "POST", "/wake/enable", {"codex_thread": HANDSHAKE_THREAD}),
    ]
    lead = Session("codex-lead", "223456789abc", "lead-proof")
    trusted.client.request(lead, "POST", "/wake/approve", {"agent": ACTOR})
    confirmed = host_call(trusted, 2, "wake_confirm", {**actor, "nonce": NONCE},
                          thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert confirmed["ok"] and confirmed["data"]["state"] == "verified"
    assert trusted.bindings[ACTOR].session == session
    assert [call[:4] for call in trusted.client.calls if call[1] == "POST"][-2:] == [
        (lead, "POST", "/wake/approve", {"agent": ACTOR}),
        (session, "POST", "/wake/confirm", {"nonce": NONCE}),
    ]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: the MCP does not check host metadata agreement")
def test_trusted_stdio_refuses_disagreeing_host_markers_without_mutation(trusted):
    reply = host_call(trusted, 1, "wake_enable", {"as": ACTOR}, thread=HANDSHAKE_THREAD, nested=OTHER_THREAD)
    assert all(call[1] != "POST" for call in trusted.client.calls)
    assert reply.get("error") == SETUP_REFUSAL["untrusted_host"]
    assert "manual pickup" in reply.get("fix", "").lower()


@pytest.mark.parametrize("next_thread", [None, OTHER_THREAD], ids=["missing", "changed"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: stdio has no pinned host thread")
def test_trusted_stdio_refuses_an_unproven_later_call(trusted, next_thread):
    actor = {"as": ACTOR}
    first = host_call(trusted, 1, "wake_enable", actor, thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert first["ok"] and first["data"]["state"] == "pending"
    before = [call for call in trusted.client.calls if call[1] == "POST"]
    refused = host_call(trusted, 2, "wake_enable", actor, thread=next_thread, nested=next_thread)
    assert [call for call in trusted.client.calls if call[1] == "POST"] == before
    assert refused.get("error") == SETUP_REFUSAL["untrusted_host"]
    assert "manual pickup" in refused.get("fix", "").lower()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: unproven transport needs explicit manual guidance")
@pytest.mark.parametrize(("tool", "args"), [("wake_enable", {}), ("wake_confirm", {"nonce": NONCE})])
def test_matching_metadata_on_untrusted_transport_cannot_set_up_wake(bound, tool, args):
    result = host_call(bound, 1, tool, {"as": ACTOR, **args}, thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert all(call[1] != "POST" for call in bound.client.calls)
    assert result.get("error") == SETUP_REFUSAL["untrusted_host"]
    assert "manual pickup" in result.get("fix", "").lower()

@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: an argument-only thread must be treated as missing")
def test_model_supplied_thread_cannot_change_missing_proof_outcome(bound):
    actor = {"as": ACTOR}
    supplied = run(bound, "wake_enable", **actor, thread=HANDSHAKE_THREAD)
    absent = run(bound, "wake_enable", **actor)
    assert all(call[1] != "POST" for call in bound.client.calls)
    assert supplied == absent
    assert supplied.get("error") == SETUP_REFUSAL["untrusted_host"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: no authenticated enable operation")
def test_trusted_enable_ignores_a_different_model_supplied_thread(trusted):
    result = host_call(trusted, 1, "wake_enable", {"as": ACTOR, "thread": OTHER_THREAD},
                       thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert result["ok"] and result["data"]["state"] == "pending"
    assert [call[2:4] for call in trusted.client.calls if call[1] == "POST"] == [
        ("/wake/enable", {"codex_thread": HANDSHAKE_THREAD}),
    ]
    assert HANDSHAKE_THREAD not in json.dumps(result) and OTHER_THREAD not in json.dumps(result)


def test_matching_thread_on_a_new_connection_does_not_restore_board_authority(trusted):
    reconnected = TrustedLaunchContext(trusted.client, trusted.cwd, trusted.repo, trusted.git_dir, trusted.host_kind)
    result = host_call(reconnected, 1, "wake_enable", {"as": ACTOR}, thread=HANDSHAKE_THREAD,
                       nested=HANDSHAKE_THREAD)
    assert result.get("reason") == "not_bound_here"
    assert not reconnected.bindings
    assert not trusted.client.calls


def test_approval_is_not_exposed_by_mcp():
    assert "board_wake_approve" not in {descriptor["name"] for descriptor in tool_descriptors()}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: Codex needs a manual path when host proof is absent")
def test_enable_without_trusted_host_context_offers_manual_pickup(bound):
    reply = run(bound, "wake_enable", **{"as": ACTOR})
    assert all(call[1] != "POST" for call in bound.client.calls)
    assert HANDSHAKE_THREAD not in json.dumps(reply)
    assert reply.get("error") == SETUP_REFUSAL["untrusted_host"]
    assert "manual pickup" in reply.get("fix", "").lower()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: resume currently replaces a wake-pinned session")
def test_resume_refuses_to_replace_pinned_session(bound):
    original = bound.bindings[ACTOR].session
    bound.client.wake_state = "verified"
    result = run(bound, "join", mode="resume", kind="codex", name=ACTOR, handle=original.handle)
    assert not any(call[1] == "POST" and call[2] == "/join" for call in bound.client.calls)
    assert bound.bindings[ACTOR].session == original
    assert result.get("error") == SETUP_REFUSAL["pinned_resume"]
    assert result.get("fix") and "pinned" in result["fix"].lower()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP has no authenticated confirmation operation")
def test_confirmation_obeys_separate_lead_approval_and_preserves_board_session(trusted):
    actor = {"as": ACTOR}
    original = trusted.bindings[ACTOR].session
    confirmation = {**actor, "nonce": NONCE}
    first = host_call(trusted, 1, "wake_confirm", confirmation, thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert first.get("error") == "not_allowed"
    assert trusted.client.wake_state == "pending"
    lead = Session("codex-lead", "223456789abc", "lead-proof")
    trusted.client.request(lead, "POST", "/wake/approve", {"agent": ACTOR})
    actual = host_call(trusted, 2, "wake_confirm", confirmation, thread=HANDSHAKE_THREAD, nested=HANDSHAKE_THREAD)
    assert actual["ok"] and actual["data"]["state"] == "verified"
    assert run(trusted, "wake_show", **actor)["data"]["wake"] == "verified"
    assert trusted.bindings[ACTOR].session == original
    assert [call[0] for call in trusted.client.calls if call[2] == "/wake/confirm"] == [original, original]
    assert [call[0] for call in trusted.client.calls if call[2] == "/wake/approve"] == [lead]
    assert NONCE not in json.dumps(actual) and HANDSHAKE_THREAD not in json.dumps(actual)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not expose pickup, answer or acknowledgement")
@pytest.mark.parametrize(("tool", "args", "path", "fields"), WRITE_ACTIONS)
def test_work_tools_use_board_authorization(bound, tool, args, path, fields):
    other = ToolContext(bound.client, "/project", "/project", "/project/.git", "codex")
    result = run(other, tool, **{"as": ACTOR, **args})
    assert result.get("reason") == "not_bound_here"
    assert not bound.client.calls
    original = bound.bindings[ACTOR].session
    bound.client.deny = True
    assert run(bound, tool, **{"as": ACTOR, **args}).get("error") == "not_allowed"
    bound.client.deny = False
    assert run(bound, tool, **{"as": ACTOR, **args})["ok"]
    assert [call[:4] for call in bound.client.calls if call[1] == "POST"] == [
        (original, "POST", path, fields),
        (original, "POST", path, fields),
    ]
