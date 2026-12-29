"""Client and server share the public MCP refusal contract."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from threading import Event
from urllib.error import HTTPError
from urllib.request import OpenerDirector

import pytest

from agent_board import mcp_context
from agent_board.cli_errors import fix_line
from agent_board.client import Client, InvalidResponse
from agent_board.errors import BoardError, Busy, IdentityConflict, InvalidInput, SessionReplaced
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.mcp_tools import call_tool
from agent_board.paths import Paths
from agent_board.server_errors import refusal
from conftest import BUILDER
from helpers_server import CHANNEL, BoardHTTP, http_board
from waits import MUST_HAPPEN

_NAME = "sample-agent"
_HANDLE = "abcdef123456"


@pytest.mark.parametrize(
    "error, status, details",
    [
        (InvalidInput(reason="connection_unknown"), 400, {"reason": "connection_unknown"}),
        (InvalidInput(reason="op_key_reused"), 400, {"reason": "op_key_reused"}),
        (InvalidInput(reason="op_key_with_attachments"), 400, {"reason": "op_key_with_attachments"}),
        (Busy(reason="limit_reached"), 503, {"reason": "limit_reached"}),
        (IdentityConflict(reason="join_reply_lost", name=_NAME), 409, {"reason": "join_reply_lost", "name": _NAME}),
        (
            SessionReplaced(reason="rotated", name=_NAME, handle=_HANDLE),
            409,
            {"reason": "rotated", "name": _NAME, "handle": _HANDLE},
        ),
    ],
)
def test_shared_refusal_has_the_same_fields_as_the_connection_hook(error: BoardError, status: int, details: dict[str, str]) -> None:
    assert refusal(error, "/join") == (status, {"error": error.code, **details}, {})


@pytest.mark.parametrize(
    "error_type, payload, expected",
    [
        (
            IdentityConflict, {"reason": "join_reply_lost", "name": _NAME, "handle": _HANDLE},
            {"reason": "join_reply_lost", "name": _NAME},
        ),
        (
            SessionReplaced, {"reason": "rotated", "name": _NAME, "handle": _HANDLE},
            {"reason": "rotated", "name": _NAME, "handle": _HANDLE},
        ),
        (
            SessionReplaced, {"reason": "rotated", "name": "/bad/name", "handle": "a" * 64},
            {"reason": "rotated"},
        ),
        (IdentityConflict, {"reason": "join_reply_lost", "name": "/bad/name"}, {"reason": "join_reply_lost"}),
        (SessionReplaced, {"reason": "join_reply_lost", "name": _NAME, "handle": _HANDLE}, {}),
    ],
)
def test_client_keeps_only_valid_join_recovery_fields(
    monkeypatch: pytest.MonkeyPatch, error_type: type[BoardError], payload: dict[str, str], expected: dict[str, str],
) -> None:
    body = json.dumps({"error": error_type.code, "secret": "discard-me", **payload}).encode()

    def open_request(self, request, *, timeout):
        raise HTTPError(request.full_url, 409, "discard-me", None, BytesIO(body))

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    with pytest.raises(error_type) as raised:
        Client().request("POST", "/join")

    assert raised.value.details == expected
    assert str(raised.value) == error_type.code


def test_open_connection_requires_string_proof_components(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"id": "c-abcdef123456", "secret": int("9" * 64)}).encode()

    def open_request(self, request, *, timeout):
        return BytesIO(body)

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    with pytest.raises(InvalidResponse):
        Client().open_connection()


@pytest.mark.parametrize(
    "error, action",
    [
        (Busy(reason="limit_reached"), "existing agent"),
        (InvalidInput(reason="op_key_reused"), "new op_key"),
        (InvalidInput(reason="connection_unknown"), "board_read"),
    ],
)
def test_mcp_refusal_hints_are_actionable_without_an_actor(error: BoardError, action: str) -> None:
    error.details["secret"] = "discard-me"
    error.details["name"] = "also-discard-me"
    hint = fix_line(error, None)
    assert hint and action in hint
    assert "discard-me" not in hint


def _payload(reply: dict[str, object]) -> dict[str, object]:
    content = reply["content"]
    assert isinstance(content, list)
    decoded: dict[str, object] = json.loads(content[0]["text"])
    return decoded


def _drop_connections(database: Path) -> None:
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM connections")


def _post_count(database: Path, text: str) -> int:
    with closing(sqlite3.connect(database)) as db:
        return int(db.execute(
            "SELECT count(*) FROM events WHERE type='post' AND json_extract(data,'$.text') = ?", (text,),
        ).fetchone()[0])


def test_stale_connection_resends_a_keyed_write_once_and_replays_it(http_board: BoardHTTP) -> None:
    task = http_board.create()["task_id"]
    paths = Paths()
    adapter = StdioClient(paths)
    session = paths.read_session(http_board.tokens[BUILDER].partition(".")[0])
    ctx = ToolContext(adapter, "", "", "", None, connection_id=adapter.connection_id)
    ctx.bindings[session.name] = Binding(session, "codex", "builder", (CHANNEL,), None)
    text = "keyed test write"
    args = {"as": session.name, "task": task, "text": text, "op_key": "stale-key"}

    previous = adapter.connection_id()
    _drop_connections(http_board.database)
    first = call_tool(ctx, "board_post", args)
    assert not first["isError"], first
    reopened = adapter.connection_id()
    assert reopened != previous

    _drop_connections(http_board.database)
    repeat = call_tool(ctx, "board_post", args)
    assert not repeat["isError"], repeat
    assert adapter.connection_id() != reopened
    assert _payload(repeat)["data"] == _payload(first)["data"]
    changed = call_tool(ctx, "board_post", {**args, "text": "changed test write"})
    assert changed["isError"]
    assert _payload(changed)["reason"] == "op_key_reused"
    assert _post_count(http_board.database, text) == 1
    assert _post_count(http_board.database, "changed test write") == 0

    _drop_connections(http_board.database)
    recovered = call_tool(ctx, "board_read", {"as": session.name, "target": task})
    assert not recovered["isError"]
    assert text in json.dumps(_payload(recovered))
    adapter.close()


def test_late_refusal_cannot_invalidate_the_new_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    delayed_started = Event()
    release_delayed = Event()
    proof = "c-" + "1" * 12 + "." + "2" * 64
    replacement = "c-" + "3" * 12 + "." + "4" * 64
    proofs = iter((proof, replacement))

    class FakeClient:
        def __init__(self, path, session=None, *, connection=None, **_options):
            self.connection = connection

        def open_connection(self):
            return next(proofs)

        def request(self, method, path, **fields):
            if self.connection == replacement:
                return {"ok": True}
            if path == "/slow":
                delayed_started.set()
                assert release_delayed.wait(MUST_HAPPEN)
            raise InvalidInput(reason="connection_unknown")

    monkeypatch.setattr(mcp_context, "Client", FakeClient)
    adapter = StdioClient(Paths())
    with ThreadPoolExecutor(max_workers=1) as worker:
        delayed = worker.submit(adapter.request, None, "GET", "/slow", {})
        try:
            assert delayed_started.wait(MUST_HAPPEN)
            # A keyless read refused this way reopens once and goes through.
            assert adapter.request(None, "GET", "/fast", {}) == {"ok": True}
            assert adapter.request(None, "GET", "/current", {}) == {"ok": True}
        finally:
            release_delayed.set()
        # The late refusal keeps the replacement: its resend uses it, and nothing opens a third.
        assert delayed.result(timeout=5) == {"ok": True}
        assert adapter.request(None, "GET", "/current", {}) == {"ok": True}
        assert adapter.connection_id() == replacement.partition(".")[0]


@pytest.mark.parametrize("opened_replacement", [False, True])
def test_pending_write_keeps_its_operation_key_across_a_reconnect(http_board: BoardHTTP, opened_replacement: bool) -> None:
    task = http_board.create()["task_id"]
    paths = Paths()
    adapter = StdioClient(paths)
    session = paths.read_session(http_board.tokens[BUILDER].partition(".")[0])
    context = ToolContext(adapter, "", "", "", None, connection_id=adapter.connection_id)
    key = context.operation_key({"op_key": "pending-key"})
    previous = adapter.connection_id()
    _drop_connections(http_board.database)
    path = f"/tasks/{task}/post"

    # Another request observes the refusal after the write has chosen its key: a keyless read,
    # or another keyed write. Either one reopens, and the pending write still goes through.
    if opened_replacement:
        adapter.request(session, "GET", "/whoami", {})
    else:
        other = context.operation_key({"op_key": "other-key"})
        adapter.request(session, "POST", path, {"text": "other write"}, op_key=other)

    pending = adapter.request(session, "POST", path, {"text": "pending key write"}, op_key=key)
    assert adapter.request(session, "POST", path, {"text": "pending key write"}, op_key=key) == pending
    with pytest.raises(InvalidInput) as changed:
        adapter.request(session, "POST", path, {"text": "changed write"}, op_key=key)
    assert changed.value.details["reason"] == "op_key_reused"
    assert _post_count(http_board.database, "pending key write") == 1
    assert _post_count(http_board.database, "other write") == int(not opened_replacement)
    assert adapter.connection_id() != previous
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT count(*) FROM connections").fetchone()[0] == 1
    adapter.close()
