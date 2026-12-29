"""Wake approval across projects on a disposable board."""

from argparse import Namespace
from contextlib import closing
import sys

import pytest

from agent_board import cli, cli_lifecycle, cli_pickup
from agent_board.errors import NotAllowed
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from conftest import COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board


_PROJECT = "tracelight-test"
_PROJECT_LEAD = "project-lead"
_TARGET = "project-builder"
_PEER = "project-peer"
_OTHER_LEAD = "elsewhere-lead"
_BOUND_THREAD = "11111111-2222-3333-4444-5555555589ab"


@pytest.fixture
def pending_wake(http_board, monkeypatch):
    """Register a pending wake for a test window belonging only to another project."""
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        for name, kind, channel in (
            (_PROJECT_LEAD, "claude", _PROJECT),
            (_TARGET, "codex", _PROJECT),
            (_PEER, "codex", _PROJECT),
            (_OTHER_LEAD, "claude", "elsewhere-test"),
        ):
            session = store.join(name, kind, channels=[channel])
            Paths().save_session(session)
            http_board.tokens[name] = f"{session.name}@{session.handle}.{session.secret}"
        store.lead_take(_PROJECT_LEAD, _PROJECT)
        store.lead_take(_OTHER_LEAD, "elsewhere-test")
        with store._write():
            store._db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", (CHANNEL,))

    queued = []

    def enqueue(_runtime, reservation):
        queued.append(reservation)
        return True

    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", enqueue)
    enabled = http_board.ok("POST", "/wake/enable", as_agent=_TARGET, body={"codex_thread": _BOUND_THREAD})
    assert enabled["state"] == "pending"
    assert queued == []
    return http_board, queued


def test_wrong_project_lead_gets_control_channel_and_cannot_approve(pending_wake):
    board, queued = pending_wake
    refused = board.call("POST", "/wake/approve", as_agent=_PROJECT_LEAD, body={"agent": _TARGET})
    assert (refused.status, refused.data) == (403, {"error": "not_allowed", "control_channel": CHANNEL})
    for actor in (_TARGET, _PEER, REVIEWER, _OTHER_LEAD):
        refused = board.call("POST", "/wake/approve", as_agent=actor, body={"agent": _TARGET})
        assert (refused.status, refused.data) == (403, {"error": "not_allowed", "reason": "wake_not_approver"})
    for target in (_PEER, "missing-agent"):
        refused = board.call("POST", "/wake/approve", as_agent=_PROJECT_LEAD, body={"agent": target})
        assert (refused.status, refused.data) == (403, {"error": "not_allowed", "reason": "wake_not_approver"})
    assert queued == []
    assert board.ok("GET", "/wake", as_agent=_TARGET)["wake"] == "pending"


def test_cli_routes_approval_and_shutdown_refusals_differently(pending_wake, monkeypatch, capsys):
    board, queued = pending_wake
    selector = board.tokens[_PROJECT_LEAD].split(".", 1)[0]
    monkeypatch.chdir(board.repo)
    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "wake", "approve", _TARGET.upper()])
    assert cli.main() == 3
    response = capsys.readouterr()
    assert response.out == ""
    assert response.err == (
        f"not_allowed Ask the lead of control channel {CHANNEL} to run "
        f"board --as LEAD@HANDLE wake approve {_TARGET} with their own selector and the owner's consent. "
        f"The owner can run board wake approve {_TARGET} in their own terminal.\n"
    )

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "down"])
    assert cli.main() == 3
    assert capsys.readouterr().err == f"not_allowed Ask the lead of the control channel {CHANNEL} to shut down the board.\n"
    assert queued == []


def test_approval_refusal_does_not_echo_an_invalid_target():
    unvalidated = "worker\n&& other-command"
    args = Namespace(command="wake", action="approve", name=unvalidated)
    hint = cli_pickup.error_hint(args, NotAllowed(control_channel=CHANNEL))
    assert hint is not None
    assert "wake approve NAME" in hint
    assert "other-command" not in hint


def test_control_lead_approves_once_and_target_window_confirms(pending_wake):
    board, queued = pending_wake
    # The control lead records approval after receiving owner consent in this scenario.
    result = board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": _TARGET})
    assert result == {"agent": _TARGET, "state": "approved", "handshake": "queued"}
    job, = queued
    assert job.agent == _TARGET
    assert board.ok("GET", "/wake", as_agent=_TARGET)["wake"] == "approved"

    replay = board.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": _TARGET})
    assert (replay.status, replay.data) == (403, {"error": "not_allowed", "reason": "wake_not_pending"})
    confirmed = board.ok("POST", "/wake/confirm", as_agent=_TARGET, body={"nonce": job.nonce})
    assert confirmed == {"agent": _TARGET, "state": "verified"}
    refused = board.call("POST", "/wake/approve", as_agent=_PROJECT_LEAD, body={"agent": _TARGET})
    assert (refused.status, refused.data) == (403, {"error": "not_allowed", "reason": "wake_not_approver"})
    view = board.ok("GET", "/wake", as_agent=_TARGET)
    assert view["wake"] == "verified" and view["thread"] == "…89ab"
    assert queued == [job]
