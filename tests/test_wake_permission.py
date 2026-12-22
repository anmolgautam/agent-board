"""A bound Claude chat reports that it waits at a host permission prompt."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import store_migrate, store_wake_dispatch as dispatch
from agent_board import store_wake_permission as permission
from agent_board import store_wake_recovery as recovery
from agent_board.clock import FakeClock
from _wake_recovery import (
    _RECOVERY_THREAD, RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY, wake_recovery as wake_recovery,
)

_AGENT = "wake-chat"
_OTHER = "other-chat"
_HANDLE = "a" * 12
_OTHER_HANDLE = "b" * 12
_BINDING = "13131313-1313-4313-8313-131313131313"
_OTHER_BINDING = "24242424-2424-4424-8424-242424242424"
_KEY = dispatch.BindingKey(_AGENT, 1)


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "permission.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        store_migrate.initialize(db, path, 100)
        clock = FakeClock(100)
        with db:
            db.execute("INSERT INTO channels(channel,git_dir,repo_id) VALUES ('general','fixture.git',?)", ("c" * 32,))
            db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
            for agent, handle, binding in ((_AGENT, _HANDLE, _BINDING), (_OTHER, _OTHER_HANDLE, _OTHER_BINDING)):
                db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'claude','[\"general\"]')", (agent,))
                db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,?)", (agent, handle, f"hash-{agent}"))
                db.execute(
                    """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
                       generation_floor,channel,repo_id,expires_at)
                       VALUES (?,'claude_channel',?,'verified',?,100,1,1,'general',?,1000000.0)""",
                    (agent, binding, handle, "c" * 32),
                )
            db.executemany(
                "INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (?,1,'post',?,'',100,'{}')",
                [(number, None) for number in range(1, 9)],
            )
        yield db, clock


def _state(db, agent=_AGENT):
    row = db.execute("SELECT state FROM wake_dispatch WHERE agent=? AND generation=1", (agent,)).fetchone()
    return None if row is None else row["state"]


def test_report_marks_only_the_callers_current_binding(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
    assert _state(db) == "needs_permission"
    assert _state(db, _OTHER) is None


def test_report_without_prior_delivery_records_the_mark(board):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
    row = db.execute("SELECT * FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone()
    assert (row["generation"], row["state"], row["newest_event_id"], row["retry_at"]) == (
        1, "needs_permission", None, clock.now() + dispatch.PERMISSION_HOLD_SECONDS,
    )


@pytest.mark.parametrize(("handle", "binding"), [
    (_OTHER_HANDLE, _BINDING),       # another chat's session handle
    (_HANDLE, _OTHER_BINDING),       # another agent's binding
    ("c" * 12, _BINDING),            # no such session
    (_HANDLE, "00000000-0000-4000-8000-000000000000"),
])
def test_wrong_identity_is_refused_without_change(board, handle, binding):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        assert not permission.report(db, _AGENT, handle, binding, clock.now())
    assert _state(db) == "queued"
    assert _state(db, _OTHER) is None


@pytest.mark.parametrize("change", [
    "UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL WHERE agent=:agent",
    "UPDATE wake_targets SET thread_uuid='35353535-3535-4535-8535-353535353535' WHERE agent=:agent",
    "UPDATE wake_targets SET state='off' WHERE agent=:agent",
    "UPDATE wake_targets SET expires_at=50.0 WHERE agent=:agent",
    "UPDATE sessions SET ended_at=100 WHERE name=:agent",
    "UPDATE wake_targets SET method='codex_queue' WHERE agent=:agent",
])
def test_stale_or_retired_binding_is_refused(board, change):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        db.execute(change, {"agent": _AGENT})
        assert not permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
    assert _state(db) != "needs_permission"


def test_report_is_idempotent_and_holds_new_notices(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None and dispatch.finish(db, job, "sent", clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        before = dict(db.execute("SELECT * FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert dict(db.execute("SELECT * FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone()) == before
        dispatch.mark(db, _KEY, 3, clock.now())
        assert _state(db) == "needs_permission"
        clock.advance(3600)
        dispatch.release_stalls(db, clock.now())
        assert dispatch.due(db, clock.now()) == []
    assert _state(db) == "needs_permission"


def _report(board: RecoveryBoard) -> bool:
    with board.store._write() as now:
        return permission.report(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def test_no_notice_or_reminder_while_marked_and_status_shows_it(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    sent = len(board.notices)
    assert _report(board)
    board.questions(1)
    for delay in POLICY.retry_delays[:2]:
        board.tick(delay)
        assert board.delivery_state() == "needs_permission"
    board.tick(dispatch.PERMISSION_HOLD_SECONDS - sum(POLICY.retry_delays[:2]) - 1)
    assert len(board.notices) == sent
    assert board.delivery_state() == "needs_permission"
    board.pending_read()
    assert board.delivery_state() != "needs_permission"
    board.tick(POLICY.retry_delays[-1])
    assert len(board.notices) > sent


def test_report_during_an_in_flight_send_withholds_the_notice(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert not dispatch.can_send(db, job, clock.now())
        assert dispatch.finish(db, job, "cancelled", clock.now())
    assert _state(db) == "needs_permission"


def test_pending_read_clears_the_mark(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        recovery.read_completed(db, _AGENT, 1, None, clock.now())
    assert _state(db) == "idle"


def test_clear_entry_releases_only_the_callers_mark(board):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert permission.report(db, _OTHER, _OTHER_HANDLE, _OTHER_BINDING, clock.now())
        assert not permission.clear(db, _AGENT, _OTHER_HANDLE, _BINDING, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
    assert (_state(db), _state(db, _OTHER)) == ("idle", "needs_permission")


def test_clear_offers_work_that_arrived_while_marked(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None and dispatch.finish(db, job, "sent", clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        dispatch.mark(db, _KEY, 4, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        row = db.execute("SELECT * FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone()
        assert (row["state"], row["newest_event_id"], row["retry_at"]) == (
            "queued", 4, clock.now() + dispatch.COALESCE_SECONDS,
        )


def test_a_board_write_by_the_held_agent_clears_a_hook_mark(board):
    db, clock = board
    with db:
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert permission.report(db, _OTHER, _OTHER_HANDLE, _OTHER_BINDING, clock.now())
        dispatch.project_events(db, [3], clock.now(), lambda *_a, **_k: [])
        assert _state(db) == "needs_permission"
        db.execute("INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (9,1,'post',?,'',100,'{}')",
                   (_AGENT,))
        assert dispatch.project_events(db, [9], clock.now(), lambda *_a, **_k: [])
    assert (_state(db), _state(db, _OTHER)) == ("idle", "needs_permission")


def test_a_board_write_keeps_a_hold_the_transport_reported(board):
    # A transport that could not deliver for lack of permission is not fixed by a post.
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(2)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None and dispatch.finish(db, job, "needs_permission", clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        db.execute("INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (9,1,'post',?,'',100,'{}')",
                   (_AGENT,))
        dispatch.project_events(db, [9], clock.now(), lambda *_a, **_k: [])
    assert _state(db) == "needs_permission"
