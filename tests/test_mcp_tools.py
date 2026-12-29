"""MCP tool contracts over a recording board transport."""

import json
import re

import pytest

from agent_board import reachability
from agent_board.errors import NoSession
from agent_board.mcp_context import ToolContext
from agent_board.mcp_tools import call_tool
from agent_board.store_identity import Session
from waits import MUST_HAPPEN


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
        return {"id": "e-2", "type": "post", "task_id": "T1", "subject": "T1", "author": session.name,
                "data": {"text": "hello"}}

    def save(self, session):
        self.saved[(session.name, session.handle)] = session

    def load(self, name, handle):
        return self.saved[(name, handle)]

    def rebind(self, old, new, codex_thread):
        pass


@pytest.fixture
def context():
    return ToolContext(Fake(), "/project", "/project", "/project/.git", "codex")


def run(ctx, tool, **args):
    result = call_tool(ctx, "board_" + tool, args)
    return json.loads(result["content"][0]["text"])


def join(ctx):
    return run(ctx, "join", mode="new", channel="demo", kind="codex", role="builder", op_key="join-key1")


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
    posted = run(context, "post", **actor, task="T1", text="hello", op_key="write-key1")
    assert posted["ok"] and posted["waiting"] == "Waiting for you: unavailable"
    assert posted["data"]["task_id"] == "T1"
    assert posted["board_text"] == [{"event": "e-2", "author": "codex-builder", "text": "hello"}]
    assert context.client.calls[-2][4] == f"{context.connection_id}:write-key1"


def test_read_keeps_identical_messages_from_distinct_events(context):
    join(context)
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path == "/tasks/T1/thread":
            return {"events": [
                {"id": event, "type": "post", "task_id": "T1", "subject": "T1", "author": "helper",
                 "data": {"text": "hello"}}
                for event in ("e-2", "e-3")
            ]}
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    result = run(context, "read", **{"as": "codex-builder"}, target="T1")
    assert result["board_text"] == [
        {"event": "e-2", "author": "helper", "text": "hello"},
        {"event": "e-3", "author": "helper", "text": "hello"},
    ]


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
    result = run(context, "join", mode="helper", **{"as": "different"}, kind="codex", role="builder", channel="demo", op_key="helper-key")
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
    result = run(context, "join", mode="new", kind="claude", role="builder", channel="demo", op_key="join-key2")
    assert result["error"] == "kind_mismatch"
    assert result["fix"] == "Use kind codex for this host."
    assert not context.client.calls


def test_grok_kind_alias_joins_as_canonical_host_kind(context):
    context.host_kind = "cursor"
    result = run(context, "join", mode="new", kind="grok", role="builder", channel="demo")
    assert result["ok"]
    assert context.client.calls[0][2] == "/join"
    assert context.client.calls[0][3]["kind"] == "cursor"
    assert result["data"]["kind"] == "cursor"
    assert result["data"]["resume"]["kind"] == "cursor"
    assert context.bindings[result["data"]["as"]].kind == "cursor"


def test_unknown_kind_is_refused_before_board_io(context):
    context.host_kind = None
    result = run(context, "join", mode="new", kind="unsupported", role="builder", channel="demo")
    assert result["error"] == "invalid_input"
    assert not context.client.calls


@pytest.mark.parametrize("args", [
    {"mode": "new", "channel": "demo"},
    {"mode": "helper", "role": "builder", "channel": "demo"},
    {"mode": "resume", "name": "codex-builder"},
    {"mode": "new", "role": "builder", "channel": "demo", "as": "different"},
    {"mode": "resume", "name": "codex-builder", "handle": "123456789abc", "role": "builder"},
])
def test_join_still_validates_mode_specific_inputs_before_board_io(context, args):
    result = run(context, "join", kind="codex", **args)
    assert result["error"] == "invalid_input"
    assert not context.client.calls


def test_resume_stale_local_handle_never_loads_proof(context):
    join(context)
    result = run(context, "join", mode="resume", name="codex-builder", handle="abcdef123456", kind="codex", op_key="resume-1")
    assert result["reason"] == "already_bound"
    assert "codex-builder" in result["fix"]


def test_full_connection_refuses_before_server_io(context):
    join(context)
    for n in range(31):
        context.bindings[str(n)] = context.bindings["codex-builder"]
    context.client.calls.clear()
    result = run(context, "join", mode="new", kind="codex", role="builder", channel="demo", op_key="join-key2")
    assert (result["error"], result["reason"]) == ("busy", "limit_reached")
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
    tasks = run(context, "tasks", **actor, next=True)
    assert tasks["data"]["tasks"][0]["id"] == "T2"
    assert "Demo issue" not in str(tasks["data"])
    assert tasks["board_text"][0]["text"] == "Demo issue"
    question = run(context, "ask", **actor, task="T2", text="Ready?", target="helper", op_key="ask-key1")
    assert question["board_text"][0]["text"] == "Ready?"
    handoff = run(context, "handoff", **actor, task="T2")
    assert "/private/checkout" not in str(handoff)
    assert handoff["data"]["open_questions"][0]["id"] == "Q-3"


def test_resume_without_local_proof_has_recovery_hint(context):
    result = run(context, "join", mode="resume", name="codex-builder", handle="abcdef123456", kind="codex", op_key="resume-1")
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
    args = {"mode": "resume", "kind": "codex", "name": old.name, "handle": old.handle, "op_key": "resume-1"}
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


def test_enrollment_persists_proof_before_publishing_alias(context):
    from agent_board.paths import LocalFiles

    def fail_save(session):
        assert session.name not in context.bindings
        raise LocalFiles()

    context.client.save = fail_save
    result = join(context)
    assert result["error"] == "local_files"
    assert run(context, "status")["data"]["bound"] == []
    assert run(context, "read", **{"as": "codex-builder"}, target="T1")["reason"] == "not_bound_here"


def test_two_enrollments_cannot_both_request_the_last_slot(context):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    join(context)
    parent = context.bindings["codex-builder"]
    context.bindings.update({str(n): parent for n in range(30)})
    first_entered, second_started, second_entered, release_first = (Event() for _ in range(4))
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path == "/join":
            if op_key.endswith(":join-one"):
                first_entered.set()
                assert release_first.wait(MUST_HAPPEN)
            else:
                second_entered.set()
            return {"name": f"helper-{op_key.rsplit(':', 1)[-1]}", "handle": "123456789abc", "secret": "private-proof"}
        return original(session, method, path, fields, op_key=op_key)

    def enroll(key):
        if key == "two":
            second_started.set()
        return run(context, "join", mode="helper", **{"as": parent.session.name}, kind="codex",
                   role="builder", channel="demo", op_key=f"join-{key}")

    context.client.request = request
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(enroll, "one")
        try:
            assert first_entered.wait(MUST_HAPPEN)
            second = pool.submit(enroll, "two")
            assert second_started.wait(MUST_HAPPEN)
            assert not second_entered.wait(0.25)
        finally:
            release_first.set()
        assert first.result(timeout=5)["ok"]
        refused = second.result(timeout=5)
        assert (refused["error"], refused["reason"]) == ("busy", "limit_reached")
    assert len(context.bindings) == 32
    assert not second_entered.is_set()


def test_all_enrollment_modes_and_ask_forward_operation_key(context):
    joined = join(context)["data"]
    actor = {"as": joined["as"]}
    run(context, "join", mode="helper", **actor, channel="demo", kind="codex", role="builder", op_key="j-helper")
    run(context, "join", mode="resume", **joined["resume"], op_key="j-resume")
    run(context, "ask", **actor, task="T1", target="reviewer", text="Ready?", op_key="ask-unique")
    writes = [(path, key.removeprefix(context.connection_id + ":")) for _, method, path, _, key in context.client.calls if method == "POST"]
    assert writes == [("/join", "join-key1"), ("/join", "j-helper"), ("/join", "j-resume"), ("/tasks/T1/ask", "ask-unique")]


@pytest.mark.parametrize("bad", [{"channel": {}}, {"before": 1}, {"next": "no"}, {"unrouted": 1}, {"all": None}])
def test_tasks_refuses_invalid_filters_before_board_io(context, bad):
    join(context)
    context.client.calls.clear()
    assert run(context, "tasks", **{"as": "codex-builder"}, **bad)["error"] == "invalid_input"
    assert not context.client.calls


@pytest.mark.parametrize("mode,extra", [("resume", {"name": "codex-builder", "handle": "abcdef123456"}),
                                         ("helper", {"as": "codex-builder", "channel": "demo", "role": "builder"})])
def test_host_kind_checked_in_all_modes(context, mode, extra):
    assert run(context, "join", mode=mode, kind="claude", op_key="wrong-key", **extra)["error"] == "kind_mismatch"
    assert not context.client.calls


@pytest.mark.parametrize("failure", ["/who", "/whoami"])
def test_enrollment_survives_metadata_failure(context, failure):
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path == failure:
            raise NoSession()
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    joined = join(context)
    assert joined["ok"] and joined["data"]["resume"]["handle"] == "123456789abc"
    assert run(context, "read", **{"as": joined["data"]["as"]}, target="e-1")["ok"]


def test_slow_enrollment_does_not_block_existing_alias(context):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    join(context)
    entered, release = Event(), Event()
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path == "/join":
            entered.set()
            assert release.wait(MUST_HAPPEN)
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(join, context)
        try:
            assert entered.wait(MUST_HAPPEN)
            read = pool.submit(run, context, "read", **{"as": "codex-builder", "target": "e-1"})
            assert read.result(timeout=1)["ok"]
        finally:
            release.set()
        assert slow.result(timeout=5)["ok"]


def test_malformed_rotation_handle_and_unexpected_footer_error(context, monkeypatch):
    from agent_board import mcp_tools
    from agent_board.errors import SessionReplaced

    join(context)
    def rotated(*args, **kwargs):
        raise SessionReplaced(reason="rotated", handle="bad!")

    context.client.request = rotated
    result = run(context, "join", mode="resume", name="codex-builder", handle="123456789abc", kind="codex", op_key="resume-1")
    assert result["error"] == "session_lost"

    def bad_encoding(*args):
        raise AttributeError("private diagnostic")

    monkeypatch.setattr(mcp_tools, "_bounded", bad_encoding)
    result = run(context, "status")
    assert result["error"] == "internal" and "private diagnostic" not in str(result)


@pytest.mark.parametrize("given", [None, "", "short", "a" * 49, "invalid key", "invalid:key", 1234])
def test_invalid_supplied_key_never_reaches_server(context, given):
    result = run(context, "join", mode="new", channel="demo", role="builder", kind="codex", op_key=given)
    assert result["error"] == "invalid_input"
    assert not context.client.calls


def test_per_connection_namespace_and_generated_write_keys(context):
    other = ToolContext(Fake(), "/project", "/project", "/project/.git", "codex")
    for ctx in (context, other):
        join(ctx)
        actor = {"as": "codex-builder"}
        for op, kwargs in (("post", {"task": "T1", "text": "Hi"}),
                           ("ask", {"task": "T1", "text": "Hi", "target": "helper"}),
                           ("join", {"mode": "helper", "channel": "demo", "kind": "codex", "role": "builder"})):
            assert run(ctx, op, **actor, **kwargs)["ok"]
        assert run(ctx, "join", mode="resume", **{"name": "codex-builder", "handle": "123456789abc", "kind": "codex"})["ok"]
        assert run(ctx, "join", mode="new", channel="demo", role="builder", kind="codex")["ok"]
        keys = [call[-1] for call in ctx.client.calls if call[1] == "POST"]
        assert keys[0] == ctx.connection_id + ":join-key1"
        assert all(re.fullmatch(re.escape(ctx.connection_id) + r":[a-f0-9]{32}", key) for key in keys[1:])
        assert len(set(keys)) == len(keys)
    assert context.connection_id != other.connection_id

def test_longest_public_key_fits_the_wire_limit(context):
    ctx = ToolContext(context.client, "/project", "/project", "/project/.git", "codex", "c-123456789abc")
    assert run(ctx, "join", mode="new", channel="demo", role="builder", kind="codex", op_key="a" * 48)["ok"]
    wire_key = ctx.client.calls[0][-1]
    assert wire_key == "c-123456789abc:" + "a" * 48
    assert len(wire_key) <= 64



_SHA = "a" * 40
_TASK_READ = "Read the task with board_handoff T1 and board_read T1"
_CLAIM = ("If this task is assigned to you, claim T1 with the board CLI before working and do the work; "
          "if you coordinate it, route it to a builder. Then board_ack {event}.")


def _request(event, kind, data, task="T1", subject="T1"):
    return {"id": event, "type": kind, "task_id": task, "subject": subject, "author": "lead", "data": data}


# Request payloads match what the store writes for each pickup-able type.
@pytest.mark.parametrize(("request_event", "expected"), [
    (_request("e-5", "question.ask", {"question_id": "Q-3", "target": "codex-builder", "question": "Which file?"}),
     "The question text is in board_text for e-5. Answer it with board_answer question Q-3, then board_ack e-5."),
    (_request("e-6", "review.request", {"commit": _SHA}),
     "This review request has no text of its own. Review the commit in data.receipt.data.commit. "
     f"{_TASK_READ}, record your verdict with board_review task T1 cause e-6, then board_ack e-6."),
    (_request("e-7", "task.create", {"text": "Build the thing", "owned_files": [], "builder": "codex-builder",
                                     "reviewer": None, "team": "codex", "group": None, "brief_path": None}),
     "The brief is in board_text for e-7. " + _CLAIM.format(event="e-7")),
    (_request("e-8", "task.assign", {"builder": "codex-builder", "reviewer": "grok", "team": "codex"}),
     f"This assignment has no text of its own. {_TASK_READ}. " + _CLAIM.format(event="e-8")),
    (_request("e-9", "task.move", {"team": "codex", "requested_builder": None, "requested_reviewer": None}),
     f"This assignment has no text of its own. {_TASK_READ}. " + _CLAIM.format(event="e-9")),
    (_request("e-10", "task.promoted", {}),
     f"This assignment has no text of its own. {_TASK_READ}. " + _CLAIM.format(event="e-10")),
    (_request("e-11", "decision.answer", {"decision_id": "D-2", "answer": "Use option A", "source": "owner"}),
     "The answer recorded on the decision is in board_text for e-11. "
     "Read the task with board_handoff T1, carry out the decision, "
     "then board_ack e-11."),
    (_request("e-12", "doc.review.request", {"version": 2, "reviewer": "codex-builder"}, task=None,
              subject="Design notes"),
     "This document review request has no text of its own. Follow your board skill for document reviews, "
     "then board_ack e-12."),
    (_request("e-14", "task.create", {"text": "", "owned_files": [], "builder": "codex-builder",
                                      "reviewer": None, "team": "codex", "group": None, "brief_path": "brief.md"}),
     f"This assignment has no text of its own. {_TASK_READ}. " + _CLAIM.format(event="e-14")),
    (_request("e-15", "decision.answer", {"decision_id": "D-2", "source": "owner"}),
     f"This request has no text of its own. {_TASK_READ}, then board_ack e-15."),
    (_request("e-16", "question.ask", {"question_id": "bad", "question": "Which file?"}), None),
    (_request("e-17", "post", {"text": "hello"}), None),
    # A textless question falls back to the task template; its task id must still be validated.
    (_request("e-18", "question.ask", {"question_id": "Q-3", "target": "codex-builder"},
              task="T1; drop it", subject="T1; drop it"), None),
    (_request("e-19", "question.ask", {"question_id": "Q-3", "target": "codex-builder"}, task=None, subject=None),
     None),
    (_request("bogus", "task.assign", {}), None),
    (_request("e-13", "review.request", {"commit": _SHA}, task="not-a-task"), None),
])
def test_pickup_names_the_follow_up_without_repeating_the_request_text(context, request_event, expected):
    join(context)
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path.endswith("/pickup"):
            receipt = {"id": "e-99", "type": "pickup", "task_id": request_event["task_id"], "author": session.name,
                       "data": {"request": request_event["id"], "commit": request_event["data"].get("commit")}}
            return {"receipt": receipt, "request": request_event}
        return original(session, method, path, fields, op_key=op_key)

    context.client.request = request
    result = run(context, "pickup", **{"as": "codex-builder"}, event="e-5")
    assert result["ok"] and result.get("next") == expected
    if expected is not None:
        assert "board_read e-" not in expected
        for value in (*request_event["data"].values(), request_event["subject"]):
            if isinstance(value, str) and " " in value:
                assert value not in expected


def test_join_and_resume_say_how_to_stay_reachable(context):
    joined = join(context)
    assert joined["next"] == reachability.note("codex", "codex-builder", tools=True)
    assert "next" not in joined["data"]
    resumed = run(context, "join", mode="resume", kind="codex", name="codex-builder", handle="123456789abc", op_key="resume-key1")
    assert resumed["next"] == joined["next"]
    assert [path for _, _, path, _, _ in context.client.calls if path == "/wake"] == ["/wake"]  # A new agent has no wake yet.


@pytest.mark.parametrize("fails", [False, True])
def test_a_resume_with_wake_on_does_not_ask_for_the_setup_again(context, fails):
    join(context)
    original = context.client.request

    def request(session, method, path, fields, *, op_key=None):
        if path != "/wake":
            return original(session, method, path, fields, op_key=op_key)
        if fails:
            raise NoSession()
        return {"agent": session.name, "wake": "verified", "thread": "…ab12", "handshake": "sent", "parent_route": None,
                "binding_state": "ready"}

    context.client.request = request
    resumed = run(context, "join", mode="resume", kind="codex", name="codex-builder", handle="123456789abc", op_key="resume-key1")
    assert resumed["ok"]
    # Without an answer the reply says only what always holds.
    assert resumed["next"].startswith("You cannot be reached once your turn ends unless wake is on" if fails else "Wake is on")


@pytest.mark.parametrize("mode", ["helper", "resume"])
def test_a_helper_is_not_told_how_to_stay_reachable(context, mode):
    join(context)
    answer = context.client.request

    def as_helper(session, method, path, fields, **options):
        reply = answer(session, method, path, fields, **options)
        return reply | {"joined_by": "codex-lead"} if path == "/whoami" else reply

    context.client.request = as_helper
    args = ({"as": "codex-builder", "role": "helper", "channel": "demo"} if mode == "helper"
            else {"name": "codex-builder", "handle": "123456789abc"})

    result = run(context, "join", mode=mode, kind="codex", op_key="helper-key1", **args)

    assert result["ok"], result
    assert "next" not in result
