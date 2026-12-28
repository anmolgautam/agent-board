"""A permission hold is bounded and released by every way a chat can leave its prompt."""

from contextlib import closing
import sqlite3

import pytest

from agent_board import api_wake, store_migrate, store_wake_dispatch as dispatch
from agent_board import store_wake_permission as permission
from agent_board.clock import FakeClock
from agent_board.wake_channel_registry import LEASE_SECONDS, ChannelRegistry
from _wake_recovery import (
    _RECOVERY_THREAD, RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY, wake_recovery as wake_recovery,
)

_AGENT = "wake-chat"
_HANDLE = "a" * 12
_BINDING = "13131313-1313-4313-8313-131313131313"
_KEY = dispatch.BindingKey(_AGENT, 1)
_HOLD = dispatch.PERMISSION_HOLD_SECONDS
_FIRST = "aaaaaaaa-1111-4111-8111-111111111111"
_SECOND = "bbbbbbbb-2222-4222-8222-222222222222"


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "bound.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        store_migrate.initialize(db, path, 100)
        clock = FakeClock(100)
        with db:
            db.execute("INSERT INTO channels(channel,git_dir,repo_id) VALUES ('general','fixture.git',?)", ("c" * 32,))
            db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','room','leads')")
            db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'claude','[\"general\"]')", (_AGENT,))
            db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,'hash-chat')", (_AGENT, _HANDLE))
            db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
                   generation_floor,channel,repo_id,expires_at)
                   VALUES (?,'claude_channel',?,'verified',?,100,1,1,'general',?,1000000.0)""",
                (_AGENT, _BINDING, _HANDLE, "c" * 32),
            )
            db.executemany(
                "INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (?,1,'post',NULL,'',100,'{}')",
                [(number,) for number in range(1, 9)],
            )
        yield db, clock


def _row(db):
    return db.execute("SELECT * FROM wake_dispatch WHERE agent=?", (_AGENT,)).fetchone()


def _sent(db, clock, event=1):
    assert dispatch.mark(db, _KEY, event, clock.now())
    clock.advance(dispatch.COALESCE_SECONDS)
    job = dispatch.begin(db, _KEY, clock.now())
    assert job is not None and dispatch.finish(db, job, "sent", clock.now())


def test_hold_carries_a_deadline_refreshed_by_each_report_and_drops_the_lease(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(dispatch.COALESCE_SECONDS)
        assert dispatch.begin(db, _KEY, clock.now()) is not None
        assert _row(db)["lease_until"] is not None
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        row = _row(db)
        assert (row["state"], row["retry_at"], row["lease_until"]) == ("needs_permission", clock.now() + _HOLD, None)
        clock.advance(600)
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _row(db)["retry_at"] == clock.now() + _HOLD


def test_expired_hold_is_released_by_the_sweep_and_a_transport_hold_is_not(board):
    db, clock = board
    with db:
        _sent(db, clock)
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        dispatch.mark(db, _KEY, 4, clock.now())
        clock.advance(_HOLD - 1)
        assert not dispatch.timers_due(db, clock.now())
        dispatch.release_expired_holds(db, clock.now())
        assert _row(db)["state"] == "needs_permission"
        clock.advance(1)
        assert dispatch.timers_due(db, clock.now())
        dispatch.release_expired_holds(db, clock.now())
        row = _row(db)
        assert (row["state"], row["newest_event_id"]) == ("queued", 4)
        # A hold the transport reported has no deadline and keeps its existing contract.
        db.execute("UPDATE wake_dispatch SET state='needs_permission',retry_at=NULL WHERE agent=?", (_AGENT,))
        clock.advance(10 * _HOLD)
        assert not dispatch.timers_due(db, clock.now())
        dispatch.release_expired_holds(db, clock.now())
        assert _row(db)["state"] == "needs_permission"


def test_clear_does_not_reoffer_work_already_advertised(board):
    db, clock = board
    with db:
        _sent(db, clock, 3)
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        row = _row(db)
        assert (row["state"], row["retry_at"], row["notified_event_id"]) == ("idle", None, 3)


def test_report_between_notice_write_and_finish_keeps_the_notice_recorded(board):
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 2, clock.now())
        clock.advance(dispatch.COALESCE_SECONDS)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None and dispatch.mark_emitting(db, job, clock.now())
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert dispatch.finish(db, job, "sent", clock.now())
        row = _row(db)
        assert (row["state"], row["notified_event_id"], row["sent_at"]) == ("needs_permission", 2, clock.now())
        assert permission.clear(db, _AGENT, _HANDLE, _BINDING, clock.now())
        assert _row(db)["state"] == "idle"  # No second notice for the same event.


def test_method_filter_refuses_a_non_channel_binding_with_the_same_id(board):
    db, clock = board
    with db:
        db.execute("DELETE FROM wake_targets WHERE agent=?", (_AGENT,))
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
               generation_floor,channel,repo_id,expires_at)
               VALUES (?,'codex_queue',?,'verified',?,100,1,1,'general',?,1000000.0)""",
            (_AGENT, _BINDING, _HANDLE, "c" * 32),
        )
        assert dispatch.binding(db, _KEY, clock.now()) is not None
        assert not permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())


def _report(board: RecoveryBoard) -> bool:
    with board.store._write() as now:
        return permission.report(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def _clear(board: RecoveryBoard) -> bool:
    with board.store._write() as now:
        return permission.clear(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def test_lost_clear_resumes_notices_and_reminders_after_the_bound(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    sent = len(board.notices)
    assert _report(board)
    newer = board.questions(3)
    elapsed = 0
    while elapsed < _HOLD - 60:
        board.tick(60)
        elapsed += 60
    assert len(board.notices) == sent
    assert board.delivery_state() == "needs_permission"
    board.tick(120)
    board.tick(dispatch.COALESCE_SECONDS)
    assert len(board.notices) == sent + 1
    assert board.notices[-1][1].event_id == int(newer[-1].id[2:])
    assert board.delivery_state() != "needs_permission"
    for _ in range(24 * 60):
        board.tick(60)
    assert len(board.notices) > sent + 1  # The 2/10/30 reminders run again.


def test_stop_or_write_release_starts_the_read_quiet_period(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    sent = len(board.notices)
    assert _report(board)
    board.tick(15 * 60)
    assert _clear(board)
    board.tick(1)
    assert len(board.notices) == sent
    board.tick(POLICY.read_quiet)
    assert len(board.notices) == sent + 1


def test_a_new_connector_instance_releases_the_hold(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    now = [0.0]
    channels = ChannelRegistry(clock=lambda: now[0])
    window = board.window

    def register(instance: str):
        values = {"binding": _RECOVERY_THREAD, "instance": instance}
        return api_wake.register_channel(board.store, channels, window.name, window.handle, values, capacity=4)

    def held() -> bool:
        with board.store._read():
            row = board.store._db.execute("SELECT state FROM wake_dispatch WHERE agent=?", (window.name,)).fetchone()
        return row is not None and row[0] == "needs_permission"

    first = register(_FIRST)
    first.polling = False
    assert _report(board)
    now[0] += 1
    register(_FIRST).polling = False  # The same process polling again is not a relaunch.
    assert held()
    now[0] += LEASE_SECONDS + 1  # The old process died; its lease lapsed.
    register(_SECOND)
    assert not held()


def _advance(board: RecoveryBoard, seconds: int) -> None:
    for _ in range(seconds // 60):
        board.tick(60)


def test_stalled_status_also_says_a_permission_prompt_is_open(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    _advance(board, POLICY.stall_after + 60)
    assert board.delivery_state() == "stalled"
    assert _report(board)
    assert board.delivery_state() == "stalled_(permission_prompt_open)"
    assert _clear(board)
    assert board.delivery_state() == "stalled"


def test_needs_owner_status_also_says_a_permission_prompt_is_open(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    _advance(board, sum(POLICY.retry_delays) + 120)
    assert board.needs_owner()
    assert _report(board)
    assert board.delivery_state() == "needs_owner_(permission_prompt_open)"
    assert _clear(board)
    assert board.needs_owner()


def test_a_hold_alone_still_reads_needs_permission(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    assert _report(board)
    assert board.delivery_state() == "needs_permission"


def _channel_rig(board: RecoveryBoard):
    now = [0.0]
    channels = ChannelRegistry(clock=lambda: now[0])
    window = board.window

    def register(instance: str):
        values = {"binding": _RECOVERY_THREAD, "instance": instance}
        return api_wake.register_channel(board.store, channels, window.name, window.handle, values, capacity=4)

    def held() -> bool:
        with board.store._read():
            row = board.store._db.execute("SELECT state FROM wake_dispatch WHERE agent=?", (window.name,)).fetchone()
        return row is not None and row[0] == "needs_permission"

    return now, register, held


def test_a_refused_competing_connector_leaves_the_hold(wake_recovery: RecoveryBoard) -> None:
    from agent_board.errors import InvalidTransition

    _now, register, held = _channel_rig(wake_recovery)
    register(_FIRST)  # The chat's own connector is still polling.
    assert _report(wake_recovery)
    with pytest.raises(InvalidTransition):
        register(_SECOND)
    assert held()


def test_a_refused_invalid_instance_leaves_the_hold(wake_recovery: RecoveryBoard) -> None:
    from agent_board.errors import InvalidInput

    _now, register, held = _channel_rig(wake_recovery)
    register(_FIRST).polling = False
    assert _report(wake_recovery)
    with pytest.raises(InvalidInput):
        register("not-a-connector-instance")
    assert held()


def test_a_write_clears_a_hook_hold_after_an_old_transport_hold_was_read(board):
    # The hook hold is told apart by its deadline, not by attempt history.
    db, clock = board
    with db:
        assert dispatch.mark(db, _KEY, 1, clock.now())
        clock.advance(dispatch.COALESCE_SECONDS)
        job = dispatch.begin(db, _KEY, clock.now())
        assert job is not None and dispatch.finish(db, job, "needs_permission", clock.now())
        assert dispatch.receipt(db, _AGENT, _HANDLE, 1, clock.now())
        assert _row(db)["state"] == "idle"
        assert permission.report(db, _AGENT, _HANDLE, _BINDING, clock.now())
        db.execute("INSERT INTO events(id,thread_id,type,author,state,created_at,data) VALUES (9,1,'post',?,'',100,'{}')",
                   (_AGENT,))
        dispatch.project_events(db, [9], clock.now(), lambda *_a, **_k: [])
        assert _row(db)["state"] == "idle"


def test_a_failed_release_after_admission_keeps_the_lease_and_logs_a_code(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    now, register, held = _channel_rig(wake_recovery)
    register(_FIRST).polling = False
    assert _report(wake_recovery)
    now[0] += LEASE_SECONDS + 1

    def fail(*_args: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(permission, "clear", fail)
    caplog.set_level(logging.WARNING)
    lease = register(_SECOND)
    assert lease.instance == _SECOND and lease.polling
    assert held()  # The hold's own deadline still bounds it.
    assert "wake_permission_release_failed" in caplog.text and "locked" not in caplog.text
