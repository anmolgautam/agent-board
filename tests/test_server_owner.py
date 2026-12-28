"""Every route in the owner module refuses a caller without the owner's credential."""

from contextlib import closing
from email.message import Message
import sqlite3

import pytest

from agent_board import server_owner
from conftest import COORDINATOR, OWNER
from helpers_server import http_board  # noqa: F401

_AGENTS_OWN = ("GET", "/slots/who")  # An agent's bearer request here is the agent's own scoped read.


def _database(board):
    with closing(sqlite3.connect(board.database)) as db:
        return list(db.iterdump())


@pytest.mark.parametrize("credential", ["missing", "no token", "wrong", "agent bearer", "agent secret as owner", "wrong scheme"])
@pytest.mark.parametrize("route", server_owner.ROUTES, ids=" ".join)
def test_every_owner_route_refuses_without_the_owner_credential(http_board, route, credential):
    if route == _AGENTS_OWN and credential == "agent bearer":
        pytest.skip("covered by the scoped read test below")
    method, path = route
    headers = {
        "missing": {}, "no token": {"Authorization": "Owner"}, "wrong": {"Authorization": "Owner not-the-owner"},
        "agent bearer": {"Authorization": f"Bearer {http_board.tokens[COORDINATOR]}"},
        "agent secret as owner": {"Authorization": f"Owner {http_board.tokens[COORDINATOR]}"},
        "wrong scheme": {"Authorization": f"Basic {http_board.tokens[OWNER]}"},
    }[credential]
    before = _database(http_board)
    refused = http_board.call(method, path, headers=headers, unix=True, body={} if method == "POST" else None)
    assert (refused.status, refused.data) == (401, {"error": "unauthorized"})
    assert _database(http_board) == before


def test_the_module_answers_the_known_owner_routes():
    assert set(server_owner.ROUTES) >= {
        ("POST", "/owner/open"), ("POST", "/owner/repo/attach"), ("POST", "/owner/wake/approve"), ("POST", "/owner/wake/resume"),
        ("POST", "/slots/force-release"), ("GET", "/slots/who"),
    }


@pytest.mark.parametrize(("method", "path", "authorization"), [
    ("GET", "/slots/who", "Bearer agent@handle.secret"), ("POST", "/slots/who", "Owner token"), ("GET", "/owner/open", "Owner token"),
    ("POST", "/owner/unknown", "Owner token"), ("POST", "/owner/open/", "Owner token"), ("POST", "/down", "Owner token"),
])
def test_other_requests_are_left_to_the_listener(method, path, authorization):
    headers = Message()
    headers["Authorization"] = authorization
    assert server_owner.respond(None, headers, method, path, {}) is None
