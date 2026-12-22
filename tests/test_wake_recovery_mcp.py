"""Exercise bounded MCP wake reads through the stdio framing and isolated Unix server."""

from contextlib import closing
from io import BytesIO
import json

import pytest

from agent_board import mcp_stdio, mcp_tools
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.paths import Paths
from agent_board.store import Store
from conftest import COORDINATOR
from helpers_server import CHANNEL, http_board as http_board


@pytest.fixture
def wake_client(http_board):
    actor = "wake-stdio-reader"
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        window = store.join(actor, "codex", channels=[CHANNEL])
        ids = []
        for group in range(4):
            task = store.create_task(COORDINATOR, CHANNEL, f"Fixture group {group}", team="claude")
            for number in range(10):
                ids.append(store.ask(COORDINATOR, task.task_id, actor, f"Fixture item {number}").id)
        with store._write() as now:
            store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                   generation,generation_floor,channel,repo_id,expires_at)
                   SELECT ?, 'codex_queue','14141414-1414-4414-8414-141414141414','verified',?,?,
                          1,1,channel,repo_id,? FROM channels WHERE channel=?""",
                (actor, window.handle, now, now + 7200, CHANNEL),
            )
        client = StdioClient(Paths())
        ctx = ToolContext(client, str(http_board.repo), str(http_board.repo), None, "codex")
        ctx.bindings[actor] = Binding(window, "codex", "builder", (CHANNEL,), None)
        try:
            yield ctx, actor, ids, store
        finally:
            client.close()


def _frame(ctx, arguments):
    frames = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "board_pending", "arguments": arguments}},
    ]
    stdin = BytesIO(b"".join(json.dumps(frame).encode() + b"\n" for frame in frames))
    output = BytesIO()
    mcp_stdio.serve_stdio(stdin, output, open_connection=lambda: ctx, close_connection=lambda _: None)
    replies = map(json.loads, output.getvalue().splitlines())
    reply = next(item for item in replies if item["id"] == 1)
    return json.loads(reply["result"]["content"][0]["text"])


def _received(store, actor):
    with store._read():
        return store._db.execute("SELECT received_event_id FROM wake_dispatch WHERE agent=?", (actor,)).fetchone()[0]


def test_stdio_round_trips_server_cursor_on_the_same_binding(wake_client):
    ctx, actor, ids, store = wake_client
    args = {"as": actor, "limit": 7}
    first = _frame(ctx, args)
    assert first["ok"]
    assert [entry["id"] for entry in first["data"]["entries"]] == ids[:7]
    cursor = first["data"]["next_after"]
    assert cursor and cursor != ids[6]
    second = _frame(ctx, {**args, "after": cursor})
    assert second["ok"]
    assert [entry["id"] for entry in second["data"]["entries"]] == ids[7:14]
    assert _received(store, actor) == int(ids[13][2:])


def test_tight_mcp_budget_only_receipts_presented_items(wake_client):
    ctx, actor, ids, store = wake_client
    encoded = mcp_tools.call_tool(ctx, "board_pending", {"as": actor, "limit": 50}, budget=1500)
    reply = json.loads(encoded["content"][0]["text"])
    assert reply["ok"] and len(json.dumps(encoded).encode()) <= 1500
    shown = [entry["id"] for entry in reply["data"]["entries"]]
    assert shown and shown == ids[:len(shown)] and len(shown) < len(ids)
    assert _received(store, actor) == int(shown[-1][2:])
    second = _frame(ctx, {"as": actor, "after": reply["data"]["next_after"], "limit": 1})
    assert second["data"]["entries"][0]["id"] == ids[len(shown)]


@pytest.mark.parametrize("budget", [2 * mcp_tools._WAKE_REFERENCE_BYTES, 900])
def test_single_oversized_summary_returns_the_fetchable_ref_and_exact_cursor(wake_client, monkeypatch, budget):
    ctx, actor, ids, store = wake_client
    original = mcp_tools._wake_entry

    def maximal_summary(row):
        item = original(row)
        item["helper_duties"] = [{"agent": "x" * 31 + str(n), "helper_unavailable": False} for n in range(8)]
        return item

    monkeypatch.setattr(mcp_tools, "_wake_entry", maximal_summary)
    encoded = mcp_tools.call_tool(ctx, "board_pending", {"as": actor}, budget=budget)
    reply = json.loads(encoded["content"][0]["text"])
    assert len(json.dumps(encoded).encode()) <= budget and reply["error"] == "too_large"
    assert reply["data"]["entries"] == [{"id": ids[0]}]
    assert ids[0] in reply["fix"] and "board_read" in reply["fix"]
    assert _received(store, actor) == int(ids[0][2:])
    second = _frame(ctx, {"as": actor, "limit": 1, "after": reply["data"]["next_after"]})
    assert second["ok"] and second["data"]["entries"][0]["id"] == ids[1]


@pytest.mark.parametrize("bad_cursor", ["stale", "malformed"])
def test_cursor_refusal_survives_real_stdio_and_unix_serialization(wake_client, bad_cursor):
    ctx, actor, ids, store = wake_client
    args = {"as": actor, "limit": 1}
    first = _frame(ctx, args)
    if bad_cursor == "stale":
        cursor = first["data"]["next_after"]
        second = _frame(ctx, {**args, "after": cursor})
        assert second["ok"]
    else:
        cursor = "invalid-private-test-value"
    before = _received(store, actor)
    refusal = _frame(ctx, {**args, "after": cursor})
    assert (refusal["error"], refusal["reason"]) == ("invalid_input", "invalid_cursor")
    assert cursor not in json.dumps(refusal)
    assert _received(store, actor) == before


def test_cli_and_stdio_give_the_same_restart_instruction_for_a_stale_cursor(wake_client):
    from agent_board.cli_errors import fix_line
    from agent_board.errors import InvalidInput

    ctx, actor, _, _ = wake_client
    args = {"as": actor, "limit": 1}
    cursor = _frame(ctx, args)["data"]["next_after"]
    assert _frame(ctx, {**args, "after": cursor})["ok"]
    refusal = _frame(ctx, {**args, "after": cursor})
    with pytest.raises(InvalidInput) as exc:
        ctx.client.request(ctx.bindings[actor].session, "GET", "/pending", {"mode": "wake", "after": cursor})
    hint = fix_line(exc.value, None)
    assert hint and "Restart the pending read without a cursor." in hint
    assert refusal["fix"] == hint and cursor not in hint


def test_unbound_reader_rejects_an_opaque_cursor_with_its_public_reason(wake_client):
    ctx, actor, _, store = wake_client
    cursor = _frame(ctx, {"as": actor, "limit": 1})["data"]["next_after"]
    unbound = store.join("unbound-reader", "codex", channels=[CHANNEL])
    ctx.bindings[unbound.name] = Binding(unbound, "codex", "builder", (CHANNEL,), None)
    reply = _frame(ctx, {"as": unbound.name, "after": cursor})
    assert (reply["error"], reply["reason"]) == ("invalid_input", "invalid_cursor")


def test_mcp_rejects_server_rows_beyond_the_requested_limit(wake_client, monkeypatch):
    from agent_board.client import InvalidResponse

    ctx, actor, _, _ = wake_client
    request = ctx.client.request

    def overlong(session, method, path, fields):
        reply = request(session, method, path, fields)
        assert len(reply["entries"]) == fields["limit"] == 1
        return {**reply, "entries": reply["entries"] * 2}

    monkeypatch.setattr(ctx.client, "request", overlong)
    with pytest.raises(InvalidResponse):
        mcp_tools._wake_pending(ctx, ctx.bindings[actor], {"limit": 1}, 8192)
