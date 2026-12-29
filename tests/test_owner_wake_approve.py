"""The owner route that shows one pending wake request and approves exactly that one."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier

import pytest

from agent_board import store_wake
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401

_ROUTE = "/owner/wake/approve"
_THREAD = "11111111-2222-3333-4444-5555555589ab"
_NEXT_THREAD = "21111111-2222-3333-4444-5555555589ac"
_REFUSED = (403, {"error": "not_allowed"})
_NOT_PENDING = (403, {"error": "not_allowed", "reason": "wake_not_pending"})


@pytest.fixture
def wake_board(http_board, monkeypatch):
    queued = []
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", lambda _runtime, job: queued.append(job) or True)
    _sql(http_board, "INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", CHANNEL)
    return http_board, queued


def _sql(board, statement, *values):
    with closing(sqlite3.connect(board.database)) as db, db:
        return db.execute(statement, values).fetchall()


def _handle(board, agent):
    return board.tokens[agent].split("@", 1)[1].split(".", 1)[0]


def _enable(board, agent=BUILDER, method="codex_queue", thread=_THREAD):
    with closing(Store(board.database, clock=board.clock)) as store, store._write() as now:
        assert store_wake.enable(store._db, agent, _handle(board, agent), thread, now, method=method) == "pending"


def _owner(board, token=None, **body):
    headers = {"Authorization": f"Owner {token or board.tokens[OWNER]}"}
    reply = board.call("POST", _ROUTE, headers=headers, unix=True, body=body)
    return reply.status, reply.data


def _shown(board, agent=BUILDER):
    status, data = _owner(board, agent=agent)
    assert status == 200, data
    return data


def _state(board):
    """Everything an approval could change."""
    return (_sql(board, "SELECT * FROM wake_targets ORDER BY agent"), _sql(board, "SELECT * FROM wake_attempts ORDER BY id"),
            _sql(board, "SELECT count(*) FROM events"))


@pytest.mark.parametrize(("agent", "method", "tool", "chat"), [
    (BUILDER, "codex_queue", "codex", "…89ab"), (REVIEWER, "claude_channel", "claude", None),
])
def test_owner_sees_then_approves_a_pending_request_and_the_window_confirms(wake_board, agent, method, tool, chat):
    board, queued = wake_board
    _enable(board, agent, method)
    board.clock.advance(180)
    before = _state(board)

    shown = _shown(board, agent.upper())
    request = shown.pop("request")
    assert shown == {"agent": agent, "tool": tool, "method": method, "thread": chat, "channels": [CHANNEL],
                     "pending_seconds": 180}
    assert _state(board) == before and queued == []
    assert _THREAD not in json.dumps(shown) and _handle(board, agent) not in json.dumps(shown)
    assert _THREAD not in request and _handle(board, agent) not in request

    assert _owner(board, agent=agent, request=request) == (200, {"agent": agent, "state": "approved", "handshake": "queued"})
    assert _sql(board, "SELECT state,approved_by FROM wake_targets WHERE agent=?", agent) == [("approved", OWNER)]
    job, = queued
    assert _sql(board, "SELECT agent,stage,state FROM wake_attempts") == [(agent, "H", "reserved")]
    confirmed = board.ok("POST", "/wake/confirm", as_agent=agent, body={"nonce": job.nonce})
    assert confirmed == {"agent": agent, "state": "verified"}


@pytest.mark.parametrize("control", ["none", "no lead", "silent lead"])
def test_owner_approval_needs_no_control_lead(wake_board, control):
    board, queued = wake_board
    if control == "none":
        _sql(board, "DELETE FROM board_control")
    elif control == "no lead":
        _sql(board, "UPDATE channels SET lead=NULL WHERE channel=?", CHANNEL)
    _enable(board)
    if control == "silent lead":
        board.clock.advance(3 * 24 * 60 * 60)
        assert _sql(board, "SELECT count(*) FROM sessions WHERE name=? AND ended_at IS NULL", COORDINATOR) == [(1,)]
    assert _owner(board, agent=BUILDER, request=_shown(board)["request"])[0] == 200
    assert [job.agent for job in queued] == [BUILDER]


@pytest.mark.parametrize("case", ["nothing pending", "already approved", "wrong kind", "unknown agent", "not a member"])
def test_a_request_no_lead_could_approve_is_neither_shown_nor_approved(wake_board, case):
    board, queued = wake_board
    target, request = BUILDER, "0" * 64
    if case == "unknown agent":
        target = "codex-missing"
    elif case != "nothing pending":
        _enable(board)
        request = _shown(board)["request"]
    if case == "already approved":
        _sql(board, "UPDATE wake_targets SET state='approved',approved_by=?", COORDINATOR)
    elif case == "wrong kind":
        _sql(board, "UPDATE wake_targets SET method='claude_channel'")
    elif case == "not a member":
        _sql(board, "DELETE FROM team_members WHERE agent=?", BUILDER)
    before = _state(board)
    assert _owner(board, agent=target) == _NOT_PENDING
    assert _owner(board, agent=target, request=request) == _NOT_PENDING
    assert _state(board) == before and queued == []


@pytest.mark.parametrize("change", ["replaced", "disabled and enabled again", "new session", "disabled", "approved by the lead"])
def test_approval_applies_only_to_the_request_that_was_shown(wake_board, change):
    board, queued = wake_board
    _enable(board)
    request = _shown(board)["request"]
    board.clock.advance(1)
    if change == "replaced":
        _enable(board, thread=_NEXT_THREAD)
    elif change == "new session":
        _sql(board, "UPDATE sessions SET ended_at=101 WHERE name=? AND ended_at IS NULL", BUILDER)
        _sql(board, "INSERT INTO sessions(name,handle,secret_hash,last_seen) VALUES (?,'feedface',?,101)", BUILDER, "f" * 64)
    elif change == "approved by the lead":
        board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})
    else:
        board.ok("POST", "/wake/disable", as_agent=BUILDER, body={})
        if change != "disabled":
            _enable(board)
    before, jobs = _state(board), list(queued)
    ended = change in ("disabled", "approved by the lead")
    assert _owner(board, agent=BUILDER, request=request) == (_NOT_PENDING if ended else _REFUSED)
    assert _state(board) == before and queued == jobs


def test_enabling_the_same_pending_request_again_keeps_it_approvable(wake_board):
    board, _ = wake_board
    _enable(board)
    request = _shown(board)["request"]
    board.clock.advance(5)
    _enable(board)
    assert _owner(board, agent=BUILDER, request=request)[0] == 200


@pytest.mark.parametrize("request_field", [False, True])
def test_only_the_owner_terminal_proof_reaches_the_route(wake_board, request_field):
    board, queued = wake_board
    _enable(board)
    body = {"agent": BUILDER, **({"request": _shown(board)["request"]} if request_field else {})}
    before = _state(board)
    owner = {"Authorization": f"Owner {board.tokens[OWNER]}"}
    for agent in (COORDINATOR, BUILDER):
        refused = board.call("POST", _ROUTE, as_agent=agent, body=body)
        assert (refused.status, refused.data["error"]) == (401, "unauthorized")
    assert _owner(board, token="wrong-owner-token", **body)[0] == 401
    browser = board.owner_headers()
    assert board.call("POST", _ROUTE, headers=browser, unix=True, body=body).status == 401
    for headers in (browser, owner, {**browser, **owner}):
        assert board.call("POST", _ROUTE, headers=headers, unix=False, body=body).status == 403
    assert _state(board) == before and queued == []


@pytest.mark.parametrize("body", [{}, {"agent": BUILDER, "request": None}, {"agent": BUILDER, "request": 7},
                                  {"agent": BUILDER, "confirm": "yes"}])
def test_a_malformed_body_is_refused(wake_board, body):
    board, queued = wake_board
    _enable(board)
    before = _state(board)
    assert _owner(board, **body)[0] == 400
    assert _state(board) == before and queued == []


def test_owner_and_lead_approving_at_once_make_one_change(wake_board):
    board, queued = wake_board
    _enable(board)
    request = _shown(board)["request"]
    start = Barrier(2, timeout=4)

    def owner():
        start.wait()
        return _owner(board, agent=BUILDER, request=request)[0]

    def lead():
        start.wait()
        return board.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER}).status

    with ThreadPoolExecutor(2) as workers:
        statuses = [job.result(timeout=6) for job in (workers.submit(owner), workers.submit(lead))]
    assert sorted(statuses) == [200, 403]
    assert len(queued) == 1
    assert _sql(board, "SELECT count(*) FROM wake_attempts WHERE stage='H'") == [(1,)]
    winner = OWNER if statuses[0] == 200 else COORDINATOR
    assert _sql(board, "SELECT state,approved_by FROM wake_targets") == [("approved", winner)]
