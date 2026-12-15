"""Exercise pickup integration using disposable stores and synthetic reservations."""

import pytest

from agent_board import store_wake
from agent_board.errors import BoardError, StalePickup
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER

CHANNEL = "#ctx-fix"
SHA = "abc1234" + "0" * 33


def test_reserve_sees_current_target_and_unadvanced_deadline_for_both_stages(board):
    store = board.store
    task, _ = board.start()
    request = store.ask(BUILDER, task, "@lead", "Synthetic question")
    store.coordinator_take(OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
    calls = []

    def reserve(db, pickup_id, wake_stage, target, now):
        row = db.execute(
            "SELECT target,stage,next_due,wake_due FROM pickups WHERE id=?", (pickup_id,),
        ).fetchone()
        calls.append((wake_stage, target, now, tuple(row)))
        return wake_stage

    board.clock.advance(120)
    assert store.pickup_due(reserve=reserve).jobs == ("W",)
    board.clock.advance(480)
    batch = store.pickup_due(reserve=reserve)
    assert (batch.jobs, batch.nudges) == (("1",), 1)
    assert calls == [
        ("W", OBSERVER, 220, (OBSERVER, 0, 220, 220)),
        ("1", OBSERVER, 700, (OBSERVER, 0, 700, 700)),
    ]
    assert store._db.execute(
        "SELECT stage,next_due,wake_due FROM pickups WHERE request_id=?", (int(request.id[2:]),),
    ).fetchone()[:] == (1, 1900, None)


def test_reused_receipt_reaches_newly_nudged_members_without_resetting_delivery(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    original = store.pickup(REVIEWER, request.id)
    store.ack(BUILDER, [original.id])
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    store.task_assign(COORDINATOR, task, reviewer=REVIEWER)
    board.clock.advance(1800)
    assert store.pickup_due().nudges == 1
    assert original.id not in {event.id for event in store.inbox(COORDINATOR)}

    replay = store.pickup(REVIEWER, request.id, commit=SHA)
    assert replay == original
    assert replay.id in {event.id for event in store.inbox(COORDINATOR)}
    assert replay.id not in {event.id for event in store.inbox(BUILDER)}
    assert replay.id not in {event.id for event in store.inbox(REVIEWER)}
    assert replay.id not in {event.id for event in store.inbox(OBSERVER)}
    receipt_count = store._db.execute(
        "SELECT count(*) FROM events WHERE type='pickup' AND cause=?", (int(request.id[2:]),),
    ).fetchone()[0]
    assert receipt_count == 1

    store.ack(COORDINATOR, [original.id])
    before = store._db.total_changes
    assert store.pickup(REVIEWER, request.id) == replay
    assert store._db.total_changes == before
    assert replay.id not in {event.id for event in store.inbox(COORDINATOR)}


def test_replay_waits_for_review_resume_before_satisfying_returning_reviewer(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    original = store.pickup(REVIEWER, request.id)
    decision = board.question(task, claim)
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    store.task_assign(COORDINATOR, task, reviewer=REVIEWER)
    assert [row.request for row in store.open_pickups(REVIEWER, CHANNEL) if row.paused] == [request.id]

    with pytest.raises(StalePickup):
        store.pickup(REVIEWER, request.id, commit="def1234" + "0" * 33)
    assert store.pickup(REVIEWER, request.id, commit=SHA) == original
    assert any(row.request == request.id for row in store.open_pickups(REVIEWER, CHANNEL))

    store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    assert store.pickup(REVIEWER, request.id, commit=SHA) == original
    assert all(row.request != request.id for row in store.open_pickups(REVIEWER, CHANNEL))


def test_reassign_redelivers_current_review_and_parent_copy_during_owner_pause(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    decision = board.question(task, claim)
    parent = store.join("review-parent", "claude", channels=[CHANNEL], team="claude")
    helper = store.join("new-reviewer", "claude", parent=parent).name
    store.task_assign(COORDINATOR, task, reviewer=helper)

    pickup, = [row for row in store.open_pickups(helper, CHANNEL) if row.request == request.id]
    assert pickup.target == helper and pickup.paused
    assert request.id in {event.id for event in store.inbox(helper)}
    assert request.id in {event.id for event in store.inbox(parent.name)}
    assert store._db.execute(
        "SELECT for_agent FROM parent_copies WHERE event_id=? AND parent=?",
        (int(request.id[2:]), parent.name),
    ).fetchone()[0] == helper
    with pytest.raises(StalePickup):
        store.pickup(helper, request.id, commit=SHA)

    store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    assert store.pickup(helper, request.id, commit=SHA).cause == request.id


def test_reassign_does_not_redeliver_old_review_while_paused_for_fixes(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    store.verdict(REVIEWER, task, SHA, "findings", "Address the fixture finding", cause=request.id)
    board.question(task, claim)
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)

    assert request.id not in {event.id for event in store.inbox(OBSERVER)}


def test_failed_due_update_rolls_back_nudge_and_reservation(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    with store._write():
        store._db.execute(
            """CREATE TEMP TRIGGER ignore_due_update BEFORE UPDATE OF stage ON pickups
               BEGIN SELECT RAISE(IGNORE); END""",
        )

    def reserve(db, pickup_id, stage, target, now):
        db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,'reserved')",
            (pickup_id, stage, target, now),
        )
        return "synthetic-job"

    board.clock.advance(600)
    batch = store.pickup_due(reserve=reserve)
    assert (batch.processed, batch.nudges, batch.jobs) == (1, 0, ())
    assert store._db.execute("SELECT count(*) FROM pickup_nudges").fetchone()[0] == 0
    assert store._db.execute("SELECT count(*) FROM wake_attempts").fetchone()[0] == 0
    assert store._db.execute(
        "SELECT stage,next_due FROM pickups WHERE request_id=?", (int(request.id[2:]),),
    ).fetchone()[:] == (0, 1000)
    assert all(event.type != "pickup.nudge" for event in store.inbox(COORDINATOR))


@pytest.mark.parametrize(
    ("first_due", "retry_succeeds", "extra_retry"),
    [(600, True, True), (600, False, True), (1600, False, False)],
    ids=["fails-then-succeeds", "fails-twice", "retry-would-reach-stage-two"],
)
def test_stage_one_reserve_failure_keeps_escalation_and_bounds_wake_retry(
    board, first_due, retry_succeeds, extra_retry,
):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, SHA)
    armed_at = board.clock.now()
    calls = []

    def reserve(db, pickup_id, stage, target, now):
        if stage == "W":
            raise RuntimeError("synthetic initial callback failure")
        calls.append((stage, now - armed_at))
        db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,'reserved')",
            (pickup_id, stage, target, now),
        )
        if len(calls) == 1 or not retry_succeeds:
            raise RuntimeError("synthetic callback failure")
        return "synthetic-job"

    def tick(elapsed):
        board.clock.advance(armed_at + elapsed - board.clock.now())
        return store.pickup_due(reserve=reserve)

    assert tick(120).nudges == 0
    first = tick(first_due)
    assert (first.nudges, first.jobs) == (1, ())
    assert store._db.execute("SELECT count(*) FROM wake_attempts").fetchone()[0] == 0
    if extra_retry:
        assert (tick(first_due + 299).processed, len(calls)) == (0, 1)
        retry = tick(first_due + 300)
        assert (retry.nudges, retry.jobs) == (0, ("synthetic-job",) if retry_succeeds else ())
        assert tick(first_due + 600).processed == 0
    else:
        assert store._db.execute(
            "SELECT next_due,wake_due FROM pickups WHERE request_id=?", (int(request.id[2:]),),
        ).fetchone()[:] == (armed_at + 1800, None)
    assert tick(1800).nudges == 1
    assert tick(3600).nudges == 1
    assert calls == [("1", first_due)] + ([("1", first_due + 300)] if extra_retry else [])
    nudges = [event for event in store.read_thread(BUILDER, task) if event.type == "pickup.nudge"]
    assert [(event.cause, event.data["stage"], event.created_at - armed_at) for event in nudges] == [
        (request.id, 1, first_due), (request.id, 2, 1800), (request.id, 3, 3600),
    ]


@pytest.mark.parametrize("end_transaction", ["commit", "commit-and-begin", "rollback", "savepoint"])
def test_callback_transaction_control_is_rejected_without_committing(board, end_transaction):
    store = board.store
    task, claim = board.start()
    store.review_request(BUILDER, task, claim.id, SHA)

    def reserve(db, pickup_id, stage, agent, now):
        db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES(?,?,?,?,'reserved')",
            (pickup_id, stage, agent, now),
        )
        if end_transaction == "commit-and-begin":
            db.executescript("COMMIT; BEGIN")
        elif end_transaction == "savepoint":
            db.execute("SAVEPOINT callback_local")
        else:
            getattr(db, end_transaction)()

    board.clock.advance(120)
    with pytest.raises(BoardError, match="wake_transaction_lost"):
        store.pickup_due(reserve=reserve)

    assert not store._db.in_transaction
    assert store._db.execute("SELECT count(*) FROM wake_attempts").fetchone()[0] == 0
    assert store.pickup_due().processed == 1


def test_stage_two_audits_a_pending_stage_one_retry_as_skipped_late(board):
    store = board.store
    task, _ = board.start()
    request = store.ask(REVIEWER, task, f"@{BUILDER}", "Synthetic request")
    calls = []

    def reserve(db, pickup_id, stage, agent, now):
        calls.append(stage)
        raise RuntimeError("synthetic callback failure")

    board.clock.advance(600)
    assert store.pickup_due(reserve=reserve).nudges == 1
    assert calls == ["1"]
    board.clock.advance(1200)
    batch = store.pickup_due(reserve=reserve)
    assert (batch.nudges, batch.jobs) == (1, ())
    assert calls == ["1"]
    attempts = store._db.execute(
        """SELECT w.stage,w.state FROM wake_attempts w JOIN pickups p ON p.id=w.pickup_id
           WHERE p.request_id=?""", (int(request.id[2:]),),
    ).fetchall()
    assert [tuple(row) for row in attempts] == [("1", "skipped_late")]


@pytest.mark.parametrize("first_retry_fails", [False, True])
def test_real_reservation_sees_the_stored_deadline_at_initial_and_retry_wakes(board, first_retry_fails):
    store = board.store
    task, _ = board.start()
    target = store.join("test-wake-target", "codex", channels=[CHANNEL], team="claude")
    with store._write() as now:
        store._db.execute("INSERT INTO board_control(singleton,channel) VALUES (1,?) ON CONFLICT DO NOTHING", (CHANNEL,))
        store_wake.enable(store._db, target.name, target.handle, "11111111-2222-3333-4444-555555555555", now)
        store_wake.approve(store._db, COORDINATOR, target.name, now)
        store_wake.queue_handshake(store._db, target.name, "synthetic-nonce", now)
        assert store_wake.confirm(store._db, target.name, target.handle, "synthetic-nonce", now) == "verified"
    request = store.ask(BUILDER, task, "@test-wake-target", "Synthetic request")
    armed_at = board.clock.now()

    def reserve(db, pickup_id, stage, agent, now):
        reservation = store_wake.reserve(db, pickup_id, stage, agent, now)
        if first_retry_fails and now == armed_at + 600:
            assert reservation is not None
            raise RuntimeError("synthetic failure after writing the reservation")
        return reservation

    board.clock.advance(120)
    initial, = store.pickup_due(reserve=reserve).jobs
    assert isinstance(initial, store_wake.Reservation)
    assert (initial.stage, initial.deadlines.wake_due) == ("W", armed_at + 120)

    board.clock.advance(480)
    stage_one = store.pickup_due(reserve=reserve)
    assert stage_one.nudges == 1
    if first_retry_fails:
        assert stage_one.jobs == ()
        board.clock.advance(300)
        extra = store.pickup_due(reserve=reserve)
        assert extra.nudges == 0
        retry, = extra.jobs
    else:
        retry, = stage_one.jobs
    assert isinstance(retry, store_wake.Reservation)
    assert (retry.stage, retry.deadlines.wake_due) == ("1", armed_at + (900 if first_retry_fails else 600))
    rows = store._db.execute(
        """SELECT w.stage,w.state FROM wake_attempts w JOIN pickups p ON p.id=w.pickup_id
           WHERE p.request_id=? ORDER BY w.id""", (int(request.id[2:]),),
    ).fetchall()
    assert [tuple(row) for row in rows] == [("W", "reserved"), ("1", "reserved")]
