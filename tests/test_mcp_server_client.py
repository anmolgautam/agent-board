"""Client support for MCP: the connection header, operation keys and the inbox read."""

from contextlib import closing
from http.client import RemoteDisconnected
import json
import sqlite3
from urllib.request import OpenerDirector

import pytest

from agent_board import client, server_connection
from agent_board.client import Client, InvalidResponse
from agent_board.errors import Busy, InvalidInput
from agent_board.paths import Paths
from agent_board.store_identity import Session
from agent_board.store_records import read_provenance
from conftest import BUILDER
from helpers_server import BoardHTTP, http_board

_TOKEN = "c-0123456789ab." + "a" * 64


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> tuple[list, list]:
    calls: list = []
    outcomes: list = []

    def open_request(self, request, *, timeout):
        from io import BytesIO

        calls.append(request)
        result = outcomes.pop(0)
        if callable(result):
            raise result(request)
        return BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    return calls, outcomes


def _session() -> Session:
    return Session("builder", "abc", "test-bearer")


def test_the_connection_header_is_sent_only_when_given(transport) -> None:
    calls, outcomes = transport
    outcomes.extend([{"name": "builder"}, {"name": "builder"}])
    Client(session=_session(), connection=_TOKEN).request("GET", "/whoami")
    Client(session=_session()).request("GET", "/whoami")
    assert calls[0].get_header(server_connection.CONNECTION_HEADER.capitalize()) == _TOKEN
    assert calls[1].get_header(server_connection.CONNECTION_HEADER.capitalize()) is None


@pytest.mark.parametrize("token", ["c-0123.abc", "c-0123456789ab." + "A" * 64, "x"])
def test_a_malformed_connection_is_refused_locally(token: str) -> None:
    with pytest.raises(InvalidInput):
        Client(session=_session(), connection=token)


@pytest.mark.parametrize("path, fields", [
    ("/tasks/T1/post", {"text": "progress", "op_key": "k-1"}),
    ("/tasks/T1/ask", {"target": "lead", "text": "why?", "op_key": "k-1"}),
    ("/join", {"kind": "codex", "op_key": "k-1"}),
])
def test_a_reset_keyed_write_is_retried_with_the_same_key(transport, path: str, fields: dict[str, object]) -> None:
    calls, outcomes = transport
    outcomes.extend([lambda request: RemoteDisconnected(), {"id": "e-2"}])
    assert Client(session=_session()).request("POST", path, **fields) == {"id": "e-2"}
    assert [json.loads(call.data)["op_key"] for call in calls] == ["k-1", "k-1"]


def test_an_unkeyed_post_is_still_not_replayed(transport) -> None:
    calls, outcomes = transport
    outcomes.extend([lambda request: RemoteDisconnected(), {"unexpected": True}])
    with pytest.raises(Busy):
        Client(session=_session()).request("POST", "/tasks/T1/post", text="progress", op_key="")
    assert len(calls) == 1


def test_open_rejects_a_malformed_reply(transport) -> None:
    _, outcomes = transport
    outcomes.append({"id": "c-1", "secret": "short"})
    with pytest.raises(InvalidResponse):
        Client().open_connection()


def test_close_needs_a_connection() -> None:
    with pytest.raises(InvalidInput):
        Client().close_connection()


def test_inbox_passes_its_cursor(transport) -> None:
    calls, outcomes = transport
    outcomes.append({"entries": [], "next_after": None})
    assert Client(session=_session()).inbox(after="e-4", limit=5) == {"entries": [], "next_after": None}
    assert calls[0].selector == "/inbox?after=e-4&limit=5"


def test_a_real_client_opens_writes_with_provenance_and_closes(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    token = Client(Paths().socket).open_connection()
    name, _, rest = http_board.tokens[BUILDER].partition("@")
    handle, _, secret = rest.partition(".")
    agent = Client(Paths().socket, Session(name, handle, secret), connection=token)
    first = agent.request("POST", f"/tasks/{task}/post", text="via mcp", op_key="k-9")
    assert agent.request("POST", f"/tasks/{task}/post", text="via mcp", op_key="k-9") == first
    assert agent.inbox(limit=1)["entries"]
    with closing(sqlite3.connect(http_board.database)) as db:
        recorded = read_provenance(db, [int(str(first["id"]).removeprefix("e-"))])[str(first["id"])]
    assert (recorded.via, recorded.connection) == ("mcp", token.partition(".")[0])
    agent.close_connection()
    with pytest.raises(InvalidInput):
        agent.request("GET", "/whoami")


def test_client_module_keeps_one_header_name() -> None:
    assert client.CONNECTION_HEADER == server_connection.CONNECTION_HEADER
