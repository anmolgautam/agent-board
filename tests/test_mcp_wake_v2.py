"""Record the pending wake v2 MCP contracts before implementation."""

import io
import json
import sys

import pytest

from agent_board import cli, mcp_stdio
from agent_board.errors import IdentityConflict, NotAllowed
from agent_board.mcp_context import Binding, ToolContext
from agent_board.mcp_tools import tool_descriptors
from agent_board.paths import Paths
from agent_board.store_common import MAX_PAGE_SIZE, _check_sequence, _id_number
from agent_board.store_identity import Session
from agent_board.window import WindowInfo
from test_mcp_tools import Fake, run

ACTOR = "codex-builder"
PEER = "codex-peer"
NONCE = "w-123456789abcdef0"
HANDSHAKE_THREAD = "01234567-89ab-4cde-8f01-23456789abcd"
OTHER_THREAD = "fedcba98-7654-4321-8fed-cba987654321"
ORIGINAL = Session(ACTOR, "123456789abc", "existing-proof")
SECOND = Session(PEER, "223456789abc", "peer-proof")
LEAD = Session("codex-lead", "323456789abc", "lead-proof")
REPLACEMENT = Session(ACTOR, "987654321abc", "replacement-proof")
# Provisional name for the test seam. Only the real launcher may grant trust.
TRUST_ATTRIBUTE = "trusted_codex_transport"
EXPECTED = {
    "untrusted_host": "identity_conflict",
    "pinned_join": "identity_conflict",
    "pinned_reason": "pinned",
    "unknown_binding": "not_bound_here",
    "missing_proof": "session_lost",
    "denied_write": "not_allowed",
    "invalid_input": "invalid_input",
    "oversize": "too_large",
}
MODEL_THREADS = (
    ("thread", OTHER_THREAD),
    ("threadId", OTHER_THREAD),
    ("codex_thread", OTHER_THREAD),
    ("_meta", {"threadId": OTHER_THREAD, "x-codex-turn-metadata": {"thread_id": OTHER_THREAD}}),
)
WRITE_ACTIONS = (
    ("pickup", {"event": "e-7"}, "/events/e-7/pickup", {}),
    ("pickup", {"event": "e-7", "commit": "a" * 40}, "/events/e-7/pickup", {"commit": "a" * 40}),
    ("answer", {"question": "Q-3", "text": "Done", "cause": "e-7"}, "/questions/Q-3/answer",
     {"text": "Done", "cause": "e-7"}),
    ("ack", {"ids": ["e-8"]}, "/ack", {"event_ids": ["e-8"]}),
)


class WakeTransport(Fake):
    def __init__(self):
        super().__init__()
        self.saved[(ACTOR, ORIGINAL.handle)] = ORIGINAL
        self.wake_state = "pending"
        self.deny = False
        self.acked = set()
        self.reattaching = False
        self.reattach_thread = None

    def request(self, session, method, path, fields, *, op_key=None):
        if path == "/join":
            self.calls.append((session, method, path, fields, op_key))
            if self.wake_state != "verified":
                return {"name": ACTOR, "handle": REPLACEMENT.handle, "secret": REPLACEMENT.secret}
            # The fake models the server's atomic decision. The test supplies its
            # attestation out of band, without assuming a /join wire field.
            if self.reattaching and session == ORIGINAL and self.reattach_thread == HANDSHAKE_THREAD:
                return {"name": ACTOR, "handle": ORIGINAL.handle, "secret": ORIGINAL.secret}
            raise IdentityConflict(reason=EXPECTED["pinned_reason"], handle=ORIGINAL.handle,
                                   secret=ORIGINAL.secret, thread=HANDSHAKE_THREAD)
        if path == "/wake":
            self.calls.append((session, method, path, fields, op_key))
            return {"agent": session.name, "wake": self.wake_state, "thread": HANDSHAKE_THREAD,
                    "binding_state": "ready" if self.wake_state == "verified" else "awaiting_verification"}
        if path == "/wake/enable":
            self.calls.append((session, method, path, fields, op_key))
            if session != ORIGINAL or fields != {"codex_thread": HANDSHAKE_THREAD}:
                raise NotAllowed()
            self.wake_state = "pending"
            return {"agent": ACTOR, "state": "pending", "thread": HANDSHAKE_THREAD}
        if path == "/wake/approve":
            self.calls.append((session, method, path, fields, op_key))
            if session != LEAD or fields != {"agent": ACTOR}:
                raise NotAllowed()
            self.wake_state = "approved"
            return {"agent": ACTOR, "state": "approved", "handshake": "queued"}
        if path == "/wake/confirm":
            self.calls.append((session, method, path, fields, op_key))
            if session != ORIGINAL or self.wake_state != "approved" or fields != {"nonce": NONCE}:
                raise NotAllowed()
            self.wake_state = "verified"
            return {"agent": ACTOR, "state": "verified"}
        if any(action[2] == path for action in WRITE_ACTIONS):
            self.calls.append((session, method, path, fields, op_key))
            if self.deny:
                raise NotAllowed()
            if path == "/ack":
                ids = fields["event_ids"]
                _check_sequence(ids)
                incoming = {_id_number(item, "e-") for item in ids}
                newly_acked = incoming - self.acked
                self.acked.update(incoming)
                return {"acked": len(newly_acked)}
            return {"id": "e-9", "type": "pickup" if path.endswith("/pickup") else "question.answer",
                    "author": session.name, "task_id": "T1", "data": {}}
        return super().request(session, method, path, fields, op_key=op_key)


class TrustedLaunchContext(ToolContext):
    """Test-only stand-in for a launcher that attests its private stdio transport."""


setattr(TrustedLaunchContext, TRUST_ATTRIBUTE, True)


def context(transport, *, kind="codex", trusted=False, bound=False):
    factory = TrustedLaunchContext if trusted else ToolContext
    ctx = factory(transport, "/project", "/project", "/project/.git", kind)
    if bound:
        ctx.bindings[ACTOR] = Binding(ORIGINAL, "codex", "builder", ("demo",), None)
    return ctx


@pytest.fixture
def bound():
    return context(WakeTransport(), bound=True)


@pytest.fixture
def trusted():
    return context(WakeTransport(), trusted=True, bound=True)


def assert_private(result):
    encoded = json.dumps(result)
    for private in (HANDSHAKE_THREAD, OTHER_THREAD, NONCE):
        assert private not in encoded
    for session in (ORIGINAL, SECOND, LEAD, REPLACEMENT):
        assert session.handle not in encoded
        assert session.secret not in encoded


def assert_refusal(result, expected):
    assert_private(result)
    assert result.get("error") == EXPECTED[expected]


def host_call(ctx, request_id, tool, args, *, thread=None, nested=None):
    params = {"name": "board_" + tool, "arguments": args}
    metadata = {}
    if thread is not None:
        metadata["threadId"] = thread
    if nested is not None:
        metadata["x-codex-turn-metadata"] = {"thread_id": nested}
    if metadata:
        params["_meta"] = metadata
    reply = mcp_stdio._dispatch(mcp_stdio._Request(request_id, "tools/call", params), ctx)
    result = json.loads(reply["result"]["content"][0]["text"])
    if not result.get("ok"):
        assert_private(reply)
    return result


def agreed_call(ctx, request_id, tool, args, *, thread=HANDSHAKE_THREAD):
    return host_call(ctx, request_id, tool, args, thread=thread, nested=thread)


def posts(ctx):
    return [call[:4] for call in ctx.client.calls if call[1] == "POST"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not run the v2 work chain")
def test_one_pinned_connection_runs_the_work_chain(trusted):
    actor = {"as": ACTOR}
    enabled = agreed_call(trusted, 1, "wake_enable", actor)
    assert enabled["ok"] and enabled["data"]["state"] == "pending"
    assert_private(enabled)
    assert posts(trusted) == [(ORIGINAL, "POST", "/wake/enable", {"codex_thread": HANDSHAKE_THREAD})]

    trusted.client.request(LEAD, "POST", "/wake/approve", {"agent": ACTOR})
    confirmed = agreed_call(trusted, 2, "wake_confirm", {**actor, "nonce": NONCE})
    assert confirmed["ok"] and confirmed["data"]["state"] == "verified"
    assert_private(confirmed)
    assert agreed_call(trusted, 3, "wake_show", actor)["data"]["wake"] == "verified"

    for request_id, (tool, args, _, _) in enumerate(WRITE_ACTIONS, start=4):
        reply = agreed_call(trusted, request_id, tool, {**actor, **args})
        assert reply["ok"]
        assert_private(reply)
    assert trusted.bindings[ACTOR].session == ORIGINAL
    assert posts(trusted) == [
        (ORIGINAL, "POST", "/wake/enable", {"codex_thread": HANDSHAKE_THREAD}),
        (LEAD, "POST", "/wake/approve", {"agent": ACTOR}),
        (ORIGINAL, "POST", "/wake/confirm", {"nonce": NONCE}),
        *((ORIGINAL, "POST", path, fields) for _, _, path, fields in WRITE_ACTIONS),
    ]


@pytest.mark.parametrize(("thread", "nested"), [
    (OTHER_THREAD, HANDSHAKE_THREAD),
    (OTHER_THREAD, None),
    (None, OTHER_THREAD),
    (None, None),
], ids=["disagreement", "missing-nested", "missing-top-level", "missing-metadata"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP ignores markers and cannot establish a valid pin")
def test_first_call_requires_both_markers_and_refusal_does_not_pin(trusted, thread, nested):
    reply = host_call(trusted, 1, "wake_enable", {"as": ACTOR}, thread=thread, nested=nested)
    assert not posts(trusted)
    assert_refusal(reply, "untrusted_host")
    assert reply.get("fix")

    enabled = agreed_call(trusted, 2, "wake_enable", {"as": ACTOR})
    assert enabled["ok"] and enabled["data"]["state"] == "pending"
    assert posts(trusted) == [(ORIGINAL, "POST", "/wake/enable", {"codex_thread": HANDSHAKE_THREAD})]


@pytest.mark.parametrize(("tool", "extra", "next_thread"), [
    ("wake_enable", {}, None),
    ("wake_enable", {}, OTHER_THREAD),
    ("pickup", {"event": "e-7"}, None),
    ("pickup", {"event": "e-7"}, OTHER_THREAD),
    ("status", {}, OTHER_THREAD),
], ids=["enable-missing", "enable-changed", "work-missing", "work-changed", "read-changed"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: stdio has no pinned host thread")
def test_trusted_stdio_refuses_an_unproven_later_call(trusted, tool, extra, next_thread):
    actor = {"as": ACTOR}
    first = agreed_call(trusted, 1, "wake_enable", actor)
    assert first["ok"] and first["data"]["state"] == "pending"
    before = trusted.client.calls[:]
    refused = agreed_call(trusted, 2, tool, {**actor, **extra}, thread=next_thread)
    assert trusted.client.calls == before
    assert_refusal(refused, "untrusted_host")
    assert refused.get("fix")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: unproven transport needs explicit manual guidance")
@pytest.mark.parametrize(("tool", "args"), [("wake_enable", {}), ("wake_confirm", {"nonce": NONCE})])
def test_matching_metadata_on_untrusted_transport_cannot_set_up_wake(bound, tool, args):
    result = agreed_call(bound, 1, tool, {"as": ACTOR, **args})
    assert not posts(bound)
    assert_refusal(result, "untrusted_host")
    assert result.get("fix")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: ordinary model arguments are not excluded from proof")
@pytest.mark.parametrize(("key", "value"), MODEL_THREADS, ids=[item[0] for item in MODEL_THREADS])
def test_model_supplied_thread_cannot_change_missing_proof_outcome(bound, key, value):
    actor = {"as": ACTOR}
    supplied = host_call(bound, 1, "wake_enable", {**actor, key: value})
    absent = host_call(bound, 2, "wake_enable", actor)
    assert not posts(bound)
    assert supplied == absent
    assert_refusal(supplied, "untrusted_host")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: no authenticated enable operation")
@pytest.mark.parametrize(("key", "value"), MODEL_THREADS, ids=[item[0] for item in MODEL_THREADS])
def test_trusted_enable_ignores_a_different_model_supplied_thread(trusted, key, value):
    result = agreed_call(trusted, 1, "wake_enable", {"as": ACTOR, key: value})
    assert result["ok"] and result["data"]["state"] == "pending"
    assert posts(trusted) == [(ORIGINAL, "POST", "/wake/enable", {"codex_thread": HANDSHAKE_THREAD})]
    assert_private(result)


def test_matching_thread_on_a_new_connection_does_not_restore_board_authority(trusted):
    fresh = context(trusted.client, trusted=True)
    result = agreed_call(fresh, 1, "wake_enable", {"as": ACTOR})
    assert_private(result)
    assert result.get("reason") == EXPECTED["unknown_binding"]
    assert not fresh.bindings
    assert not trusted.client.calls


def test_reattach_with_matching_thread_and_no_saved_proof_is_refused():
    fresh = context(WakeTransport(), trusted=True)
    fresh.client.saved.clear()
    fresh.client.wake_state = "verified"
    fresh.client.reattaching = True
    fresh.client.reattach_thread = HANDSHAKE_THREAD
    result = agreed_call(fresh, 1, "join", {"mode": "resume", "kind": "codex", "name": ACTOR,
                                           "handle": ORIGINAL.handle})
    assert_refusal(result, "missing_proof")
    assert not fresh.bindings
    assert not fresh.client.saved
    assert not posts(fresh)


@pytest.mark.parametrize(("kind", "expected"), [
    pytest.param("codex", True, marks=pytest.mark.xfail(
        strict=True, raises=AssertionError, reason="T360: the CLI launcher does not convey attestation")),
    ("claude", False),
    ("cursor", False),
    (None, False),
])
def test_real_cli_stdio_launcher_only_attests_codex(monkeypatch, tmp_path, kind, expected):
    captured = []

    def capture_context(_stdin, _stdout, *, open_connection, close_connection):
        ctx = open_connection()
        captured.append(ctx)
        close_connection(ctx)

    with monkeypatch.context() as patch:
        patch.chdir(tmp_path)
        patch.setenv("BOARD_HOME", str(tmp_path / "home"))
        patch.setenv("BOARD_STATE", str(tmp_path / "state"))
        patch.setattr(cli, "detect_window", lambda _env: WindowInfo(kind, None, False, False))
        patch.setattr(mcp_stdio, "serve_stdio", capture_context)
        patch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO()))
        patch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO()))
        code = cli._serve_mcp(Paths())
    assert code == 0
    ctx, = captured
    assert ctx.host_kind == kind
    assert getattr(ctx, TRUST_ATTRIBUTE, False) is expected


def test_default_transport_context_keeps_ordinary_access_without_wake_trust(bound):
    assert getattr(bound, TRUST_ATTRIBUTE, False) is False
    result = agreed_call(bound, 1, "status", {"as": ACTOR})
    assert result["ok"] and result["data"]["identity"]["name"] == ACTOR
    assert not posts(bound)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP has no Codex-only setup gate")
def test_attestation_flag_alone_cannot_change_non_codex_transport_kind():
    ctx = context(WakeTransport(), kind="claude", trusted=True, bound=True)
    result = agreed_call(ctx, 1, "wake_enable", {"as": ACTOR})
    assert not posts(ctx)
    assert_refusal(result, "untrusted_host")


def test_no_mcp_tool_exposes_approval(bound):
    descriptors = tool_descriptors()
    assert all("approv" not in descriptor["name"] for descriptor in descriptors)
    bound.bindings[LEAD.name] = Binding(LEAD, "codex", "lead", ("demo",), None)
    refused = run(bound, "wake_approve", **{"as": LEAD.name, "agent": ACTOR})
    assert_refusal(refused, "invalid_input")
    for tool in ("wake_enable", "wake_confirm", "wake_show", "wake_disable"):
        attempted = run(bound, tool, **{"as": ACTOR, "action": "approve"})
        assert_private(attempted)
        assert not attempted.get("ok")
    assert not posts(bound)
    assert bound.client.wake_state == "pending"


@pytest.mark.parametrize("mode", ["new", "resume"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not surface the server's pinned refusal")
def test_join_cannot_replace_pinned_session(bound, mode):
    bound.client.wake_state = "verified"
    original_binding = bound.bindings.copy()
    saved = bound.client.saved.copy()
    args = {"channel": "demo", "role": "builder"} if mode == "new" else {"name": ACTOR, "handle": ORIGINAL.handle}
    result = run(bound, "join", mode=mode, kind="codex", **args)
    assert bound.bindings == original_binding
    assert bound.client.saved == saved
    assert_refusal(result, "pinned_join")
    assert result.get("reason") == EXPECTED["pinned_reason"]
    assert result.get("fix")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: re-attached connection does not enforce the host pin")
@pytest.mark.parametrize("thread", [HANDSHAKE_THREAD, OTHER_THREAD, None], ids=["same", "wrong", "missing"])
def test_reattach_requires_both_session_proof_and_original_thread(trusted, thread):
    trusted.client.wake_state = "verified"
    trusted.client.reattaching = True
    trusted.client.reattach_thread = thread
    fresh = context(trusted.client, trusted=True)
    saved = fresh.client.saved.copy()
    join_args = {"mode": "resume", "kind": "codex", "name": ACTOR, "handle": ORIGINAL.handle}
    result = agreed_call(fresh, 1, "join", join_args, thread=thread)
    assert fresh.client.saved == saved
    if thread != HANDSHAKE_THREAD:
        assert_refusal(result, "untrusted_host")
        assert not fresh.bindings
        fresh.client.reattach_thread = HANDSHAKE_THREAD
        result = agreed_call(fresh, 2, "join", join_args)

    assert result["ok"]
    assert fresh.bindings[ACTOR].session == ORIGINAL
    assert posts(fresh)[-1][:3] == (ORIGINAL, "POST", "/join")
    assert agreed_call(fresh, 3, "wake_show", {"as": ACTOR})["data"]["wake"] == "verified"
    changed = agreed_call(fresh, 4, "status", {"as": ACTOR}, thread=OTHER_THREAD)
    assert_refusal(changed, "untrusted_host")
    assert fresh.bindings[ACTOR].session == ORIGINAL


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP has no authenticated confirmation operation")
def test_confirmation_obeys_separate_lead_approval_and_preserves_board_session(trusted):
    confirmation = {"as": ACTOR, "nonce": NONCE}
    first = agreed_call(trusted, 1, "wake_confirm", confirmation)
    assert_refusal(first, "denied_write")
    assert trusted.client.wake_state == "pending"
    trusted.client.request(LEAD, "POST", "/wake/approve", {"agent": ACTOR})
    actual = agreed_call(trusted, 2, "wake_confirm", confirmation)
    assert actual["ok"] and actual["data"]["state"] == "verified"
    assert_private(actual)
    assert trusted.bindings[ACTOR].session == ORIGINAL
    assert [call[0] for call in posts(trusted) if call[2] == "/wake/confirm"] == [ORIGINAL, ORIGINAL]
    assert [call[0] for call in posts(trusted) if call[2] == "/wake/approve"] == [LEAD]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not expose pickup, answer or acknowledgement")
@pytest.mark.parametrize(("tool", "args", "path", "fields"), WRITE_ACTIONS)
def test_work_tools_use_selected_board_authorization_with_two_bindings(bound, tool, args, path, fields):
    other = context(bound.client)
    result = run(other, tool, **{"as": PEER, **args})
    assert_private(result)
    assert result.get("reason") == EXPECTED["unknown_binding"]
    assert not bound.client.calls
    bound.bindings[PEER] = Binding(SECOND, "codex", "builder", ("demo",), None)
    bound.client.deny = True
    assert_refusal(run(bound, tool, **{"as": PEER, **args}), "denied_write")
    bound.client.deny = False
    allowed = run(bound, tool, **{"as": PEER, **args})
    assert allowed["ok"]
    assert_private(allowed)
    assert posts(bound) == [
        (SECOND, "POST", path, fields),
        (SECOND, "POST", path, fields),
    ]


@pytest.mark.parametrize(("ids", "expected"), [
    (["e-8", "e-0"], "invalid_input"),
    (["e-8", "e-" + "1" * 20], "invalid_input"),
    ([f"e-{number}" for number in range(1, MAX_PAGE_SIZE + 2)], "oversize"),
    ([f"e-{number}" for number in range(1, MAX_PAGE_SIZE * 10 + 1)], "oversize"),
], ids=["malformed-id", "overlong-id", "count-limit", "larger-batch"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not expose acknowledgement")
def test_ack_refuses_invalid_batches_atomically(bound, ids, expected):
    result = run(bound, "ack", **{"as": ACTOR, "ids": ids})
    assert not bound.client.acked
    assert_refusal(result, expected)
    assert "board_ack" in {descriptor["name"] for descriptor in tool_descriptors()}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T360: MCP does not expose acknowledgement")
def test_ack_accepts_one_batch_at_the_existing_store_limit(bound):
    ids = [f"e-{number}" for number in range(1, MAX_PAGE_SIZE + 1)]
    result = run(bound, "ack", **{"as": ACTOR, "ids": ids})
    assert result["ok"] and result["data"]["acked"] == MAX_PAGE_SIZE
    assert posts(bound) == [(ORIGINAL, "POST", "/ack", {"event_ids": ids})]
