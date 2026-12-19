"""MCP tool contracts over a recording board transport."""

import json

import pytest

from agent_board.errors import NoSession
from agent_board.mcp_context import ToolContext
from agent_board.mcp_tools import call_tool
from agent_board.store_identity import Session


class Fake:
    def __init__(self):
        self.calls = []
        self.saved = {}
        self.pending_down = False

    def request(self, session, method, path, fields, *, op_key=None):
        self.calls.append((session, method, path, fields, op_key))
        if path == "/join":
            return {"name": "codex-builder", "handle": "123456789abc", "secret": "private-proof"}
        if path == "/whoami":
            return {"name": session.name, "kind": "codex", "channels": ["demo"], "handle": session.handle}
        if path == "/who":
            return {"agents": [{"name": session.name, "role": "builder", "team": "codex"}]}
        if path == "/pending":
            if self.pending_down:
                raise NoSession()
            return {"entries": [{"id": "e-1", "task_id": "T1", "type": "post", "data": {"text": "private note"}}]}
        if path == "/inbox":
            return {"entries": [], "next_after": None}
        return {"id": "e-2", "type": "post", "author": session.name, "data": {"text": "hello"}}

    def save(self, session):
        self.saved[(session.name, session.handle)] = session

    def load(self, name, handle):
        return self.saved[(name, handle)]


@pytest.fixture
def context():
    return ToolContext(Fake(), "/project", "/project", "/project/.git", "codex")


def run(ctx, tool, **args):
    result = call_tool(ctx, "board_" + tool, args)
    return json.loads(result["content"][0]["text"])


def join(ctx):
    return run(ctx, "join", mode="new", channel="demo", kind="codex", role="builder", op_key="join-1")


def test_unbound_actor_never_reaches_server(context):
    value = run(context, "read", **{"as": "foreign"}, target="T1")
    assert value["reason"] == "not_bound_here"
    assert context.client.calls == []


def test_enroll_and_status(context):
    joined = join(context)
    assert joined["data"]["resume"]["handle"] == "123456789abc"
    assert "private-proof" not in str(joined)
    assert context.client.saved[("codex-builder", "123456789abc")] == Session("codex-builder", "123456789abc", "private-proof")
    assert run(context, "status")["data"]["bound"] == [{"as": "codex-builder", "kind": "codex", "role": "builder"}]
    status = run(context, "status", **{"as": "codex-builder"})
    assert "123456789abc" not in str(status)
    assert "private note" not in str(status)


def test_snapshot_and_committed_write_with_failed_footer(context):
    join(context)
    actor = {"as": "codex-builder"}
    run(context, "inbox", **actor, after="e-1")
    assert any(c[2:4] == ("/inbox", {"limit": 20, "after": "e-1"}) for c in context.client.calls)
    context.client.pending_down = True
    posted = run(context, "post", **actor, task="T1", text="hello", op_key="write-1")
    assert posted["ok"] and posted["waiting"] == "Waiting for you: unavailable"
    assert posted["board_text"][0]["text"] == "hello"
    assert context.client.calls[-2][4] == "write-1"


def test_bounded_read_page_keeps_newest_records_and_resume_cursor(context):
    join(context)
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path.endswith("/thread"):
            return {"events": [{"id": f"e-{i}", "author": "helper", "data": {"text": "a" * 16000}} for i in range(1, 31)]}
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    result = call_tool(context, "board_read", {"as": "codex-builder", "target": "T3", "limit": 30})
    assert len(json.dumps(result).encode()) < 256 * 1024
    data = json.loads(result["content"][0]["text"])["data"]
    assert data["events"][-1]["id"] == "e-30"
    assert data["next_before"] == data["events"][0]["id"]


def test_reject_bad_task_id_and_disallowed_fields(context):
    join(context)
    for args in ({"task": "../who"}, {"task": "T1", "claim_id": "c-1"}):
        assert run(context, "handoff", **{"as": "codex-builder"}, **args)["error"] == "invalid_input"


def test_inbox_limit_and_scoped_helpers(context):
    join(context)
    assert run(context, "inbox", **{"as": "codex-builder"}, limit=True)["error"] == "invalid_input"
    result = run(context, "join", mode="helper", **{"as": "different"}, kind="codex", role="builder", channel="demo", op_key="j2")
    assert result["reason"] == "not_bound_here"


def test_unknown_error_does_not_echo_exception_text(context):
    join(context)

    def broken(*args, **kwargs):
        raise RuntimeError("private diagnostic")

    context.client.request = broken
    result = run(context, "read", **{"as": "codex-builder"}, target="T1")
    assert result["error"] == "internal"
    assert "private diagnostic" not in str(result)


def test_bad_host_kind_does_not_enroll(context):
    assert run(context, "join", mode="new", kind="claude", role="builder", channel="demo", op_key="j")["error"] == "kind_mismatch"
    assert not context.client.calls


def test_resume_stale_local_handle_never_loads_proof(context):
    join(context)
    result = run(context, "join", mode="resume", name="codex-builder", handle="abcdef123456", kind="codex", op_key="r")
    assert result["reason"] == "not_bound_here"


def test_full_connection_refuses_before_server_io(context):
    join(context)
    for n in range(31):
        context.bindings[str(n)] = context.bindings["codex-builder"]
    context.client.calls.clear()
    assert run(context, "join", mode="new", kind="codex", role="builder", channel="demo", op_key="j")["error"] == "limit_reached"
    assert not context.client.calls


def test_task_and_question_results(context):
    join(context)
    actor = {"as": "codex-builder"}
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path == "/tasks/next":
            return {"tasks": [{"id": "T2", "title": "Demo issue", "state": "ready"}]}
        if path.endswith("/ask"):
            assert fields == {"text": "Ready?", "target": "helper"}
            return {"id": "e-5", "author": "codex-builder", "data": {"question_id": "Q-3", "question": "Ready?"}}
        if path.endswith("/handoff"):
            return {"task_id": "T2", "repo": "/private/checkout", "open_questions": [
                {"id": "Q-3", "event_id": "e-5", "question": "Ready?", "asker": "codex-builder"}]}
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    assert run(context, "tasks", **actor, next=True)["data"]["tasks"][0]["id"] == "T2"
    question = run(context, "ask", **actor, task="T2", text="Ready?", target="helper", op_key="ask-1")
    assert question["board_text"][0]["text"] == "Ready?"
    handoff = run(context, "handoff", **actor, task="T2")
    assert "/private/checkout" not in str(handoff)
    assert handoff["data"]["open_questions"][0]["id"] == "Q-3"


def test_resume_without_local_proof_has_recovery_hint(context):
    result = run(context, "join", mode="resume", name="codex-builder", handle="abcdef123456", kind="codex", op_key="r")
    assert result["error"] == "session_lost"
    assert result["fix"]


def test_rotated_resume_recovers_only_matching_saved_proof(context):
    from agent_board.errors import SessionReplaced

    original = context.client.request
    old = Session("codex-builder", "abcdef123456", "old-fake")
    fresh = Session(old.name, "123456789abc", "new-fake")
    context.client.save(old)

    def request(session, method, path, fields, *, op_key=None):
        if path == "/join":
            assert session == old
            assert fields == {"name": old.name, "kind": "codex", "resume": old.handle, "cwd": "/project"}
            raise SessionReplaced(reason="rotated", handle=fresh.handle)
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    args = {"mode": "resume", "kind": "codex", "name": old.name, "handle": old.handle, "op_key": "r"}
    assert run(context, "join", **args)["error"] == "session_lost"
    context.client.save(fresh)
    result = run(context, "join", **args)
    assert result["data"]["resume"]["handle"] == fresh.handle
    assert old.handle not in str(result)
    assert fresh.secret not in str(result)


def test_lost_join_uses_safe_name_and_repair(context):
    from agent_board.errors import IdentityConflict

    def request(*args, **kwargs):
        raise IdentityConflict(reason="join_reply_lost", name="codex-builder", secret="private-diagnostic")

    context.client.request = request
    result = join(context)
    assert (result["error"], result["reason"]) == ("identity_conflict", "join_reply_lost")
    assert "codex-builder" in result["fix"]
    assert "private-diagnostic" not in str(result)


def test_wire_refusals_only_forward_valid_recovery_fields():
    from agent_board.errors import IdentityConflict, SessionReplaced
    from agent_board.server_errors import refusal

    for error, expected in (
        (IdentityConflict(reason="join_reply_lost", name="codex-builder"), {"name": "codex-builder"}),
        (SessionReplaced(reason="rotated", handle="abcdef123456"), {"handle": "abcdef123456"}),
        (SessionReplaced(reason="rotated", handle="f" * 64), {}),
    ):
        _, body, _ = refusal(error, "/join")
        assert body == {"error": error.code, "reason": error.details["reason"], **expected}
