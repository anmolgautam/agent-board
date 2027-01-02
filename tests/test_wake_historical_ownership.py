"""Recover open duties without moving a historical reminder's attempt."""

import pytest

from _wake_recovery import RecoveryBoard, wake_recovery as wake_recovery
from agent_board import store_wake_dispatch as dispatch


@pytest.mark.parametrize("read_before_archive", [False, True], ids=["unread", "received"])
@pytest.mark.parametrize("wake_recovery", ["codex_queue", "claude_channel"], indirect=True)
def test_reconcile_retains_historical_attempt_owner_and_selects_the_schedule(wake_recovery: RecoveryBoard, read_before_archive):
    from agent_board import store_wake_recovery as recovery

    board = wake_recovery
    first, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    attempt = board.notices[0][1]
    read_at = None
    if read_before_archive:
        board.clock.advance(1)
        assert board.page().ids == (first.id,)
        read_at = board.clock.now()
    with board.store._write() as now:
        db = board.store._db
        owner_id = db.execute("SELECT reminder_id FROM wake_reminder_sends WHERE attempt_id=?", (attempt.attempt_id,)).fetchone()[0]
        # Model an ended historical reminder whose covered duty is still open.
        # Reconciliation must not reuse its attempt. An unread duty keeps the old
        # schedule; a later independent receipt keeps the original read-time policy.
        db.execute("UPDATE wake_reminders SET state='settled',ended_at=?,step=1,transport_retries=1,due_at=? WHERE id=?",
                   (now, now + recovery.delays(board.method)[1], owner_id))
        snapshot = tuple(db.execute("SELECT * FROM wake_reminders WHERE id=?", (owner_id,)).fetchone())
        timing = (tuple(db.execute("SELECT baseline_at,due_at,step,transport_retries FROM wake_reminders WHERE id=?",
                                   (owner_id,)).fetchone()) if read_at is None else
                  (read_at, read_at + recovery.delays(board.method)[0], 0, 0))
    board.restart()
    board.tick(30)
    with board.store._read():
        db = board.store._db
        active = db.execute("SELECT id,through_event_id,baseline_at,due_at,step,transport_retries FROM wake_reminders "
                            "WHERE state IN ('queued','sent')").fetchone()
        assert active is not None and active[0] != owner_id and active[1] == int(first.id[2:])
        assert tuple(active)[2:] == timing
        active_id = active[0]
        assert tuple(db.execute("SELECT * FROM wake_reminders WHERE id=?", (owner_id,)).fetchone()) == snapshot
        assert [tuple(row) for row in db.execute("SELECT attempt_id,reminder_id FROM wake_reminder_sends")] == [(attempt.attempt_id, owner_id)]
    board.restart()
    board.tick(30)
    assert len(board.notices) == board.charged() == 1
    with board.store._read():
        assert board.store._db.execute("SELECT id FROM wake_reminders WHERE state IN ('queued','sent')").fetchone()[0] == active_id


@pytest.mark.parametrize("wake_recovery", ["codex_queue", "claude_channel"], indirect=True)
def test_historical_attempt_does_not_own_fresh_unsubmitted_read_work(wake_recovery: RecoveryBoard):
    from agent_board import store_wake_recovery as recovery

    board = wake_recovery
    first, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    attempt = board.notices[0][1]
    board.resolve(first)
    board.clock.advance(30)
    newer, = board.questions(1)
    # Record the bound read independently of the watch to exercise its adoption
    # path with an already-owned historical attempt in this disposable store.
    assert board.record_forward_receipt(int(newer.id[2:]))
    read_at = board.clock.now()
    with board.store._write() as now:
        db = board.store._db
        owner_id = db.execute("SELECT reminder_id FROM wake_reminder_sends WHERE attempt_id=?", (attempt.attempt_id,)).fetchone()[0]
        snapshot = tuple(db.execute("SELECT * FROM wake_reminders WHERE id=?", (owner_id,)).fetchone())
        assert recovery.watch(db, board.key.agent, board.key.generation, "general", board.method,
                              attempt.attempt_id, int(newer.id[2:]), now)
        active = db.execute("SELECT id,through_event_id,baseline_at,due_at,step FROM wake_reminders "
                            "WHERE state IN ('queued','sent')").fetchone()
        assert active is not None and active[0] != owner_id
        assert tuple(active)[1:] == (int(newer.id[2:]), read_at, read_at + recovery.delays(board.method)[0], 0)
        assert tuple(db.execute("SELECT * FROM wake_reminders WHERE id=?", (owner_id,)).fetchone()) == snapshot
        assert [tuple(row) for row in db.execute("SELECT attempt_id,reminder_id FROM wake_reminder_sends")] == [(attempt.attempt_id, owner_id)]
    board.restart()
    board.tick(recovery.delays(board.method)[0] - 1)
    assert len(board.notices) == board.charged() == 1
    board.tick(1)
    assert [(job.event_id, count) for _, job, count in board.notices] == [(int(first.id[2:]), 1), (int(newer.id[2:]), 1)]
    assert board.charged() == 2
