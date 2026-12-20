"""Client and server share the public MCP refusal contract."""

from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.request import OpenerDirector

import pytest

from agent_board.client import Client, InvalidResponse
from agent_board.errors import BoardError, Busy, IdentityConflict, InvalidInput, SessionReplaced
from agent_board.server_errors import refusal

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
