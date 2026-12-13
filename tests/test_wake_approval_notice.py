"""Pending wake approval is routed on a disposable local board."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier

import pytest

from agent_board.cli_pickup import _wake_format
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from conftest import COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401


_PROJECT = "wake-project"
_PROJECT_LEAD = "project-lead"
_TARGET = "project-builder"
_THREAD = "11111111-2222-3333-4444-5555555589ab"
_NEXT_THREAD = "21111111-2222-3333-4444-5555555589ac"
_TEXT = f"Wake approval requested for {_TARGET}. Run board wake approve {_TARGET} with the owner's consent."


@pytest.fixture
def routing_board(http_board, monkeypatch):
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        for name, kind in ((_PROJECT_LEAD, "claude"), (_TARGET, "codex")):
            session = store.join(name, kind, channels=[_PROJECT])
            http_board.tokens[name] = f"{session.name}@{session.handle}.{session.secret}"
        store.lead_take(_PROJECT_LEAD, _PROJECT)
        with store._write():
            store._db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", (CHANNEL,))

    queued = []
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", lambda _runtime, job: queued.append(job) or True)
    for actor in (COORDINATOR, REVIEWER, _PROJECT_LEAD, _TARGET):
        http_board.drain(actor)
    return http_board, queued


def _enable(board, thread=_THREAD):
    return board.ok("POST", "/wake/enable", as_agent=_TARGET, body={"codex_thread": thread})


def _show(board, actor=_TARGET):
    return board.ok("GET", f"/wake?agent={_TARGET}", as_agent=actor)


def _posts(board, actor):
    return board.ok("GET", "/wait?timeout=0&type=post", as_agent=actor).get("entries", [])


def test_pending_names_current_approver_and_addresses_only_that_lead(routing_board):
    board, queued = routing_board
    enabled = _enable(board)
    shown = _show(board, _PROJECT_LEAD)
    for payload in (enabled, shown):
        assert payload["control_channel"] == CHANNEL
        assert payload["approval_lead"] == COORDINATOR
        assert _THREAD not in json.dumps(payload)
        assert payload["handshake"] is None
    assert shown["wake"] == "pending"
    pending = board.ok("POST", "/wait", as_agent=COORDINATOR, body={"mode": "directed", "timeout": 0})
    notice, = pending["entries"]
    assert notice["author"] is None
    assert notice["data"] == {"text": _TEXT, "mentions": [COORDINATOR]}
    with closing(sqlite3.connect(board.database)) as db:
        room = db.execute(
            "SELECT channel, kind, name FROM threads JOIN events ON threads.id=events.thread_id WHERE events.id=?",
            (int(notice["id"][2:]),),
        ).fetchone()
    assert room == (CHANNEL, "room", "leads")
    assert all(not _posts(board, actor) for actor in (REVIEWER, _PROJECT_LEAD, _TARGET))
    assert not queued


def test_retry_after_ack_deduplicates_but_new_binding_routes(routing_board):
    board, queued = routing_board
    _enable(board)
    first, = _posts(board, COORDINATOR)
    board.ack(COORDINATOR, first["id"])
    board.clock.advance(20)
    _enable(board)
    board.clock.advance(20)
    _enable(board)
    assert _posts(board, COORDINATOR) == []
    _enable(board, _NEXT_THREAD)
    next_notice, = _posts(board, COORDINATOR)
    assert next_notice["id"] != first["id"]
    assert not queued


def test_same_tick_new_binding_has_its_own_notice(routing_board):
    board, _ = routing_board
    _enable(board)
    first, = _posts(board, COORDINATOR)
    board.ack(COORDINATOR, first["id"])
    _enable(board, _NEXT_THREAD)
    _enable(board, _NEXT_THREAD)
    latest, = _posts(board, COORDINATOR)
    assert latest["id"] != first["id"]


def test_parallel_enables_publish_one_notice(routing_board):
    board, queued = routing_board
    start = Barrier(2, timeout=4)

    def enable():
        start.wait()
        return _enable(board)

    with ThreadPoolExecutor(2) as workers:
        replies = [workers.submit(enable) for _ in range(2)]
        assert [job.result(timeout=6)["state"] for job in replies] == ["pending", "pending"]
    assert len(_posts(board, COORDINATOR)) == 1
    assert not queued


def test_absent_then_changed_control_lead_can_receive_an_existing_pending_request(routing_board):
    board, _ = routing_board
    with closing(sqlite3.connect(board.database)) as db, db:
        db.execute("UPDATE channels SET lead=NULL WHERE channel=?", (CHANNEL,))
    first = _enable(board)
    assert first["control_channel"] == CHANNEL
    assert first.get("approval_lead") is None
    assert not _posts(board, COORDINATOR)

    for lead in (COORDINATOR, REVIEWER):
        with closing(sqlite3.connect(board.database)) as db, db:
            db.execute("UPDATE channels SET lead=? WHERE channel=?", (lead, CHANNEL))
        assert _show(board)["approval_lead"] == lead
        assert _enable(board)["approval_lead"] == lead
        notice, = _posts(board, lead)
        assert notice["data"]["mentions"] == [lead]
        board.ack(lead, notice["id"])


def test_project_lead_cannot_approve_and_fields_clear_after_control_approval(routing_board):
    board, queued = routing_board
    _enable(board)
    refused = board.call("POST", "/wake/approve", as_agent=_PROJECT_LEAD, body={"agent": _TARGET})
    assert refused.status == 403
    other = board.call("GET", f"/wake?agent={_TARGET}", as_agent=REVIEWER)
    assert other.status == 403
    approved = board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": _TARGET})
    assert approved["state"] == "approved"
    assert len(queued) == 1
    for payload in (_show(board), approved):
        assert "control_channel" not in payload and "approval_lead" not in payload


def test_notice_failure_rolls_back_the_pending_binding(routing_board, monkeypatch):
    board, queued = routing_board
    original = Store._write_event

    def fail_after_notice_insert(self, thread, kind, author, state, now, data, recipients, **kwargs):
        event = original(self, thread, kind, author, state, now, data, recipients, **kwargs)
        if kind == "post" and author is None and data["text"] == _TEXT:
            raise sqlite3.OperationalError("test notice write failure")
        return event

    monkeypatch.setattr(Store, "_write_event", fail_after_notice_insert)
    failed = board.call("POST", "/wake/enable", as_agent=_TARGET, body={"codex_thread": _THREAD})
    assert failed.status == 500
    assert _show(board)["wake"] is None
    assert _posts(board, COORDINATOR) == []
    assert not queued

@pytest.mark.parametrize("action", ["enable", "show"])
@pytest.mark.parametrize("lead", [COORDINATOR, None])
def test_cli_explains_pending_approval(action, lead):
    phase = {"state": "pending"} if action == "enable" else {"wake": "pending", "parent_route": None}
    route = {"approval_lead": lead} if lead is not None else {}
    view = {"agent": _TARGET, "thread": "…89ab", "handshake": None, "control_channel": CHANNEL, **phase, **route}
    line, status = _wake_format(action, view)
    assert status == 0 and CHANNEL in line
    if lead is None:
        assert "has no lead" in line
    else:
        assert lead in line and f"wake approve {_TARGET}" in line
