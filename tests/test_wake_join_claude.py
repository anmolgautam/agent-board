"""A resume, recovery or reclaim must not silently break a Claude chat's channel wake."""

from contextlib import closing
from types import SimpleNamespace

import pytest

from agent_board import api_wake, pickup_runtime, server
from agent_board.store import Store
from agent_board.store_identity import Session
from agent_board.store_wake_binding import binding_status
from agent_board.wake_channel_registry import ChannelRegistry
from conftest import COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401

_BINDING = "11111111-2222-4333-8444-5555555589ab"
_OTHER_BINDING = "22222222-3333-4444-8555-6666666689ab"
_INSTANCE = "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"
_PINNED = {"error": "identity_conflict", "reason": "pinned"}


class _LeaseClock:
    """The registry's monotonic clock, advanced by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def board(monkeypatch, request):
    """A disposable board whose live connector registry and Store the test can reach."""
    lease_clock = _LeaseClock()
    monkeypatch.setattr(pickup_runtime, "ChannelRegistry", lambda: ChannelRegistry(clock=lease_clock))
    captured = []
    real = server._make_runtime

    def make(store, paths, notify):
        runtime = real(store, paths, notify)
        captured.append((store, runtime))
        return runtime

    monkeypatch.setattr(server, "_make_runtime", make)
    http = request.getfixturevalue("http_board")
    store, runtime = captured[0]
    return SimpleNamespace(http=http, store=store, registry=runtime.channels, lease_clock=lease_clock)


def _session(http, name=REVIEWER):
    selector, _, secret = http.tokens[name].partition(".")
    actor, _, handle = selector.partition("@")
    return Session(actor, handle, secret)


def _seed(board, state="verified", name=REVIEWER, binding=_BINDING):
    """Persist a claude_channel row on the agent's live handle in the given state."""
    handle = _session(board.http, name).handle
    with closing(Store(board.http.database, clock=board.http.clock)) as store, store._write() as now:
        approved = None if state == "pending" else COORDINATOR
        generation = 1 if state == "verified" else 0
        expires = now + 7200 if state == "verified" else None
        nonce_until = now + 600 if state == "approved" else None
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at,
               generation,generation_floor,channel,repo_id,expires_at,nonce_until)
               SELECT ?,'claude_channel',?,?,?,?,?,?,?,channel,repo_id,?,? FROM channels WHERE channel=?""",
            (name, binding, state, handle, approved, now, generation, generation, expires, nonce_until, CHANNEL),
        )


def _row(http, name=REVIEWER):
    with closing(Store(http.database, clock=http.clock)) as store, store._read() as now:
        row = store._db.execute(
            "SELECT state,session_handle,generation,expires_at FROM wake_targets WHERE agent=?", (name,),
        ).fetchone()
        if row is None:
            return None
        return row["state"], row["session_handle"], binding_status(row["state"], row["generation"], row["expires_at"], now)


def _sessions(http, name=REVIEWER):
    with closing(Store(http.database, clock=http.clock)) as store, store._read():
        return [tuple(row) for row in store._db.execute(
            "SELECT handle,ended_at IS NULL FROM sessions WHERE name=? ORDER BY rowid", (name,),
        )]


def _resume_body(http, name=REVIEWER, **extra):
    return {"name": name, "kind": "claude", "resume": _session(http, name).handle, "cwd": str(http.repo), **extra}


def _assert_rotated(board, reply, old_handle):
    assert reply.status == 200, (reply.status, reply.data)
    assert reply.data["handle"] != old_handle
    assert _sessions(board.http) == [(old_handle, 0), (reply.data["handle"], 1)]


# --- Lockout: no live lease means no pin, whatever the row says ----------------------------------


@pytest.mark.parametrize("state", ["approved", "verified"])
def test_approved_or_verified_row_without_connector_rotates_and_goes_stale(board, state):
    _seed(board, state)
    old_handle = _session(board.http).handle

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)
    assert _row(board.http) == ("stale", old_handle, "expired")


def test_pending_row_without_connector_rotates_and_never_reads_ready(board, monkeypatch):
    _seed(board, "pending")
    old_handle = _session(board.http).handle
    monkeypatch.setattr(pickup_runtime.PickupRuntime, "enqueue_handshake", lambda *_: True)

    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))

    _assert_rotated(board, reply, old_handle)
    # Same rule as Codex: a never-approved opt-in stays pending, bound to the ended handle.
    assert _row(board.http) == ("pending", old_handle, "awaiting_verification")
    poll = board.http.call("POST", "/wake/channel/next", as_agent=REVIEWER, body={"binding": _BINDING, "instance": _INSTANCE})
    assert poll.status != 200, "The ended handle's connector must not be admitted"
    late = board.http.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": REVIEWER})
    assert late.status != 200 or late.data["handshake"] is None, "A late approval must not hand a handshake to an ended handle"
    assert _row(board.http)[2] != "ready"




def test_re_enabling_from_the_new_handle_still_needs_the_leads_approval(board):
    _seed(board)
    reply = board.http.call("POST", "/join", as_agent=REVIEWER, body=_resume_body(board.http))
    assert reply.status == 200
    board.http.tokens[REVIEWER] = f"{REVIEWER}@{reply.data['handle']}.{reply.data['secret']}"
    # The old binding stays owned by the ended handle; a relaunched terminal sets up a new one.
    fields = {"binding": _OTHER_BINDING, "instance": _INSTANCE}
    lease = api_wake.register_channel(board.store, board.registry, REVIEWER, reply.data["handle"], fields, capacity=8)
    lease.polling = False

    enabled = board.http.ok("POST", "/wake/enable", as_agent=REVIEWER, body={"claude_channel": _OTHER_BINDING})

    assert enabled["state"] == "pending"
    assert _row(board.http) == ("pending", reply.data["handle"], "awaiting_verification")
