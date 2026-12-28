"""``board_review``: a verdict through MCP, its replay key, and the check for a builder in the same process.

Most tests run the tool in this process over a real board connection. The last section
drives real ``board mcp`` children over stdio.
"""

from contextlib import closing
import json
from pathlib import Path

import pytest

from agent_board import mcp_tools
from agent_board.errors import NoSession, why_line
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_identity import Session
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board as http_board
from mcp_harness import leaks, mcp_board as mcp_board, proxy as proxy

TEXT = "Read the diff and ran the tests"
KINDS = {BUILDER: "codex", REPLACEMENT: "codex", REVIEWER: "claude", OBSERVER: "claude"}


class Desk:
    """One MCP process's tool context on a real board, with a task whose builder can ask for review."""

    def __init__(self, http):
        self.http = http
        self.task, self.claim = http.start()
        self.client = StdioClient(Paths())
        self.ctx = ToolContext(self.client, str(http.repo), str(http.repo), "", None,
                               connection_id=self.client.connection_id)
        self.calls = []
        send = self.client.request

        def request(session, method, path, fields, *, op_key=None):
            self.calls.append((method, path, dict(fields), op_key))
            return send(session, method, path, fields, op_key=op_key)

        self.client.request = request

    def bind(self, *names):
        """Leave the binding that a board_join on this process leaves."""
        for name in names:
            selector, _, secret = self.http.tokens[name].partition(".")
            agent, _, handle = selector.partition("@")
            self.ctx.bindings[name] = Binding(Session(agent, handle, secret), KINDS[name], None, (CHANNEL,), "claude")

    def request(self, message="Work"):
        """Ask for review through the CLI path and return the request."""
        commit = self.http.make_commit(message)
        return self.http.ok("POST", f"/tasks/{self.task}/review/request", as_agent=BUILDER,
                            body={"claim_id": self.claim, "commit": commit})

    def call(self, tool, **args):
        return json.loads(mcp_tools.call_tool(self.ctx, tool, args)["content"][0]["text"])

    def review(self, request, *, author=REVIEWER, **changes):
        return self.call("board_review", **{
            "as": author, "task": self.task, "cause": request["id"], "commit": request["data"]["commit"],
            "result": "pass", "text": TEXT, **changes})

    def verdicts_sent(self):
        return [call for call in self.calls if call[1].endswith("/review/verdict")]

    def verdicts(self):
        with closing(Store(self.http.database, clock=self.http.clock)) as store:
            return [(f"e-{row['request_id']}", row["result"])
                    for row in store._db.execute("SELECT request_id, result FROM verdicts ORDER BY event_id")]

    def sql(self, statement, *values):
        with closing(Store(self.http.database, clock=self.http.clock)) as store, store._write():
            store._db.execute(statement, values)

    def held_by(self, agent):
        self.sql("INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)",
                 int(self.task[1:]), agent)


@pytest.fixture
def desk(http_board):
    made = Desk(http_board)
    try:
        yield made
    finally:
        made.client.close()


def _refused(reply, code, reason=None, why=None):
    assert (reply["ok"], reply["error"], reply["reason"]) == (False, code, reason), reply
    if why is not None:
        assert reply["fix"] == why_line(code, why)


# The call and its reply.

def test_the_schema_takes_only_a_full_commit_id_and_a_known_result():
    (tool,) = [item for item in mcp_tools.tool_descriptors() if item["name"] == "board_review"]
    schema = tool["inputSchema"]
    assert schema["required"] == ["as", "task", "cause", "commit", "result", "text"]
    assert set(schema["properties"]) == set(schema["required"])
    assert schema["properties"]["result"]["enum"] == ["pass", "findings"]
    assert schema["properties"]["commit"]["pattern"] == "^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$"
    (pickup,) = [item for item in mcp_tools.tool_descriptors() if item["name"] == "board_pickup"]
    assert pickup["inputSchema"]["properties"]["commit"]["pattern"] == "^[0-9a-fA-F]{7,64}$"


@pytest.mark.parametrize("result", ["pass", "findings"])
def test_a_verdict_is_recorded_and_the_reply_names_the_handoff(desk, result):
    desk.bind(REVIEWER)
    request = desk.request()
    reply = desk.review(request, result=result)
    assert reply["ok"], reply
    data = reply["data"]
    assert (data["type"], data["task_id"], data["author"], data["cause"]) == ("verdict", desk.task, REVIEWER, request["id"])
    assert data["data"] == {"commit": request["data"]["commit"], "result": result}
    assert reply["board_text"] == [{"event": data["id"], "author": REVIEWER, "text": TEXT}]
    assert reply["waiting"].startswith("Waiting for you:")
    assert f"board_handoff {desk.task}" in reply["next"]
    assert desk.verdicts() == [(request["id"], result)]
    ((method, path, fields, op_key),) = desk.verdicts_sent()
    assert (method, path, op_key) == ("POST", f"/tasks/{desk.task}/review/verdict", None)
    assert fields == {"commit": request["data"]["commit"], "result": result, "text": TEXT, "cause": request["id"]}


def test_a_review_request_pickup_names_the_verdict_tool_and_its_cause(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    step = desk.call("board_pickup", **{"as": REVIEWER, "event": request["id"]})["next"]
    assert f"board_review task {desk.task} cause {request['id']}" in step
    assert step.index("board_review") < step.index(f"board_ack {request['id']}")


@pytest.mark.parametrize(("change", "why"), [
    ({"commit": "a" * 7}, "commit_full_id_required"),
    ({"commit": "a" * 39}, "commit_full_id_required"),
    ({"commit": "a" * 41}, "commit_full_id_required"),
    ({"commit": "g" * 40}, "commit_full_id_required"),
    ({"commit": "a" * 40 + "\n"}, "commit_full_id_required"),
    ({"commit": None}, "commit_full_id_required"),
    ({"result": "approve"}, "bad_verdict"),
    ({"result": ["pass"]}, "bad_verdict"),
    ({"task": "42"}, None),
    ({"cause": "review"}, None),
    ({"cause": f"e-{2**63}"}, None),
    ({"text": ""}, None),
    ({"text": 7}, None),
    ({"op_key": "write-key1"}, None),
    ({"claim_id": "c-1"}, None),
])
def test_a_malformed_call_is_refused_before_the_board_is_asked(desk, change, why):
    desk.bind(REVIEWER)
    request = desk.request()
    _refused(desk.review(request, **change), "invalid_input", why=why)
    assert desk.calls == []


@pytest.mark.parametrize("missing", ["as", "task", "cause", "commit", "result", "text"])
def test_every_input_is_required(desk, missing):
    desk.bind(REVIEWER)
    request = desk.request()
    args = {"as": REVIEWER, "task": desk.task, "cause": request["id"], "commit": request["data"]["commit"],
            "result": "pass", "text": TEXT}
    del args[missing]
    assert desk.call("board_review", **args)["error"] == "invalid_input"
    assert desk.calls == []


# Every refusal the server can give keeps its code, reason and fixed text.

def test_an_agent_that_is_not_bound_here_is_refused(desk):
    _refused(desk.review(desk.request()), "identity_conflict", "not_bound_here")
    assert desk.calls == []


@pytest.mark.parametrize("case", ["not-assigned", "same_builder", "reviewer_kind", "builder_helper"])
def test_an_ineligible_reviewer_is_refused_by_the_board(desk, case):
    author = {"not-assigned": OBSERVER, "reviewer_kind": REPLACEMENT}.get(case, REVIEWER)
    desk.bind(author)
    request = desk.request()
    if case == "same_builder":
        desk.held_by(REVIEWER)
    elif case == "reviewer_kind":
        desk.sql("UPDATE tasks SET reviewer=?", REPLACEMENT)
    elif case == "builder_helper":
        desk.sql("UPDATE agents SET joined_by=? WHERE name=?", BUILDER, REVIEWER)
    reply = desk.review(request, author=author)
    known = {"same_builder", "builder_helper"} & {case}
    _refused(reply, "not_allowed", None if case == "not-assigned" else case, why=next(iter(known), None))
    assert len(desk.verdicts_sent()) == 1 and desk.verdicts() == []


def test_an_earlier_holder_on_this_connection_is_refused_by_the_board(desk):
    """The tool looks only for the current builder; the server sees every holder that wrote here."""
    desk.held_by(REPLACEMENT)
    desk.bind(REVIEWER, REPLACEMENT)
    request = desk.request()
    assert desk.call("board_post", **{"as": REPLACEMENT, "task": desk.task, "text": "Handing over"})["ok"]
    _refused(desk.review(request), "not_allowed", "shared_connection", "shared_connection")
    assert len(desk.verdicts_sent()) == 1 and desk.verdicts() == []


def test_a_wrong_commit_and_a_cause_that_is_no_request_are_stale(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    _refused(desk.review(request, commit=desk.http.make_commit("Other")), "stale_verdict")
    _refused(desk.review(request, cause="e-1"), "stale_verdict")
    assert desk.verdicts() == []


def test_text_limits_an_unknown_task_and_a_cancelled_task_keep_their_codes(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    assert desk.review(request, text="x" * (16 * 1024 + 1))["error"] == "too_large"
    assert desk.review(request, task="T999")["error"] == "not_found"
    desk.http.ok("POST", f"/tasks/{desk.task}/cancel", as_agent=COORDINATOR, body={"reason": "No longer needed"})
    assert desk.review(request)["error"] == "invalid_transition"
    assert desk.verdicts() == []


# The cause is the only replay key.

def test_a_repeat_returns_the_recorded_verdict_and_reworded_text_is_refused(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    first = desk.review(request)
    again = desk.review(request)
    assert again["ok"] and again["data"] == first["data"]
    _refused(desk.review(request, text="Said another way"), "cause_reused", why="verdict_recorded")
    _refused(desk.review(request, result="findings"), "cause_reused", why="verdict_recorded")
    assert desk.verdicts() == [(request["id"], "pass")]


def test_a_repeat_is_replayed_after_the_builder_joined_this_process(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    first = desk.review(request)
    desk.bind(BUILDER)
    again = desk.review(request)
    assert again["ok"] and again["data"] == first["data"]


def test_an_older_cause_is_sent_with_both_agents_bound_and_never_recorded_anew(desk):
    desk.bind(REVIEWER)
    answered = desk.request("First")
    first = desk.review(answered, result="findings")
    skipped = desk.request("Second")
    current = desk.request("Third")
    desk.bind(BUILDER)

    again = desk.review(answered, result="findings")
    assert again["ok"] and again["data"] == first["data"]
    assert f"board_handoff {desk.task}" in again["next"]
    _refused(desk.review(answered, result="findings", text="Said another way"), "cause_reused", why="verdict_recorded")
    _refused(desk.review(answered, commit=current["data"]["commit"], result="findings"), "stale_verdict",
             why="request_settled")
    _refused(desk.review(skipped), "stale_verdict", why="request_settled")
    assert len(desk.verdicts_sent()) == 5
    _refused(desk.review(current), "not_allowed", "shared_connection", "shared_connection")
    assert len(desk.verdicts_sent()) == 5
    assert desk.verdicts() == [(answered["id"], "findings")]


# A process that also holds the builder may not review the open request.

def _refused_here(desk, request):
    _refused(desk.review(request), "not_allowed", "shared_connection", "shared_connection")
    assert desk.verdicts_sent() == [] and desk.verdicts() == []


def test_a_process_that_holds_the_builder_does_not_send_the_verdict(desk):
    """The builder wrote nothing here, so the server alone could not tell."""
    desk.bind(REVIEWER, BUILDER)
    _refused_here(desk, desk.request())


def test_a_post_from_that_process_is_not_recorded_as_separate_when_accepted(desk):
    """The builder wrote only through the CLI, so the board cannot see that the process is shared."""
    desk.bind(REVIEWER, BUILDER)
    request = desk.request()
    _refused_here(desk, request)
    assert desk.call("board_post", **{"as": REVIEWER, "task": desk.task, "text": TEXT})["ok"]
    accepted = desk.http.ok("POST", f"/tasks/{desk.task}/review/accept", as_agent=COORDINATOR,
                            body={"commit": request["data"]["commit"], "reason": "Reviewed in the thread"})
    assert accepted["data"]["connection_evidence"] == "unknown"


def test_the_builder_is_still_known_after_the_connection_was_reopened(desk):
    desk.bind(REVIEWER, BUILDER)
    request = desk.request()
    post = {"as": BUILDER, "task": desk.task, "text": "Ready"}
    assert desk.call("board_post", **post)["ok"]
    before = desk.client.connection_id()
    desk.sql("DELETE FROM connections")
    reply = desk.call("board_post", **post)
    assert reply["ok"], reply
    assert desk.client.connection_id() != before
    _refused_here(desk, request)


def test_the_builder_is_known_after_a_resume(desk):
    request = desk.request()
    desk.bind(REVIEWER)
    handle = desk.http.tokens[BUILDER].partition(".")[0].partition("@")[2]
    joined = desk.call("board_join", mode="resume", name=BUILDER, handle=handle, kind="codex")
    assert joined["ok"], joined
    _refused_here(desk, request)


def test_another_members_verdict_does_not_open_the_check(desk):
    desk.bind(REVIEWER)
    request = desk.request()
    assert desk.review(request)["ok"]
    desk.calls.clear()
    desk.bind(OBSERVER, BUILDER)
    _refused(desk.review(request, author=OBSERVER), "not_allowed", "shared_connection", "shared_connection")
    assert desk.verdicts_sent() == []


@pytest.mark.parametrize("handoff", [
    NoSession(), {}, {"builder": None, "review_request_id": None}, {"builder": 7, "review_request_id": None, "current_verdict": None},
    {"builder": BUILDER, "review_request_id": 7, "current_verdict": None},
    {"builder": BUILDER, "review_request_id": None, "current_verdict": "e-9"},
])
def test_a_failed_or_unusable_handoff_read_refuses(desk, handoff):
    desk.bind(REVIEWER)
    request = desk.request()
    send = desk.client.request

    def broken(session, method, path, fields, *, op_key=None):
        if path.endswith("/handoff"):
            if isinstance(handoff, NoSession):
                raise handoff
            return handoff
        return send(session, method, path, fields, op_key=op_key)

    desk.client.request = broken
    reply = desk.review(request)
    assert not reply["ok"] and reply["error"] == ("no_session" if isinstance(handoff, NoSession) else "invalid_response")
    assert desk.verdicts_sent() == [] and desk.verdicts() == []


# Real children.

def _resume(child, board, name, handle=None):
    """Resume a fixture agent in this child and return the handle for the next resume."""
    handle = handle or board.http.tokens[name].partition(".")[0].partition("@")[2]
    reply = child.call("board_join", {"mode": "resume", "name": name, "handle": handle, "kind": KINDS[name]})
    assert reply.ok, reply.payload
    return reply.data["resume"]["handle"]


def _asked(board):
    """Start a task and ask for review through the CLI path; return the call that answers it."""
    http = board.http
    task, claim = http.start()
    commit = http.make_commit("Work")
    request = http.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"claim_id": claim, "commit": commit})
    return {"as": REVIEWER, "task": task, "cause": request["id"], "commit": commit, "result": "pass", "text": TEXT}


def _recorded(board):
    with closing(board.db()) as db:
        return db.execute(
            "SELECT id, author, via, connection, json_extract(data,'$.connection_evidence') AS evidence"
            " FROM events WHERE type='verdict' ORDER BY id").fetchall()


def test_a_child_picks_up_reviews_and_repeats_a_request_made_from_the_cli(mcp_board):
    args = _asked(mcp_board)
    child = mcp_board.spawn()
    _resume(child, mcp_board, REVIEWER)
    pending = child.call("board_pending", {"as": REVIEWER})
    assert args["cause"] in [entry["id"] for entry in pending.data["entries"]]
    picked = child.call("board_pickup", {"as": REVIEWER, "event": args["cause"]})
    assert "board_review" in str(picked.payload["next"])
    assert picked.data["receipt"]["data"]["commit"] == args["commit"]

    first = child.call("board_review", args)
    assert first.ok, first.payload
    again = child.call("board_review", args)
    assert again.ok and again.data == first.data
    reworded = child.call("board_review", args | {"text": "Said another way"})
    assert (reworded.error, reworded.reason) == ("cause_reused", None)

    (row,) = _recorded(mcp_board)
    assert (f"e-{row['id']}", row["author"], row["via"], row["evidence"]) == (first.data["id"], REVIEWER, "mcp", "unknown")
    assert child.close() == 0
    private = {"home": str(Path.home()), "state": str(Paths().state), "repository": str(mcp_board.repo),
               "owner token": mcp_board.http.tokens[OWNER]}
    assert leaks(child.scan_text() + child.stderr_text, private) == []


def test_a_child_holding_both_agents_is_refused_and_a_separate_child_is_not(mcp_board):
    args = _asked(mcp_board)
    shared = mcp_board.spawn()
    _resume(shared, mcp_board, BUILDER)
    handle = _resume(shared, mcp_board, REVIEWER)
    assert shared.call("board_post", {"as": BUILDER, "task": args["task"], "text": "Ready"}).ok
    refused = shared.call("board_review", args)
    assert (refused.error, refused.reason) == ("not_allowed", "shared_connection")
    assert _recorded(mcp_board) == []
    # The builder stays in its own process; the reviewer moves to another one.
    second = mcp_board.spawn()
    _resume(second, mcp_board, REVIEWER, handle)
    assert second.call("board_review", args).ok
    assert [row["evidence"] for row in _recorded(mcp_board)] == ["none_shared"]


def test_a_verdict_whose_reply_was_lost_is_recorded_once(mcp_board, proxy):
    args = _asked(mcp_board)
    wire = proxy()
    child = mcp_board.spawn(state=wire.state)
    joined = child.join(kind="claude", role="reviewer")["as"]
    mcp_board.http.ok("POST", f"/tasks/{args['task']}/assign", as_agent=COORDINATOR, body={"reviewer": joined})
    args["as"] = joined
    wire.drop("POST", f"/tasks/{args['task']}/review/verdict")
    child.call("board_review", args)
    assert len(wire.dropped) == 1 and len(_recorded(mcp_board)) == 1
    reply = child.call("board_review", args)
    assert reply.ok, reply.payload
    (row,) = _recorded(mcp_board)
    assert reply.data["id"] == f"e-{row['id']}"
