"""Verify the Unix join route keeps a live wake window bound to its session."""

from contextlib import closing
from uuid import UUID

import pytest

from agent_board import server, store_wake
from agent_board.store import Store
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board  # noqa: F401


_WAKE_THREAD = str(UUID(int=1))
_OTHER_THREAD = str(UUID(int=2))
_NEW_AGENT = "codex-builder"
_PINNED = {"error": "identity_conflict", "reason": "pinned"}


def _credentials(board):
    selector, _, secret = board.tokens[BUILDER].partition(".")
    _, _, handle = selector.partition("@")
    return handle, secret


def _seed_wake(board, state="verified"):
    handle, _ = _credentials(board)
    with closing(Store(board.database, clock=board.clock)) as store, store._write() as now:
        store_wake.enable(store._db, BUILDER, handle, _WAKE_THREAD, now)
        if state != "pending":
            store._db.execute(
                "UPDATE wake_targets SET state=?,approved_by=? WHERE agent=?",
                (state, COORDINATOR, BUILDER),
            )
        if state == "verified":
            store._db.execute(
                "UPDATE wake_targets SET generation=1,generation_floor=1,expires_at=? WHERE agent=?",
                (now + store_wake.BINDING_LEASE_SECONDS, BUILDER),
            )


def _resume(board, **fields):
    handle, _ = _credentials(board)
    return {"name": BUILDER, "kind": "codex", "resume": handle, "cwd": str(board.repo), **fields}


def _new(board, thread):
    repo = Repository.inspect(board.repo)
    return {"name": _NEW_AGENT, "kind": "codex", "channels": [CHANNEL], "repo": repo.root,
            "git_dir": repo.git_dir, "codex_thread": thread}


def _assert_live_pin(board, state):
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


@pytest.mark.parametrize("state", ["pending", "approved", "verified"])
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
    _assert_live_pin(http_board, state)


@pytest.mark.parametrize("fields", [{}, {"codex_thread": _OTHER_THREAD}], ids=["missing", "different"])
def test_pinned_window_refuses_missing_or_different_thread_with_proof(http_board, fields):
    _seed_wake(http_board)

    refused = http_board.call("POST", "/join", as_agent=BUILDER, body=_resume(http_board, **fields))

    status = refused.status
    assert status == 409
    pinned = refused.data == _PINNED
    assert pinned, "The refusal may contain only the fixed code and reason"
    _assert_live_pin(http_board, "verified")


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
    _assert_live_pin(http_board, "verified")


def test_same_thread_without_board_proof_cannot_reattach(http_board):
    _seed_wake(http_board)

    result = http_board.call("POST", "/join", unix=True, body=_resume(http_board, codex_thread=_WAKE_THREAD))

    status = result.status
    assert status == 400
    safe_refusal = result.data == {"error": "invalid_input"}
    assert safe_refusal
    _assert_live_pin(http_board, "verified")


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
