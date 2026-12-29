"""Record the pending wake v2 MCP contracts before implementation."""

import io
import json
import re
import sys
from threading import Event

import pytest

from agent_board import cli, mcp_stdio
from agent_board.errors import IdentityConflict, InvalidInput, NotAllowed, TooLarge
from agent_board.mcp_context import Binding, ToolContext
from agent_board.mcp_tools import tool_descriptors
from agent_board.store_common import MAX_PAGE_SIZE, MAX_QUESTION_BYTES
from agent_board.store_identity import Session
from agent_board.window import WindowInfo
from test_mcp_tools import Fake, run
from waits import MUST_HAPPEN

ACTOR = "codex-builder"
PEER = "codex-peer"
NONCE = "w-123456789abcdef0"
HANDSHAKE_THREAD = "01234567-89ab-4cde-8f01-23456789abcd"
OTHER_THREAD = "fedcba98-7654-4321-8fed-cba987654321"
ORIGINAL = Session(ACTOR, "123456789abc", "existing-proof")
SECOND = Session(PEER, "223456789abc", "peer-proof")
LEAD = Session("codex-lead", "323456789abc", "lead-proof")
REPLACEMENT = Session(ACTOR, "987654321abc", "replacement-proof")
NEW_JOIN = {"mode": "new", "kind": "codex", "channel": "demo", "role": "builder"}
RESUME_JOIN = {"mode": "resume", "kind": "codex", "name": ACTOR, "handle": ORIGINAL.handle}
# Provisional name for the test seam. Only the real launcher may grant trust.
TRUST_ATTRIBUTE = "trusted_codex_transport"
EXPECTED = {
    "untrusted_host": "identity_conflict",
    "unsafe_host_mode": "unsafe_host_mode",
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


def id_number(value, prefix):
    if not isinstance(value, str) or re.fullmatch(fr"{prefix}[1-9][0-9]{{0,18}}", value) is None:
        raise InvalidInput()
    number = int(value[len(prefix):])
    if number >= 2**63:
        raise InvalidInput()
    return number


class WakeTransport(Fake):
    def __init__(self):
        super().__init__()
        self.saved[(ACTOR, ORIGINAL.handle)] = ORIGINAL
        self.wake_state = "pending"
        self.deny = False
        self.acked = set()
        self.committed_work = []

    def join(self, session, fields):
        thread = fields.get("codex_thread")
        if self.wake_state != "verified":
            target = REPLACEMENT
        elif "resume" in fields and session == ORIGINAL and thread == HANDSHAKE_THREAD:
            target = ORIGINAL
        elif "resume" not in fields and thread != HANDSHAKE_THREAD:
            target = SECOND
        else:
            raise IdentityConflict(reason=EXPECTED["pinned_reason"], handle=ORIGINAL.handle,
                                   secret=ORIGINAL.secret, thread=HANDSHAKE_THREAD)
        return {"name": target.name, "handle": target.handle, "secret": target.secret}

    def work(self, session, path, fields):
        if self.deny:
            raise NotAllowed()
        if path == "/ack":
            ids = fields["event_ids"]
            if len(ids) > MAX_PAGE_SIZE:
                raise TooLarge()
            incoming = {id_number(item, "e-") for item in ids}
            newly_acked = incoming - self.acked
            self.acked.update(incoming)
            self.committed_work.append(path)
            return {"acked": len(newly_acked)}
        event = {"id": "e-9", "author": session.name, "task_id": "T1", "data": {}}
        _, _, target, _ = path.split("/")
        if path.endswith("/pickup"):
            id_number(target, "e-")
            if "commit" in fields and re.fullmatch(r"[0-9a-fA-F]{7,64}", fields["commit"]) is None:
                raise InvalidInput()
            self.committed_work.append(path)
            return {"receipt": {**event, "type": "pickup"},
                    "request": {**event, "id": target, "type": "review.request"}}
        id_number(target, "Q-")
        if len(fields["text"].encode("utf-8")) > MAX_QUESTION_BYTES:
            raise TooLarge()
        self.committed_work.append(path)
        return {**event, "type": "question.answer"}

    def request(self, session, method, path, fields, *, op_key=None):
        if path == "/join":
            self.calls.append((session, method, path, fields, op_key))
            return self.join(session, fields)
        if path == "/wake":
            self.calls.append((session, method, path, fields, op_key))
            return {"agent": session.name, "wake": self.wake_state,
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
        if path == "/wake/disable":
            self.calls.append((session, method, path, fields, op_key))
            self.wake_state = "off"
            return {"agent": session.name, "state": "off"}
        if path == "/ack" or path.endswith(("/pickup", "/answer")):
            self.calls.append((session, method, path, fields, op_key))
            return self.work(session, path, fields)
        return super().request(session, method, path, fields, op_key=op_key)


def context(transport, *, kind="codex", trusted=False, bound=False):
    ctx = ToolContext(transport, "/project", "/project", "/project/.git", kind,
                      trusted_codex_transport=trusted)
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


def host_call(ctx, request_id, tool, args, *, thread=None, nested=None, mode_tags=None):
    params = {"name": "board_" + tool, "arguments": args}
    metadata = {}
    if thread is not None:
        metadata["threadId"] = thread
    if nested is not None:
        metadata["x-codex-turn-metadata"] = {"thread_id": nested, **(mode_tags or {})}
    if metadata:
        params["_meta"] = metadata
    reply = mcp_stdio._dispatch(mcp_stdio._Request(request_id, "tools/call", params), ctx)
    result = json.loads(reply["result"]["content"][0]["text"])
    if not result.get("ok"):
        assert_private(reply)
    return result


def agreed_call(ctx, request_id, tool, args, *, thread=HANDSHAKE_THREAD, mode_tags=None):
    return host_call(ctx, request_id, tool, args, thread=thread, nested=thread, mode_tags=mode_tags)


def posts(ctx):
    return [call[:4] for call in ctx.client.calls if call[1] == "POST"]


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
def test_trusted_stdio_refuses_an_unproven_later_call(trusted, tool, extra, next_thread):
    actor = {"as": ACTOR}
    first = agreed_call(trusted, 1, "wake_enable", actor)
    assert first["ok"] and first["data"]["state"] == "pending"
    before = trusted.client.calls[:]
    refused = agreed_call(trusted, 2, tool, {**actor, **extra}, thread=next_thread)
    assert trusted.client.calls == before
    assert_refusal(refused, "untrusted_host")
    assert refused.get("fix")


def test_stdio_pins_in_receive_order_even_when_worker_order_differs(trusted, monkeypatch):
    def frame(request_id, method, params):
        return mcp_stdio._encode({"id": request_id, "method": method, "params": params})

    def tool_params(thread):
        return {"name": "board_status", "arguments": {}, "_meta": {
            "threadId": thread, "x-codex-turn-metadata": {"thread_id": thread},
        }}

    input_stream = io.BytesIO(frame(0, "initialize", {"protocolVersion": "2025-11-25"})
                              + frame(1, "tools/call", tool_params(HANDSHAKE_THREAD))
                              + frame(2, "tools/call", tool_params(OTHER_THREAD)))
    output = io.BytesIO()
    second_finished = Event()
    dispatch = mcp_stdio._dispatch

    def delayed_first(request, ctx):
        if request.id == 1:
            assert second_finished.wait(timeout=MUST_HAPPEN)
        try:
            return dispatch(request, ctx)
        finally:
            if request.id == 2:
                second_finished.set()

    monkeypatch.setattr(mcp_stdio, "_dispatch", delayed_first)
    mcp_stdio.serve_stdio(input_stream, output, open_connection=lambda: trusted, close_connection=lambda _: None)
    replies = {reply["id"]: reply for reply in map(json.loads, output.getvalue().splitlines())}
    first = json.loads(replies[1]["result"]["content"][0]["text"])
    second = json.loads(replies[2]["result"]["content"][0]["text"])
    assert first["ok"]
    assert_refusal(second, "untrusted_host")


@pytest.mark.parametrize("mode_tags", [{"sandbox": "none"}, {"sandbox_mode": "danger-full-access"}],
                         ids=["sandbox-none", "danger-full-access"])
@pytest.mark.parametrize(("tool", "extra"), [("wake_enable", {}), ("wake_confirm", {"nonce": NONCE})])
def test_trusted_host_with_disabled_sandbox_cannot_write_wake(trusted, tool, extra, mode_tags):
    trusted.client.wake_state = "approved"
    result = agreed_call(trusted, 1, tool, {"as": ACTOR, **extra}, mode_tags=mode_tags)
    assert not posts(trusted)
    assert_refusal(result, "unsafe_host_mode")
    assert result.get("fix")
    assert trusted.client.wake_state == "approved"


def test_reported_unsafe_mode_preserves_ordinary_access_and_wake_disable(trusted):
    trusted.client.wake_state = "verified"
    actor = {"as": ACTOR}
    tags = {"sandbox": "none"}
    status = agreed_call(trusted, 1, "status", actor, mode_tags=tags)
    assert status["ok"] and status["data"]["identity"]["name"] == ACTOR
    assert not posts(trusted)

    disabled = agreed_call(trusted, 2, "wake_disable", actor, mode_tags=tags)
    assert disabled["ok"] and disabled["data"]["state"] == "off"
    assert trusted.client.wake_state == "off"
    assert posts(trusted) == [(ORIGINAL, "POST", "/wake/disable", {})]
    assert_private(disabled)


@pytest.mark.parametrize("mode_tags", [{}, {"sandbox": "unknown", "sandbox_mode": "unknown"}],
                         ids=["absent", "unknown"])
def test_wake_show_discloses_missing_or_unknown_mode_evidence(trusted, mode_tags):
    result = agreed_call(trusted, 1, "wake_show", {"as": ACTOR}, mode_tags=mode_tags)
    assert result["ok"]
    assert result["data"].get("host_mode") == "not_attested"
    assert not posts(trusted)


@pytest.mark.parametrize(("tool", "args"), [("wake_enable", {}), ("wake_confirm", {"nonce": NONCE})])
def test_matching_metadata_on_untrusted_transport_cannot_set_up_wake(bound, tool, args):
    result = agreed_call(bound, 1, tool, {"as": ACTOR, **args})
    assert not posts(bound)
    assert_refusal(result, "untrusted_host")
    assert "board mcp --host codex" in result.get("fix", "")


@pytest.mark.parametrize(("key", "value"), MODEL_THREADS, ids=[item[0] for item in MODEL_THREADS])
def test_model_supplied_thread_cannot_change_missing_proof_outcome(bound, key, value):
    actor = {"as": ACTOR}
    supplied = host_call(bound, 1, "wake_enable", {**actor, key: value})
    absent = host_call(bound, 2, "wake_enable", actor)
    assert not posts(bound)
    assert supplied == absent
    assert_refusal(supplied, "untrusted_host")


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
    result = agreed_call(fresh, 1, "join", RESUME_JOIN)
    assert_refusal(result, "missing_proof")
    assert not fresh.bindings
    assert not fresh.client.saved
    assert not posts(fresh)


@pytest.mark.parametrize(("options", "detected", "kind", "trusted"), [
    ([], "codex", "codex", False),
    ([], "claude", "claude", False),
    ([], "cursor", "cursor", False),
    ([], None, None, False),
    (["--host", "codex"], None, "codex", True),
], ids=["default-codex", "default-claude", "default-cursor", "default-undetected", "explicit-codex"])
def test_real_cli_stdio_launcher_only_trusts_explicit_codex(monkeypatch, tmp_path, options, detected, kind, trusted):
    captured = []

    def capture_context(_stdin, _stdout, *, open_connection, close_connection):
        ctx = open_connection()
        captured.append(ctx)
        close_connection(ctx)

    with monkeypatch.context() as patch:
        patch.chdir(tmp_path)
        patch.setenv("BOARD_HOME", str(tmp_path / "home"))
        patch.setenv("BOARD_STATE", str(tmp_path / "state"))
        patch.setattr(cli, "detect_window", lambda _env: WindowInfo(detected, None, False, False))
        patch.setattr(mcp_stdio, "serve_stdio", capture_context)
        patch.setattr(sys, "argv", ["board", "mcp", *options])
        patch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO()))
        patch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO()))
        code = cli.main()
    assert code == 0
    ctx, = captured
    assert ctx.host_kind == kind
    assert getattr(ctx, TRUST_ATTRIBUTE, False) is trusted


def test_default_transport_context_keeps_ordinary_access_without_wake_trust(bound):
    assert getattr(bound, TRUST_ATTRIBUTE, False) is False
    result = agreed_call(bound, 1, "status", {"as": ACTOR})
    assert result["ok"] and result["data"]["identity"]["name"] == ACTOR
    assert not posts(bound)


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


@pytest.mark.parametrize("tags", [None, {"sandbox": "none"}], ids=["unreported", "unsafe"])
def test_join_from_pinned_window_cannot_replace_session(trusted, tags):
    trusted.client.wake_state = "verified"
    original_binding = trusted.bindings.copy()
    saved = trusted.client.saved.copy()
    result = agreed_call(trusted, 1, "join", NEW_JOIN, mode_tags=tags)
    assert trusted.bindings == original_binding
    assert trusted.client.saved == saved
    assert_refusal(result, "pinned_join")
    assert result.get("reason") == EXPECTED["pinned_reason"]
    assert "board wake disable" in result.get("fix", "")
    join, = posts(trusted)
    assert join[:3] == (None, "POST", "/join")
    assert join[3].get("codex_thread") == HANDSHAKE_THREAD


@pytest.mark.parametrize("tags", [None, {"sandbox_mode": "danger-full-access"}], ids=["unreported", "unsafe"])
def test_new_join_from_different_window_leaves_pinned_window_untouched(trusted, tags):
    trusted.client.wake_state = "verified"
    fresh = context(trusted.client, trusted=True)
    result = agreed_call(fresh, 1, "join", NEW_JOIN, thread=OTHER_THREAD, mode_tags=tags)
    assert result["ok"]
    assert fresh.bindings[PEER].session == SECOND
    assert trusted.bindings[ACTOR].session == ORIGINAL
    assert fresh.client.saved == {(ACTOR, ORIGINAL.handle): ORIGINAL, (PEER, SECOND.handle): SECOND}
    join, = posts(fresh)
    assert join[:3] == (None, "POST", "/join")
    assert join[3].get("codex_thread") == OTHER_THREAD


def test_untrusted_resume_does_not_forward_matching_metadata_or_model_thread(bound):
    bound.client.wake_state = "verified"
    original_binding = bound.bindings.copy()
    saved = bound.client.saved.copy()
    result = agreed_call(bound, 1, "join", {**RESUME_JOIN, "codex_thread": HANDSHAKE_THREAD})
    assert bound.bindings == original_binding
    assert bound.client.saved == saved
    assert_refusal(result, "pinned_join")
    assert all("codex_thread" not in fields for _, _, _, fields in posts(bound))


@pytest.mark.parametrize("pinned", [False, True], ids=["ordinary-resume", "wake-reattach"])
def test_unsafe_mode_blocks_only_resume_that_would_reattach_wake(trusted, pinned):
    trusted.client.wake_state = "verified" if pinned else "off"
    fresh = context(trusted.client, trusted=True)
    saved = fresh.client.saved.copy()
    result = agreed_call(fresh, 1, "join", RESUME_JOIN, mode_tags={"sandbox_mode": "danger-full-access"})
    assert len(posts(fresh)) == 1
    join = posts(fresh)[0]
    assert join[:3] == (ORIGINAL, "POST", "/join")
    assert "codex_thread" not in join[3]
    if pinned:
        assert_refusal(result, "unsafe_host_mode")
        assert not fresh.bindings
        assert fresh.client.saved == saved
    else:
        assert result["ok"]
        assert fresh.bindings[ACTOR].session == REPLACEMENT


def test_reattach_with_proof_and_same_thread_preserves_session_and_pins_connection(trusted):
    trusted.client.wake_state = "verified"
    fresh = context(trusted.client, trusted=True)
    saved = fresh.client.saved.copy()
    result = agreed_call(fresh, 1, "join", RESUME_JOIN)
    assert fresh.client.saved == saved
    assert result["ok"]
    assert fresh.bindings[ACTOR].session == ORIGINAL
    join, = posts(fresh)
    assert join[:3] == (ORIGINAL, "POST", "/join")
    assert join[3].get("codex_thread") == HANDSHAKE_THREAD
    assert agreed_call(fresh, 2, "wake_show", {"as": ACTOR})["data"]["wake"] == "verified"
    changed = agreed_call(fresh, 3, "status", {"as": ACTOR}, thread=OTHER_THREAD)
    assert_refusal(changed, "untrusted_host")
    assert fresh.bindings[ACTOR].session == ORIGINAL


def test_agreeing_wrong_thread_reaches_board_and_requires_reconnect_before_retry(trusted):
    trusted.client.wake_state = "verified"
    fresh = context(trusted.client, trusted=True)
    saved = fresh.client.saved.copy()
    refused = agreed_call(fresh, 1, "join", RESUME_JOIN, thread=OTHER_THREAD)
    join, = posts(fresh)
    assert join[:3] == (ORIGINAL, "POST", "/join")
    assert join[3].get("codex_thread") == OTHER_THREAD
    assert_refusal(refused, "pinned_join")
    assert not fresh.bindings
    assert fresh.client.saved == saved

    changed = agreed_call(fresh, 2, "join", RESUME_JOIN)
    assert_refusal(changed, "untrusted_host")
    assert posts(fresh) == [join]
    assert not fresh.bindings
    assert fresh.client.saved == saved

    reconnected = context(trusted.client, trusted=True)
    attached = agreed_call(reconnected, 1, "join", RESUME_JOIN)
    assert attached["ok"]
    assert reconnected.bindings[ACTOR].session == ORIGINAL
    assert reconnected.client.saved == saved
    _, retry = posts(reconnected)
    assert retry[:3] == (ORIGINAL, "POST", "/join")
    assert retry[3].get("codex_thread") == HANDSHAKE_THREAD


def test_reattach_with_missing_markers_does_not_pin_connection(trusted):
    trusted.client.wake_state = "verified"
    fresh = context(trusted.client, trusted=True)
    refused = host_call(fresh, 1, "join", RESUME_JOIN)
    assert_refusal(refused, "untrusted_host")
    assert not posts(fresh)
    assert not fresh.bindings
    assert all("codex_thread" not in fields for _, _, _, fields in posts(fresh))

    attached = agreed_call(fresh, 2, "join", RESUME_JOIN)
    assert attached["ok"]
    assert fresh.bindings[ACTOR].session == ORIGINAL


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


@pytest.mark.parametrize(("tool", "args", "expected"), [
    ("pickup", {"event": "e-0"}, "invalid_input"),
    ("pickup", {"event": f"e-{2**63}"}, "invalid_input"),
    ("pickup", {"event": "e-7", "commit": "a" * 6}, "invalid_input"),
    ("pickup", {"event": "e-7", "commit": "a" * 65}, "invalid_input"),
    ("pickup", {"event": "e-7", "commit": "g" * 7}, "invalid_input"),
    ("answer", {"question": "Q-0", "text": "Done"}, "invalid_input"),
    ("answer", {"question": f"Q-{2**63}", "text": "Done"}, "invalid_input"),
    ("answer", {"question": "Q-3", "text": "é" * (MAX_QUESTION_BYTES // 2) + "a"}, "oversize"),
], ids=["event-format", "event-limit", "commit-short", "commit-long", "commit-format",
        "question-format", "question-limit", "answer-bytes"])
def test_work_refuses_values_outside_existing_route_limits(bound, tool, args, expected):
    result = run(bound, tool, **{"as": ACTOR, **args})
    assert not bound.client.committed_work
    assert_refusal(result, expected)
    assert f"board_{tool}" in {descriptor["name"] for descriptor in tool_descriptors()}


@pytest.mark.parametrize(("tool", "args", "path", "fields"), [
    ("pickup", {"event": "e-7", "commit": "a" * 7}, "/events/e-7/pickup", {"commit": "a" * 7}),
    ("pickup", {"event": "e-7", "commit": "a" * 64}, "/events/e-7/pickup", {"commit": "a" * 64}),
    ("answer", {"question": "Q-3", "text": "é" * (MAX_QUESTION_BYTES // 2)}, "/questions/Q-3/answer",
     {"text": "é" * (MAX_QUESTION_BYTES // 2)}),
], ids=["commit-minimum", "commit-maximum", "answer-byte-limit"])
def test_work_accepts_values_at_existing_route_limits(bound, tool, args, path, fields):
    result = run(bound, tool, **{"as": ACTOR, **args})
    assert result["ok"]
    assert posts(bound) == [(ORIGINAL, "POST", path, fields)]
    assert bound.client.committed_work == [path]


@pytest.mark.parametrize(("ids", "expected"), [
    (["e-8", "e-0"], "invalid_input"),
    (["e-8", "e-" + "1" * 20], "invalid_input"),
    ([f"e-{number}" for number in range(1, MAX_PAGE_SIZE + 2)], "oversize"),
    ([f"e-{number}" for number in range(1, MAX_PAGE_SIZE * 10 + 1)], "oversize"),
], ids=["malformed-id", "overlong-id", "count-limit", "larger-batch"])
def test_ack_refuses_invalid_batches_atomically(bound, ids, expected):
    result = run(bound, "ack", **{"as": ACTOR, "ids": ids})
    assert not bound.client.acked
    assert not bound.client.committed_work
    assert_refusal(result, expected)
    assert "board_ack" in {descriptor["name"] for descriptor in tool_descriptors()}


def test_ack_accepts_one_batch_at_the_existing_store_limit(bound):
    ids = [f"e-{number}" for number in range(1, MAX_PAGE_SIZE + 1)]
    result = run(bound, "ack", **{"as": ACTOR, "ids": ids})
    assert result["ok"] and result["data"]["acked"] == MAX_PAGE_SIZE
    assert posts(bound) == [(ORIGINAL, "POST", "/ack", {"event_ids": ids})]


def test_codex_hears_that_the_limit_kept_the_confirmation_back(trusted, monkeypatch):
    request = trusted.client.request

    def limited(session, method, path, fields, **options):
        if path == "/wake/enable":
            return {"agent": ACTOR, "state": "approved", "handshake": None, "thread": HANDSHAKE_THREAD, "next_confirmation_at": 1_320.0}
        return request(session, method, path, fields, **options)

    monkeypatch.setattr(trusted.client, "request", limited)
    reply = agreed_call(trusted, 1, "wake_enable", {"as": ACTOR})
    assert reply["data"] == {"agent": ACTOR, "state": "approved", "handshake": None, "next_confirmation_at": 1_320.0}
    assert reply["next"].startswith("No confirmation was sent") and "Enable wake again in this chat from " in reply["next"]
    assert_private(reply)
