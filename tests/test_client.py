from concurrent.futures import ThreadPoolExecutor
from http.client import RemoteDisconnected
from io import BytesIO
import json
import socket
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector

import pytest

from agent_board.store_identity import Session
from agent_board import client
from agent_board.errors import Busy, ClaimLost, InvalidInput


def _failure(request, status, **body):
    return HTTPError(request.full_url, status, "request refused", None,
                     BytesIO(json.dumps(body).encode()))


@pytest.fixture
def transport(monkeypatch):
    calls = []
    outcomes = []

    def open_request(self, request, *, timeout):
        calls.append(request)
        result = outcomes.pop(0)
        if callable(result):
            raise result(request)
        return BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    return calls, outcomes


def _client(secret="test-bearer"):
    return client.Client(session=Session("builder", "abc", secret))


def test_sends_only_selected_bearer_to_unix_board(transport, monkeypatch):
    monkeypatch.setenv("BOARD_TOKEN", "ignored")
    monkeypatch.setenv("BOARD_URL", "http://untrusted.example")
    calls, outcomes = transport
    outcomes.append({"name": "builder"})
    assert _client().request("GET", "/whoami") == {"name": "builder"}
    assert calls[0].full_url == "http://localhost/whoami"
    assert calls[0].get_header("Authorization") == "Bearer builder@abc.test-bearer"


def test_owner_proof_is_limited_to_open_and_down_posts(transport):
    calls, outcomes = transport
    outcomes.extend(({"code": "synthetic"}, {"stopped": True}))
    terminal = client.Client(owner_token="synthetic-owner-proof")
    for method, route in (("GET", "/owner/open"), ("GET", "/down"), ("GET", "/whoami"), ("POST", "/up")):
        with pytest.raises(InvalidInput):
            terminal.request(method, route)
    assert calls == []

    terminal.request("POST", "/owner/open")
    terminal.request("POST", "/down")
    assert [call.selector for call in calls] == ["/owner/open", "/down"]
    assert all(call.get_header("Authorization") == "Owner synthetic-owner-proof" for call in calls)


def test_retries_overload_and_reset_before_success(transport):
    calls, outcomes = transport
    outcomes.extend([
        lambda request: _failure(request, 503, error="too_many_connections"),
        lambda request: URLError(ConnectionResetError()),
        {"acked": 1},
    ])
    result = _client().request(
        "POST", "/ack", event_ids=["e-1"],
    )
    assert result == {"acked": 1}
    assert len(calls) == 3
    assert all(call.full_url == "http://localhost/ack" for call in calls)
    assert all(json.loads(call.data) == {"event_ids": ["e-1"]} for call in calls)


def test_reset_retry_budget_ends_in_busy(transport):
    calls, outcomes = transport
    outcomes.extend([lambda request: RemoteDisconnected()] * 3)
    with pytest.raises(Busy):
        _client("test-bearer").request("GET", "/whoami")
    assert len(calls) == 3


def test_replaced_is_a_terminal_wait_result(transport):
    calls, outcomes = transport
    outcomes.append({"replaced": True})
    assert _client("test-bearer").request("GET", "/wait", timeout=1) == {"replaced": True}
    assert len(calls) == 1
    assert calls[0].full_url.endswith("/wait?timeout=1")


def test_maps_claim_loss_without_leaking_remote_error_text(transport):
    sentinel = "sentinel-local-bearer"
    _, outcomes = transport
    outcomes.append(lambda request: _failure(
        request, 409, error="claim_lost", agent="replacement", worktree="/tmp/replacement",
        ignored=sentinel,
    ))
    with pytest.raises(ClaimLost) as failure:
        _client(sentinel).request("POST", "/tasks/T1/renew", claim_id="c-1")
    assert failure.value.details == {"agent": "replacement", "worktree": "/tmp/replacement"}
    assert sentinel not in str(failure.value)
    assert sentinel not in repr(failure.value)


def test_redirect_is_refused_without_forwarding_credentials(transport):
    calls, outcomes = transport
    outcomes.append(lambda request: _failure(request, 302, error="echoed-secret"))
    with pytest.raises(client.InvalidResponse) as failure:
        _client("echoed-secret").request("GET", "/whoami")
    assert len(calls) == 1
    assert "echoed-secret" not in str(failure.value)


def test_retries_reset_while_reading_an_overload_response(transport):
    calls, outcomes = transport

    class ResetBody(BytesIO):
        def read(self, size=-1):
            raise ConnectionResetError()

    outcomes.extend([
        lambda request: HTTPError(request.full_url, 503, "request refused", None, ResetBody()),
        {"name": "builder"},
    ])
    assert _client("test-bearer").request("GET", "/whoami") == {"name": "builder"}
    assert len(calls) == 2


@pytest.mark.parametrize("path, fields", [
    ("/join", {"name": "builder", "kind": "codex"}),
    ("/tasks", {"channel": "#work"}),
    ("/claim", {"task_id": "T1"}),
    ("/tasks/T1/post", {"text": "progress", "cause": ""}),
    ("/tasks/T1/takeover", {"worktree": "/tmp/replacement", "cause": None}),
])
def test_ambiguous_reset_is_not_replayed_for_unkeyed_writes(transport, path, fields):
    calls, outcomes = transport
    outcomes.extend([lambda request: RemoteDisconnected(), {"unexpected_replay": True}])
    with pytest.raises(Busy) as failure:
        _client("test-bearer").request("POST", path, **fields)
    assert failure.value.details.get("ambiguous_write") is True
    assert len(calls) == 1


def test_overload_before_dispatch_can_retry_an_unkeyed_write(transport):
    calls, outcomes = transport
    outcomes.extend([
        lambda request: _failure(request, 503, error="too_many_connections"),
        {"id": "e-1"},
    ])
    assert _client("test-bearer").request("POST", "/tasks/T1/post", text="progress") == {"id": "e-1"}
    assert len(calls) == 2


@pytest.mark.parametrize("path, fields", [
    ("/tasks/T1/renew", {"claim_id": "c-1"}),
    ("/tasks/T1/claim/check", {"claim_id": "c-1"}),
    ("/tasks/T1/post", {"text": "progress", "cause": "e-1"}),
])
def test_reset_retries_safe_writes(transport, path, fields):
    calls, outcomes = transport
    outcomes.extend([lambda request: RemoteDisconnected(), {"id": "e-2"}])
    assert _client("test-bearer").request("POST", path, **fields) == {"id": "e-2"}
    assert len(calls) == 2


def test_a_wait_reply_cut_by_a_stopping_board_is_not_a_bad_reply(tmp_path):
    path = tmp_path / "s"
    with socket.socket(socket.AF_UNIX) as board:
        board.bind(str(path))
        board.listen()

        def answer(body):
            peer, _ = board.accept()
            with peer:
                request = b""
                while not request.endswith(b"}"):  # A close with unread bytes would reset the connection.
                    request += peer.recv(65536)
                peer.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 40\r\n\r\n" + body)

        for body, error in ((b'{"entries": [', client.Unreachable), (b"x" * 40, client.InvalidResponse)):
            with ThreadPoolExecutor(max_workers=1) as pool:
                sent = pool.submit(answer, body)
                with pytest.raises(error):
                    client.Client(path).request("POST", "/wait", timeout=1)
                sent.result(timeout=5)
