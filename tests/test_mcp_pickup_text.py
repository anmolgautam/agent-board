"""A woken chat sees a picked-up request's text over the real stdio server and board."""

from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_board import mcp_stdio
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.mcp_tools import tool_descriptors
from agent_board.paths import Paths
from agent_board.store import Store
from conftest import COORDINATOR
from helpers_server import CHANNEL, http_board as http_board

_QUESTION = "Which colour is the lab marker? Reply with the word on the card."


@pytest.fixture
def woken(http_board):
    actor = "woken-reader"
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        window = store.join(actor, "codex", channels=[CHANNEL])
        task = store.create_task(COORDINATOR, CHANNEL, "Fixture task", team="claude")
        asked = store.ask(COORDINATOR, task.task_id, actor, _QUESTION)
        client = StdioClient(Paths())
        ctx = ToolContext(client, str(http_board.repo), str(http_board.repo), None, "codex")
        ctx.bindings[actor] = Binding(window, "codex", "builder", (CHANNEL,), None)
        try:
            yield ctx, actor, asked, window, http_board
        finally:
            client.close()


def _serve(ctx, *calls):
    frames = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}]
    frames += [{"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": name, "arguments": args}}
               for n, (name, args) in enumerate(calls, start=1)]
    output = BytesIO()
    mcp_stdio.serve_stdio(BytesIO(b"".join(json.dumps(f).encode() + b"\n" for f in frames)), output,
                          open_connection=lambda: ctx, close_connection=lambda _: None)
    replies = {item["id"]: item["result"] for item in map(json.loads, output.getvalue().splitlines())}
    return [replies[n] for n in range(1, len(calls) + 1)]


def _flow(woken):
    ctx, actor, asked, _, _ = woken
    return _serve(ctx, ("board_pending", {"as": actor}), ("board_pickup", {"as": actor, "event": asked.id}))


def test_pickup_content_shows_the_question_text_with_the_request_and_next_step(woken):
    _, _, asked, _, _ = woken
    _, pickup = _flow(woken)
    shown = pickup["content"][0]["text"]
    assert _QUESTION in shown
    value = json.loads(shown)
    assert value["ok"] and value["data"]["request"]["id"] == asked.id
    question = value["data"]["request"]["data"]["question_id"]
    assert {"event": asked.id, "author": COORDINATOR, "text": _QUESTION} in value["board_text"]
    hint = value["next"]
    assert f"board_text for {asked.id}" in hint
    assert f"board_answer question {question}" in hint and f"board_ack {asked.id}" in hint
    assert _QUESTION not in hint


def test_every_result_repeats_its_content_in_structured_content(woken):
    for result in _flow(woken):
        assert result["structuredContent"] == json.loads(result["content"][0]["text"])
        assert result["structuredContent"]["ok"] is True


def test_pending_result_points_to_pickup_or_read_for_the_text(woken):
    _, _, asked, _, _ = woken
    pending, _ = _flow(woken)
    value = pending["structuredContent"]
    assert [entry["id"] for entry in value["data"]["entries"]] == [asked.id]
    assert _QUESTION not in json.dumps(pending)
    assert "board_pickup" in value["next"] and "board_read" in value["next"]


def test_new_text_carries_no_secret_handle_or_local_path(woken):
    _, _, _, window, board = woken
    texts = [result["structuredContent"]["next"] for result in _flow(woken)]
    texts += [tool["description"] for tool in tool_descriptors()]
    for private in (window.secret, window.handle, str(board.repo), str(Path.home())):
        assert all(private not in text for text in texts)


def test_real_board_mcp_process_shows_the_question_text_after_pending(http_board):
    source = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(source), "CODEX_THREAD_ID": "test-window"}
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; from agent_board.cli import main; sys.argv = ['board', 'mcp']; main()"],
        cwd=http_board.repo, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as process:
        assert process.stdin is not None and process.stdout is not None

        def call(request_id, method, params):
            frame = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            process.stdin.write(json.dumps(frame).encode() + b"\n")
            process.stdin.flush()
            return json.loads(process.stdout.readline())["result"]

        try:
            call(0, "initialize", {"protocolVersion": "2025-11-25"})
            joined = call(1, "tools/call", {"name": "board_join", "arguments": {
                "mode": "new", "kind": "codex", "role": "builder", "channel": CHANNEL, "op_key": "join-key1"}})
            actor = joined["structuredContent"]["data"]["as"]
            with closing(Store(http_board.database, clock=http_board.clock)) as store:
                task = store.create_task(COORDINATOR, CHANNEL, "Fixture task", team="claude")
                asked = store.ask(COORDINATOR, task.task_id, actor, _QUESTION)
            pending = call(2, "tools/call", {"name": "board_pending", "arguments": {"as": actor}})
            assert [row["id"] for row in pending["structuredContent"]["data"]["entries"]] == [asked.id]
            pickup = call(3, "tools/call", {"name": "board_pickup", "arguments": {"as": actor, "event": asked.id}})
        finally:
            process.stdin.close()
            process.wait(timeout=10)
    shown = pickup["content"][0]["text"]
    assert _QUESTION in shown and f"board_text for {asked.id}" in shown
    assert pickup["structuredContent"] == json.loads(shown)
