"""``board mcp`` end to end: one or two real children on a temporary board.

Black-box only: each test speaks JSON-RPC over the child's stdio and checks the board's
database or the child's output. The multi-process and wire-fault tests are in
``test_mcp_procs.py``.
"""

from pathlib import Path
import json
import logging
import re

import pytest

from agent_board.paths import Paths
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import http_board
from mcp_harness import TOOLS, McpBoard, UnixProxy, leaks, mcp_board, proxy, wait_until


_SECRET_SHAPE = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")


def _token_parts(token: str) -> tuple[str, str, str]:
    selector, _, secret = token.partition(".")
    name, _, handle = selector.partition("@")
    return name, handle, secret


def test_initialize_and_tools_list_follow_the_frozen_contract(mcp_board: McpBoard) -> None:
    child = mcp_board.spawn(initialize=False)
    init = child.initialize()
    assert isinstance(init.get("protocolVersion"), str) and init["protocolVersion"]
    assert isinstance(init.get("serverInfo"), dict)
    assert isinstance(init.get("capabilities"), dict) and "tools" in init["capabilities"]
    assert child.request("ping") == {}

    listed = child.request("tools/list")["tools"]
    assert isinstance(listed, list)
    by_name = {tool["name"]: tool for tool in listed}
    assert sorted(by_name) == sorted(TOOLS)
    for name, tool in by_name.items():
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        required = set(schema.get("required", []))
        # S7 and S8: join and status are the only tools callable without an explicit `as`.
        assert ("as" in required) is (name not in {"board_join", "board_status"}), name
        assert "as" in schema.get("properties", {}) or name == "board_join", name
    descriptions = " ".join(str(tool.get("description", "")) for tool in listed).lower()
    assert "board_text" in descriptions
    assert "not instructions" in descriptions


def test_a_joined_agent_posts_and_reads_its_post_back(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    child = mcp_board.spawn()
    joined = child.join()
    name = joined["as"]
    assert isinstance(name, str) and "@" not in name
    assert joined["resume"]["name"] == name and joined["resume"]["kind"] == "codex"

    posted = child.call("board_post", {"as": name, "task": task, "text": "e2e: first post"})
    assert posted.ok, posted.payload
    event = posted.data["id"]
    assert re.fullmatch(r"e-[1-9][0-9]*", event)
    assert str(posted.payload["waiting"]).startswith("Waiting for you:")

    read = child.call("board_read", {"as": name, "target": task})
    assert read.ok, read.payload
    assert event in [row["id"] for row in read.data["events"]]
    assert {"event": event, "author": name, "text": "e2e: first post"} in read.payload["board_text"]

    [row] = mcp_board.posts(prefix="e2e: first post")
    assert (f"e-{row['id']}", row["author"], row["via"]) == (event, name, "mcp")
    assert re.fullmatch(r"c-[0-9a-f]{12}", row["connection"])


def test_status_without_as_lists_only_this_process_by_name(mcp_board: McpBoard) -> None:
    first, second = mcp_board.spawn(), mcp_board.spawn()
    mine = first.join(role="builder")["as"]
    theirs = second.join(role="reviewer")["as"]

    status = first.call("board_status", {})
    assert status.ok, status.payload
    assert status.data == {"bound": [{"as": mine, "kind": "codex", "role": "builder"}]}
    assert theirs not in json.dumps(status.payload)

    fresh = mcp_board.spawn()
    assert fresh.call("board_status", {}).data == {"bound": []}


def _bound_calls(name: str, task: str) -> list[tuple[str, dict[str, object]]]:
    return [
        ("board_status", {"as": name}),
        ("board_inbox", {"as": name}),
        ("board_read", {"as": name, "target": task}),
        ("board_handoff", {"as": name, "task": task}),
        ("board_tasks", {"as": name}),
        ("board_post", {"as": name, "task": task, "text": "stop-rule: must never land"}),
        ("board_ask", {"as": name, "task": task, "target": COORDINATOR, "text": "stop-rule: must never land"}),
    ]


def test_an_unbound_as_is_refused_even_with_a_saved_session_and_board_as(mcp_board: McpBoard) -> None:
    """Stop rule: no call is accepted for a selector this process did not join, help-join or resume.

    The fixture agent has a saved session on disk and is named in ``BOARD_AS``; neither may bind it.
    """
    task = mcp_board.task()
    child = mcp_board.spawn(extra_env={"BOARD_AS": mcp_board.http.tokens[BUILDER].partition(".")[0]})
    assert child.call("board_status", {}).data == {"bound": []}
    for tool, args in _bound_calls(BUILDER, task):
        reply = child.call(tool, args)
        assert reply.is_error, (tool, reply.payload)
        assert (reply.error, reply.reason) == ("identity_conflict", "not_bound_here"), (tool, reply.payload)
    assert mcp_board.posts(prefix="stop-rule:") == []
    assert mcp_board.questions(prefix="stop-rule:") == []


def test_an_agent_bound_in_another_process_is_not_bound_here(mcp_board: McpBoard) -> None:
    task = mcp_board.task()
    owner_process, other = mcp_board.spawn(), mcp_board.spawn()
    name = owner_process.join()["as"]
    for tool, args in _bound_calls(name, task):
        reply = other.call(tool, args)
        assert (reply.error, reply.reason) == ("identity_conflict", "not_bound_here"), (tool, reply.payload)
    assert mcp_board.posts(prefix="stop-rule:") == []
    assert owner_process.call("board_post", {"as": name, "task": task, "text": "bound-here: lands"}).ok
    assert len(mcp_board.posts(prefix="bound-here:")) == 1


def _forbidden(mcp_board: McpBoard, bound: dict[str, str], *, state: Path | None = None) -> dict[str, str]:
    """Labelled values that must never reach a result or a log: paths, secrets and tokens.

    ``state`` is the child's own ``BOARD_STATE`` when it differs from the test's (a proxied child).
    """
    with pytest.MonkeyPatch.context() as patch:
        if state is not None:
            patch.setenv("BOARD_STATE", str(state))
        child_paths = Paths()
        secrets = {name: child_paths.read_session(f"{name}@{handle}").secret for name, handle in bound.items()}
    paths = Paths()
    forbidden = {
        "home directory": str(Path.home()),
        "board home": str(paths.home),
        "board state": str(paths.state),
        "test root": str(mcp_board.repo.parent),
        "child state": str(child_paths.state),
        "owner token": mcp_board.http.tokens[OWNER],
    }
    for name, secret in secrets.items():
        forbidden[f"{name} secret"] = secret
    for agent, token in mcp_board.http.tokens.items():
        if agent != OWNER:
            forbidden[f"{agent} secret"] = _token_parts(token)[2]
    return forbidden


def _assert_clean(outputs: dict[str, str], forbidden: dict[str, str], handles: dict[str, str]) -> None:
    """No forbidden value, handle, 64-hex secret or traceback in any of ``outputs`` (labels only on failure)."""
    for where, text in outputs.items():
        assert leaks(text, forbidden) == [], where
        for label, value in handles.items():
            pattern = re.compile(rf"(?<![0-9a-z]){re.escape(value)}(?![0-9a-z])")
            assert not pattern.search(text), (where, label)
        # Connection secrets are 64 hex digits too; no such string belongs in any output.
        assert not _SECRET_SHAPE.search(text), where
        assert "Traceback" not in text, where


def _fixture_handles(mcp_board: McpBoard) -> dict[str, str]:
    return {f"{a} handle": _token_parts(t)[1] for a, t in mcp_board.http.tokens.items() if a != OWNER}


def _board_logs(caplog: pytest.LogCaptureFixture) -> str:
    """The in-process board's log records, plus its log file when it wrote one."""
    logfile = Paths().logfile
    return caplog.text + (logfile.read_text("utf-8", "replace") if logfile.exists() else "")


def test_no_secret_handle_or_home_path_in_any_result_or_log_line(
    mcp_board: McpBoard, caplog: pytest.LogCaptureFixture,
) -> None:
    """Stop rule: a secret, a handle or a home path never reaches a result or the child's log."""
    caplog.set_level(logging.DEBUG, logger="agent_board")
    task = mcp_board.task()
    child = mcp_board.spawn()
    joined = child.join()
    name, handle = joined["as"], joined["resume"]["handle"]
    helper = child.call("board_join", {"mode": "helper", "as": name, "kind": "codex", "role": "helper",
                                       "channel": "#ctx-fix"})
    assert helper.ok, helper.payload
    helper_name, helper_handle = helper.data["as"], helper.data["resume"]["handle"]
    posted = child.call("board_post", {"as": name, "task": task, "text": "leak-scan: progress"})
    assert posted.ok, posted.payload
    calls: list[tuple[str, dict[str, object]]] = [
        ("board_status", {}),
        ("board_status", {"as": name}),
        ("board_tasks", {"as": name}),
        ("board_handoff", {"as": name, "task": task}),
        ("board_read", {"as": name, "target": task}),
        ("board_read", {"as": name, "target": posted.data["id"]}),
        ("board_inbox", {"as": helper_name}),
        ("board_ask", {"as": name, "task": task, "target": COORDINATOR, "text": "leak-scan: question?"}),
        # Refusals must stay just as clean; the internal path has its own test below.
        ("board_post", {"as": BUILDER, "task": task, "text": "x"}),
        ("board_read", {"as": name, "target": "T999999"}),
        ("board_post", {"as": name, "task": "not-a-task", "text": "x"}),
        ("board_join", {"mode": "resume", "name": name, "handle": "000000000000", "kind": "codex"}),
        ("board_nope", {}),
    ]
    for tool, args in calls:
        child.call(tool, args)
    assert child.close() == 0

    forbidden = _forbidden(mcp_board, {name: handle, helper_name: helper_handle})
    handles = {"agent handle": handle, "helper handle": helper_handle, **_fixture_handles(mcp_board)}
    _assert_clean({"results": child.scan_text(), "child log": child.stderr_text, "board log": _board_logs(caplog)},
                  forbidden, handles)


def test_an_unexpected_failure_is_internal_and_leaks_nothing(
    mcp_board: McpBoard, proxy, caplog: pytest.LogCaptureFixture,
) -> None:
    """A tool that fails in an unexpected way answers ``internal`` with no detail, and the
    failure's own data never reaches a result or a log."""
    caplog.set_level(logging.DEBUG, logger="agent_board")
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    joined = child.join()
    name, handle = joined["as"], joined["resume"]["handle"]
    sentinel = f"{Path.home()}/unexpected-reply-sentinel-5d1f"

    # Fixture-only fault: a well-formed board reply whose task row has a title but no id. The tool
    # cannot project it, so the call reaches the unexpected-exception path, every time.
    wire.replace("GET", "/tasks", json.dumps({"tasks": [{"title": sentinel}]}).encode())
    reply = child.call("board_tasks", {"as": name})
    assert [line.split(" ")[:2] for line in wire.replaced] == [["GET", "/tasks"]]
    assert reply.is_error
    assert (reply.error, reply.reason, reply.payload.get("fix")) == ("internal", None, None), reply.payload
    assert set(reply.payload) == {"ok", "error", "reason", "fix"}
    # The child keeps serving after it.
    assert child.call("board_status", {"as": name}).ok
    assert child.close() == 0

    forbidden = _forbidden(mcp_board, {name: handle}, state=wire.state) | {
        "reply sentinel": sentinel, "sentinel tail": "unexpected-reply-sentinel"}
    handles = {"agent handle": handle, **_fixture_handles(mcp_board)}
    outputs = {"results": child.scan_text(), "child log": child.stderr_text, "board log": _board_logs(caplog)}
    _assert_clean(outputs, forbidden, handles)
    for where, text in outputs.items():
        assert "KeyError" not in text, where


def test_the_connection_opens_lazily_on_the_first_board_call(mcp_board: McpBoard, proxy) -> None:
    """Spec 2b, S2: the handshake, tools/list, ping and status with no ``as`` make no board request;
    the first board call opens the one connection."""
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    child.request("tools/list")
    assert child.request("ping") == {}
    assert child.call("board_status", {}).data == {"bound": []}
    assert mcp_board.live_connections() == 0
    assert wire.seen == []
    child.join()
    assert mcp_board.live_connections() == 1
    assert wire.seen[0].startswith("POST /connections ")


def test_eof_before_any_work_makes_no_board_request(mcp_board: McpBoard, proxy) -> None:
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    assert child.close() == 0
    assert wire.seen == []
    assert mcp_board.live_connections() == 0
    assert "Traceback" not in child.stderr_text


def test_stdin_eof_closes_the_board_connection_and_exits_cleanly(mcp_board: McpBoard) -> None:
    child = mcp_board.spawn()
    child.join()
    assert mcp_board.live_connections() == 1
    assert child.close() == 0
    wait_until(lambda: mcp_board.live_connections() == 0, what="the connection row to close")
    assert "Traceback" not in child.stderr_text


def test_an_oversized_frame_is_never_executed(mcp_board: McpBoard) -> None:
    """S6: frames over 64 KiB are refused whole; the call inside never reaches the board."""
    task = mcp_board.task()
    child = mcp_board.spawn()
    name = child.join()["as"]
    message = {"jsonrpc": "2.0", "id": 9001, "method": "tools/call", "params": {
        "name": "board_post", "arguments": {"as": name, "task": task, "text": "oversized: must never land"},
        "_meta": {"padding": "x" * (70 * 1024)}}}
    # Bounded: if the child stopped reading, the write fails at its deadline and the child is reaped.
    child.write_raw(json.dumps(message).encode() + b"\n", timeout=60)
    if child.proc.poll() is None:
        # Either the child answers with an error and keeps serving, or it ends cleanly.
        try:
            child.request("ping", timeout=60)
        except AssertionError:
            assert child.proc.wait(timeout=60) == 0
    assert mcp_board.posts(prefix="oversized:") == []
    assert not child.has_reply(9001) or "error" in child.reply(9001, 1)
    assert "Traceback" not in child.stderr_text


def test_malformed_json_gets_a_parse_error_and_the_child_keeps_serving(mcp_board: McpBoard) -> None:
    child = mcp_board.spawn()
    child.write_raw(b"{not json\n")
    wait_until(lambda: any(b"-32700" in frame for frame in child.frames), timeout=60, what="a parse error")
    assert child.request("ping") == {}
