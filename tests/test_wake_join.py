"""Verify the Unix join route keeps a live wake window bound to its session."""

from contextlib import closing
from uuid import UUID

import pytest

from agent_board import pickup_runtime, server, store_wake
from agent_board.store import Store
from agent_board.store_identity import RECOVER_QUIET_SECONDS
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli  # noqa: F401


_WAKE_THREAD = str(UUID(int=1))
_OTHER_THREAD = str(UUID(int=2))
_NEW_AGENT = "codex-builder"
_PINNED = {"error": "identity_conflict", "reason": "pinned"}


def _credentials(board):
    selector, _, secret = board.tokens[BUILDER].partition(".")
    _, _, handle = selector.partition("@")
    return handle, secret


def _seed_wake(board, state="verified", *, issue_nonce=True):
    handle, _ = _credentials(board)
    with closing(Store(board.database, clock=board.clock)) as store, store._write() as now:
        store_wake.enable(store._db, BUILDER, handle, _WAKE_THREAD, now)
        if state != "pending":
            store._db.execute(
                "UPDATE wake_targets SET state=?,approved_by=? WHERE agent=?",
                (state, COORDINATOR, BUILDER),
            )
        if state == "approved" and issue_nonce:
            store_wake.queue_handshake(store._db, BUILDER, str(UUID(int=3)), now)
        elif state == "verified":
            store._db.execute(
                "UPDATE wake_targets SET generation=1,generation_floor=1,expires_at=? WHERE agent=?",
                (now + store_wake.BINDING_LEASE_SECONDS, BUILDER),
            )
        return store._db.execute(
            "SELECT coalesce(expires_at,nonce_until) FROM wake_targets WHERE agent=?", (BUILDER,),
        ).fetchone()[0]


def _resume(board, **fields):
    handle, _ = _credentials(board)
    return {"name": BUILDER, "kind": "codex", "resume": handle, "cwd": str(board.repo), **fields}


def _new(board, thread):
    repo = Repository.inspect(board.repo)
    return {"name": _NEW_AGENT, "kind": "codex", "channels": [CHANNEL], "repo": repo.root,
            "git_dir": repo.git_dir, "codex_thread": thread}


def _assert_original_wake_target(board, state):
    handle, _ = _credentials(board)
    assert board.call("GET", "/whoami", as_agent=BUILDER).status == 200
    with closing(Store(board.database, clock=board.clock)) as store, store._read():
        current = store._db.execute(
            "SELECT state,session_handle,thread_uuid,generation FROM wake_targets WHERE agent=?", (BUILDER,),
        ).fetchone()
        assert tuple(current) == (state, handle, _WAKE_THREAD, int(state == "verified"))
        assert store._db.execute(
            "SELECT count(*) FROM sessions WHERE name=?", (BUILDER,),
        ).fetchone()[0] == 1


@pytest.mark.parametrize("state", ["approved", "verified"])
def test_matching_proof_reattaches_without_retiring_the_window(http_board, monkeypatch, state):
    _seed_wake(http_board, state)
    retired = []
    monkeypatch.setattr(server.BoardService, "retire_window", lambda _, session: retired.append(session.name))
    expected_handle, expected_secret = _credentials(http_board)

    body = _resume(http_board, codex_thread=_WAKE_THREAD, op_key="reattach")
    for _ in range(2):
        result = http_board.call("POST", "/join", as_agent=BUILDER, body=body)
        status = result.status
        assert status == 200
        assert result.data.get("name") == BUILDER
        unchanged = (result.data.get("handle"), result.data.get("secret")) == (expected_handle, expected_secret)
        assert unchanged, "Reattachment and its retry must use the existing session"
    assert retired == []
    _assert_original_wake_target(http_board, state)


@pytest.mark.parametrize("fields", [{}, {"codex_thread": _OTHER_THREAD}], ids=["missing", "different"])
def test_pinned_window_refuses_missing_or_different_thread_with_proof(http_board, fields):
    _seed_wake(http_board)

    refused = http_board.call("POST", "/join", as_agent=BUILDER, body=_resume(http_board, **fields))

    status = refused.status
    assert status == 409
    pinned = refused.data == _PINNED
    assert pinned, "The refusal may contain only the fixed code and reason"
    _assert_original_wake_target(http_board, "verified")


def test_new_join_refuses_the_pinned_thread_and_accepts_another_window(http_board):
    _seed_wake(http_board)

    refused = http_board.call("POST", "/join", unix=True, body=_new(http_board, _WAKE_THREAD))
    status = refused.status
    assert status == 409
    pinned = refused.data == _PINNED
    assert pinned, "The refusal may contain only the fixed code and reason"
    joined = http_board.call("POST", "/join", unix=True, body=_new(http_board, _OTHER_THREAD))
    status = joined.status
    assert status == 200
    assert joined.data.get("name") == _NEW_AGENT
    _assert_original_wake_target(http_board, "verified")


def test_same_thread_without_board_proof_cannot_reattach(http_board):
    _seed_wake(http_board)

    result = http_board.call("POST", "/join", unix=True, body=_resume(http_board, codex_thread=_WAKE_THREAD))

    status = result.status
    assert status == 400
    safe_refusal = result.data == {"error": "invalid_input"}
    assert safe_refusal
    _assert_original_wake_target(http_board, "verified")


def test_ordinary_resume_still_rotates_and_retires_the_unpinned_window(http_board, monkeypatch):
    retired = []
    monkeypatch.setattr(server.BoardService, "retire_window", lambda _, session: retired.append(session.name))
    original, _ = _credentials(http_board)

    result = http_board.call("POST", "/join", as_agent=BUILDER, body=_resume(http_board))

    status = result.status
    assert status == 200
    rotated = result.data.get("handle") != original
    assert rotated
    assert retired == [BUILDER]


def _assert_recovered(board):
    original, _ = _credentials(board)
    result = board.call("POST", "/join", as_agent=BUILDER, body=_resume(board, recover=True))
    status = result.status
    assert status == 200
    assert result.data.get("name") == BUILDER
    rotated = result.data.get("handle") != original
    assert rotated, "Recovery must issue a fresh window"
    with closing(Store(board.database, clock=board.clock)) as store, store._read():
        closed = store._db.execute(
            "SELECT end_reason FROM sessions WHERE name=? AND handle=?", (BUILDER, original),
        ).fetchone()[0]
        assert closed == "replaced"
        state, wake_handle = store._db.execute(
            "SELECT state,session_handle FROM wake_targets WHERE agent=?", (BUILDER,),
        ).fetchone()
        assert wake_handle == original, "A recovered session must not inherit the old wake binding"
    return state


@pytest.mark.parametrize("state", ["approved", "verified"])
def test_expired_wake_pin_allows_quiet_recovery_and_stales_the_binding(http_board, state):
    deadline = _seed_wake(http_board, state)
    http_board.clock.advance(deadline - http_board.clock.now())

    assert _assert_recovered(http_board) == "stale"


def test_expired_pin_does_not_block_a_new_window_on_its_thread(http_board):
    deadline = _seed_wake(http_board)
    http_board.clock.advance(deadline - http_board.clock.now())

    joined = http_board.call("POST", "/join", unix=True, body=_new(http_board, _WAKE_THREAD))

    status = joined.status
    assert status == 200
    assert joined.data.get("name") == _NEW_AGENT
    _assert_original_wake_target(http_board, "verified")


@pytest.mark.parametrize("state", ["pending", "approved"])
def test_unapproved_request_or_approval_without_nonce_does_not_pin(http_board, state):
    _seed_wake(http_board, state, issue_nonce=False)
    http_board.clock.advance(RECOVER_QUIET_SECONDS + 1)

    _assert_recovered(http_board)


def test_late_approval_after_pending_window_is_replaced_cannot_dispatch(http_board, monkeypatch):
    _seed_wake(http_board, "pending")
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write():
        store._db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES(1,?)", (CHANNEL,))
    http_board.clock.advance(RECOVER_QUIET_SECONDS + 1)
    enqueued = []
    monkeypatch.setattr(pickup_runtime.PickupRuntime, "enqueue_handshake", lambda *_: enqueued.append(True))
    _assert_recovered(http_board)

    result = http_board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})

    assert result["handshake"] is None
    assert enqueued == []
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._read():
        binding = store._db.execute(
            "SELECT generation,nonce_until FROM wake_targets WHERE agent=?", (BUILDER,),
        ).fetchone()
        assert tuple(binding) == (0, None)
        assert store._db.execute("SELECT count(*) FROM wake_attempts WHERE agent=?", (BUILDER,)).fetchone()[0] == 0


@pytest.mark.parametrize("state", ["approved", "verified"])
def test_quiet_recovery_still_refuses_a_current_wake_pin(http_board, state):
    deadline = _seed_wake(http_board, state)
    http_board.clock.advance(deadline - http_board.clock.now() - 1)

    refused = http_board.call("POST", "/join", as_agent=BUILDER, body=_resume(http_board, recover=True))

    status = refused.status
    assert status == 409
    pinned = refused.data == _PINNED
    assert pinned
    _assert_original_wake_target(http_board, state)


def test_pinned_join_hint_names_the_channel_lead_escape(cli, http_board):
    _seed_wake(http_board)
    handle, _ = _credentials(http_board)

    result = cli.call(BUILDER, "join", BUILDER, "--resume", handle, "--kind", "codex")

    assert result.returncode == 2
    assert "identity_conflict" in result.stderr
    assert "channel lead" in result.stderr and "board wake disable NAME" in result.stderr


def test_authorized_channel_lead_disables_the_lost_chat_before_recovery(cli, http_board):
    _seed_wake(http_board)
    http_board.clock.advance(RECOVER_QUIET_SECONDS + 1)
    denied = http_board.call("POST", "/wake/disable", as_agent=REVIEWER, body={"agent": BUILDER})
    assert denied.status == 403
    disabled = cli.data(COORDINATOR, "wake", "disable", BUILDER)

    assert disabled == {"agent": BUILDER, "state": "off", "approval": "revoked"}
    assert _assert_recovered(http_board) == "off"
