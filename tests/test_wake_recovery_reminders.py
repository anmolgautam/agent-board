"""Recovery contracts for lost and unfinished wake deliveries."""

from itertools import pairwise
from pathlib import Path
import sqlite3

import pytest

from agent_board import store_wake_dispatch as dispatch
from _wake_recovery import (
    RecoveryBoard, WAKE_RECOVERY_PAGE, WAKE_RECOVERY_POLICY as POLICY, WAKE_RECOVERY_TIMING as TIMING, WAKE_RECOVERY_TURN,
    wake_recovery as wake_recovery,
)


def test_lost_send_then_new_work_is_recovered_after_restart(wake_recovery: RecoveryBoard) -> None:
    original, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert [(job.event_id, count) for _, job, count in wake_recovery.notices] == [(int(original.id[2:]), 1)]

    newer, = wake_recovery.questions(1)
    wake_recovery.restart()
    wake_recovery.tick(POLICY.retry_delays[0])

    assert [job.event_id for _, job, _ in wake_recovery.notices[1:]] == [int(newer.id[2:])], (
        "The newer duty needs a notice despite a lost earlier send"
    )
    assert newer.id in wake_recovery.page().ids


def test_due_claude_reminder_and_new_forward_work_share_one_channel_write(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    first, second = board.read_initial(2)
    initial_receipt = int(second.id[2:])
    start = board.clock.now()
    first_due, second_due, _ = POLICY.retry_delays
    board.clock.advance(first_due - dispatch.COALESCE_SECONDS)
    newer, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    board.tick()  # Another worker is allowed to run immediately after settlement.

    new_id = int(newer.id[2:])
    assert [(job.event_id, count) for _, job, count in board.notices[1:]] == [(new_id, 3)]
    assert board.charged() == 2  # Initial delivery and the combined delivery.
    assert board.receipt_mark() == initial_receipt
    assert live_reminders(board) == [(new_id, "sent", start + second_due)]
    board.restart()
    board.tick(second_due - first_due - 1)
    assert len(board.notices) == 2
    board.tick(1)
    assert [(job.event_id, count) for _, job, count in board.notices[2:]] == [(new_id, 3)]
    assert board.page().ids == (newer.id, first.id, second.id)


def test_bounded_claude_reminder_keeps_uncovered_forward_duty_prompt(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    older = board.questions(WAKE_RECOVERY_TURN)
    board.tick(dispatch.COALESCE_SECONDS)
    cursor = None
    for _ in range(0, len(older), WAKE_RECOVERY_PAGE):
        cursor = board.page(cursor).cursor
    assert board.receipt_mark() == int(older[-1].id[2:])
    board.clock.advance(POLICY.retry_delays[0] - dispatch.COALESCE_SECONDS)
    newer, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)

    _, job, count = board.notices[-1]
    assert (job.event_id, count, job.reminder_notice_id) == (int(newer.id[2:]), 1, None)
    board.tick()
    assert board.notices[-1][1].event_id == int(older[-1].id[2:])
    assert board.notices[-1][2] == WAKE_RECOVERY_TURN


def test_read_unanswered_questions_receive_a_reminder_without_new_events(wake_recovery: RecoveryBoard) -> None:
    original = wake_recovery.read_initial(3)
    received, read_at = wake_recovery.receipt_mark(), wake_recovery.latest_read_time()
    before = wake_recovery.event_total()
    assert received == int(original[-1].id[2:])

    wake_recovery.tick(max(POLICY.retry_delays[0], POLICY.read_quiet))

    assert [count for _, _, count in wake_recovery.notices] == [3, 3], "Open, already-read questions need a reminder"
    first, reminder = (notice[1] for notice in wake_recovery.notices)
    assert wake_recovery.notice_id(reminder) != wake_recovery.notice_id(first)
    assert wake_recovery.receipt_mark() == received
    assert wake_recovery.latest_read_time() == read_at
    assert wake_recovery.event_total() == before
    assert wake_recovery.page().ids == tuple(event.id for event in original)
    assert wake_recovery.receipt_mark() == received
    assert wake_recovery.latest_read_time() > read_at


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_codex_queue_skips_the_two_minute_reminder(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.read_initial()
    started = wake_recovery.clock.now()
    for deadline in POLICY.codex_retry_delays:
        wake_recovery.tick(started + deadline - wake_recovery.clock.now())
        assert len(wake_recovery.notices) == 1
        wake_recovery.page()


def test_pickup_holds_reminders_for_thirty_minutes_only_once(wake_recovery: RecoveryBoard) -> None:
    question, = wake_recovery.read_initial()
    pickup = wake_recovery.store.pickup(wake_recovery.window.name, question.id)

    wake_recovery.tick(POLICY.retry_delays[0])
    assert len(wake_recovery.notices) == 1, "A just-picked-up duty must not be interrupted"
    wake_recovery.tick(POLICY.pickup_hold - POLICY.retry_delays[0] - TIMING.tick)
    assert wake_recovery.store.pickup(wake_recovery.window.name, question.id).id == pickup.id
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(2 * TIMING.tick)

    assert len(wake_recovery.notices) == 2, "An idempotent pickup must not renew the one-time hold"
    assert wake_recovery.notices[-1][1].event_id == int(question.id[2:])


def test_claim_settles_the_assignment_and_leaves_the_question_eligible(
    wake_recovery: RecoveryBoard, git_root: Path,
) -> None:
    task, question = wake_recovery.assigned_task_with_question()
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert [count for _, _, count in wake_recovery.notices] == [2]
    assert wake_recovery.page().ids == (task.id, question.id)

    claim = wake_recovery.claim(task, git_root)
    wake_recovery.tick(POLICY.retry_delays[0] - TIMING.tick)
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(2 * TIMING.tick)

    assert claim.lease_until is not None and claim.lease_until > wake_recovery.clock.now()
    assert [count for _, _, count in wake_recovery.notices] == [2, 1], (
        "A live claim settles the assignment while the separate open question still needs a reminder"
    )
    assert wake_recovery.page().ids == (question.id,)


def test_resolving_the_last_duty_after_reservation_keeps_the_host_silent(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    question, = wake_recovery.questions(1)
    resolved = wake_recovery.after_next_reservation(monkeypatch, lambda: wake_recovery.resolve(question))
    wake_recovery.tick(dispatch.COALESCE_SECONDS)

    assert resolved, "The question must resolve after the worker's lease commits"
    assert not wake_recovery.notices, "A completed duty must not reach the transport"
    assert wake_recovery.charged() == 0


@pytest.mark.parametrize("phase", ["after-schedule", "after-lease"])
def test_resolving_read_duties_before_reminder_emission_is_free(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    questions = wake_recovery.read_initial(3)
    before = wake_recovery.charged()
    ready = wake_recovery.schedule(POLICY.retry_delays[0] + TIMING.tick)
    assert wake_recovery.key in ready, "Already-read open duties require an actual reminder candidate"

    def resolve_all() -> None:
        for question in questions:
            wake_recovery.resolve(question)

    if phase == "after-lease":
        resolved = wake_recovery.after_next_reservation(monkeypatch, resolve_all)
    else:
        resolve_all()
        resolved = [True]
    wake_recovery.deliver(wake_recovery.key)

    assert resolved
    assert len(wake_recovery.notices) == 1, "The now-empty reminder must not reach the transport"
    assert wake_recovery.charged() == before, "A cancelled reminder must leave its budget slot free"


@pytest.mark.parametrize("progress", [True, False], ids=["answer-with-arrival", "status-only"])
def test_only_progress_on_advertised_work_restarts_the_reminder_schedule(
    wake_recovery: RecoveryBoard, progress: bool,
) -> None:
    first, _ = wake_recovery.read_initial(2)
    early, following, _ = POLICY.retry_delays
    started = wake_recovery.clock.now()
    wake_recovery.tick(early + TIMING.tick)
    assert len(wake_recovery.notices) == 2, "The initial reminder is needed before testing a schedule reset"
    wake_recovery.page()
    wake_recovery.tick(started + following - TIMING.tick - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == 2
    if progress:
        newer, = wake_recovery.questions(1)
        wake_recovery.resolve(first)
        assert newer.id in wake_recovery.page().ids
        # This scenario treats the scan that observes completed work as the new schedule origin.
        wake_recovery.tick()
        wake_recovery.tick(early - TIMING.tick)
        assert len(wake_recovery.notices) == 2, "The previous deadline must not survive progress on the advertised items"
        wake_recovery.tick(2 * TIMING.tick)
    else:
        wake_recovery.store.post(wake_recovery.window.name, first.task_id, "Unrelated status update")
        wake_recovery.tick(2 * TIMING.tick)
    assert len(wake_recovery.notices) == 3, "Only progress restarts the reminder schedule"
    assert wake_recovery.notices[-1][2] == 2


@pytest.mark.parametrize("keep_reading", [False, True], ids=["quiet-period", "delay-cap"])
def test_pending_reads_delay_reminders_for_a_bounded_time(
    wake_recovery: RecoveryBoard, keep_reading: bool,
) -> None:
    wake_recovery.read_initial()
    started = wake_recovery.clock.now()
    first_due = started + POLICY.retry_delays[0]
    interval = POLICY.read_quiet // 2
    wake_recovery.tick(first_due - interval - started)
    wake_recovery.pending_read()
    assert wake_recovery.latest_read_time() == wake_recovery.clock.now()
    release = first_due + (POLICY.max_read_delay if keep_reading else interval)
    if keep_reading:
        while wake_recovery.clock.now() + interval < release:
            wake_recovery.tick(interval)
            wake_recovery.pending_read()
            assert wake_recovery.latest_read_time() == wake_recovery.clock.now()
    wake_recovery.tick(release - TIMING.tick - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == 1, "A recent authenticated pending read should still hold the reminder"
    wake_recovery.tick(2 * TIMING.tick)
    assert len(wake_recovery.notices) == 2, "Read activity must not extend the reminder past the configured limit"


@pytest.mark.parametrize(
    "read_after_reminder",
    [
        pytest.param(False, id="earlier-receipt"),
        pytest.param(True, id="later-read"),
    ],
)
def test_only_a_read_after_the_reminder_settles_it(wake_recovery: RecoveryBoard, read_after_reminder: bool) -> None:
    question, = wake_recovery.read_initial()
    forward, earlier = wake_recovery.receipt_mark(), wake_recovery.latest_read_time()
    started = wake_recovery.clock.now()
    early, following, _ = POLICY.retry_delays
    wake_recovery.tick(early + TIMING.tick)
    assert len(wake_recovery.notices) == 2, "A separate reminder must exist before a receipt can settle it"
    reminder = wake_recovery.notice_id(wake_recovery.notices[-1][1])
    if read_after_reminder:
        wake_recovery.clock.advance(TIMING.tick)
        assert wake_recovery.page().ids == (question.id,)
        assert wake_recovery.latest_read_time() > earlier
    else:
        wake_recovery.record_forward_receipt(forward, when=earlier)
    assert wake_recovery.receipt_mark() == forward
    wake_recovery.tick(started + following + TIMING.tick - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == 3
    next_notice = wake_recovery.notice_id(wake_recovery.notices[-1][1])
    assert (next_notice != reminder) == read_after_reminder


def test_permission_hold_suppresses_reminders_until_cleared(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.send_outcome = "needs_permission"
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert wake_recovery.delivery_state() == "needs_permission"
    wake_recovery.tick(POLICY.retry_delays[0] + TIMING.tick)
    assert len(wake_recovery.notices) == 1, "The board knows it is waiting on permission"
    wake_recovery.clear_permission_hold()
    assert wake_recovery.delivery_state() != "needs_permission"
    wake_recovery.tick(POLICY.read_quiet - TIMING.tick)
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(TIMING.tick)
    assert len(wake_recovery.notices) == 2, "An explicit resolution should let the board offer still-owed work"


@pytest.mark.parametrize("observation", ["reminder", "owner", "stall", "picked-up-stall"])
def test_unrelated_posts_do_not_prevent_reminders_or_owner_visibility(
    wake_recovery: RecoveryBoard, observation: str,
) -> None:
    question, = wake_recovery.read_initial()
    started = wake_recovery.clock.now()
    deadline = {
        "reminder": started + POLICY.retry_delays[0],
        "owner": started + POLICY.retry_delays[-1] + TIMING.scan_interval,
        "stall": question.created_at + POLICY.stall_after,
        "picked-up-stall": question.created_at + POLICY.stall_after,
    }[observation]
    picked_up = False
    while wake_recovery.clock.now() + TIMING.status_interval < deadline:
        wake_recovery.store.post(wake_recovery.window.name, question.task_id, "Unrelated status update")
        wake_recovery.tick(TIMING.status_interval)
        if observation == "picked-up-stall" and not picked_up and wake_recovery.clock.now() >= deadline - POLICY.pickup_hold // 2:
            wake_recovery.store.pickup(wake_recovery.window.name, question.id)
            picked_up = True

    wake_recovery.tick(deadline - TIMING.tick - wake_recovery.clock.now())
    if observation.endswith("stall"):
        assert not wake_recovery.stall_visible(), "The independent alarm must wait for the stall deadline"
    wake_recovery.tick(2 * TIMING.tick)

    if observation == "reminder":
        assert len(wake_recovery.notices) == 2, "A status post must not shift the first reminder deadline"
    elif observation == "owner":
        assert wake_recovery.needs_owner(), "Escalation must be visible before the stall alarm deadline"
    else:
        if observation == "picked-up-stall":
            assert picked_up
        assert wake_recovery.stall_visible(), "The independent stall alarm must be visible at sixty minutes"


def test_unfinished_duty_reminder_uses_a_distinct_send_without_advancing_receipt(wake_recovery: RecoveryBoard) -> None:
    (question,) = wake_recovery.read_initial()
    earlier = wake_recovery.latest_read_time()
    mark = wake_recovery.receipt_mark()
    wake_recovery.tick(POLICY.retry_delays[0])
    assert [job.event_id for _, job, _ in wake_recovery.notices] == [int(question.id[2:])] * 2
    assert wake_recovery.notices[0][1].attempt_id != wake_recovery.notices[1][1].attempt_id
    assert wake_recovery.receipt_mark() == mark
    assert wake_recovery.latest_read_time() == earlier


def test_permission_hold_keeps_stall_visible_until_same_bound_pull(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.send_outcome = "needs_permission"
    (question,) = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    wake_recovery.store.post(wake_recovery.window.name, question.task_id, "still holding")
    wake_recovery.doorbells.seen(wake_recovery.window)
    wake_recovery.tick(question.created_at + POLICY.stall_after - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == 1
    assert wake_recovery.delivery_state() == "stalled_(permission_prompt_open)"


def test_scheduler_adopts_an_unfinished_pre_recovery_dispatch(wake_recovery: RecoveryBoard) -> None:
    (question,) = wake_recovery.read_initial()
    # Simulate an upgraded v15 board: its forward receipt and send history exist,
    # but an old process could never have written a recovery schedule.
    with wake_recovery.store._write():
        wake_recovery.store._db.execute("DELETE FROM wake_reminders")
    wake_recovery.restart()
    wake_recovery.tick(POLICY.retry_delays[0])
    assert [job.event_id for _, job, _ in wake_recovery.notices] == [int(question.id[2:])] * 2


@pytest.mark.parametrize("late", [280, 880])
def test_late_permission_clear_starts_a_fresh_quiet_period(wake_recovery: RecoveryBoard, late: int) -> None:
    wake_recovery.send_outcome = "needs_permission"
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    wake_recovery.tick(POLICY.retry_delays[0] + late)
    wake_recovery.clear_permission_hold()
    wake_recovery.tick(POLICY.read_quiet - 1)
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(1)
    assert len(wake_recovery.notices) == 2


def test_overdue_reminders_keep_the_gaps_after_pickup_hold(wake_recovery: RecoveryBoard) -> None:
    question, = wake_recovery.read_initial()
    wake_recovery.store.pickup(wake_recovery.window.name, question.id)
    wake_recovery.tick(POLICY.pickup_hold)
    for index, (earlier, later) in enumerate(pairwise(POLICY.retry_delays), 2):
        assert len(wake_recovery.notices) == index
        wake_recovery.tick(later - earlier - 1)
        assert len(wake_recovery.notices) == index
        wake_recovery.tick(1)
    assert len(wake_recovery.notices) == 4


def test_empty_bound_pull_clears_permission_without_forward_receipt(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.send_outcome = "needs_permission"
    question, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    wake_recovery.resolve(question)
    assert wake_recovery.delivery_state() == "needs_permission"
    assert wake_recovery.page().ids == ()
    assert wake_recovery.delivery_state() != "needs_permission"
    assert wake_recovery.receipt_mark() is None


def test_stale_reminder_offer_id_cannot_lease_a_replacement(wake_recovery: RecoveryBoard) -> None:
    from dataclasses import replace
    from agent_board import store_wake_recovery as recovery

    wake_recovery.read_initial()
    wake_recovery.clock.advance(POLICY.retry_delays[0])
    with wake_recovery.store._write() as now:
        db = wake_recovery.store._db
        args = (db, wake_recovery.key.agent, wake_recovery.key.generation)
        offer = recovery.offer(*args, "general", wake_recovery.method, now)
        assert offer is not None
        assert recovery.lease(*args, replace(offer, reminder_id=offer.reminder_id + 1), now, now + 20) is None
        assert recovery.lease(*args, offer, now, now + 20) is not None


def test_retention_starts_when_the_reminder_ends_and_prunes_one_batch(wake_recovery: RecoveryBoard) -> None:
    from agent_board import store_wake_recovery as recovery

    question, = wake_recovery.read_initial()
    # Model a long-running, renewed binding without expiring the fixture session.
    with wake_recovery.store._write() as now:
        wake_recovery.store._db.execute("UPDATE wake_reminders SET baseline_at=?", (now - recovery.RETENTION - 1,))
        wake_recovery.store._db.execute("UPDATE wake_dispatch_attempts SET at=?", (now - recovery.RETENTION - 1,))
    wake_recovery.resolve(question)
    db = wake_recovery.store._db
    with wake_recovery.store._write() as now:
        recovery.prune(db, now, 2)
        dispatch.prune(db, now)
        assert db.execute("SELECT count(*) FROM wake_reminder_sends").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM wake_reminders WHERE state='settled'").fetchone()[0] == 1
        db.execute(
            """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state,ended_at)
               SELECT agent,generation,through_event_id,open_count,baseline_at,due_at,step,state,ended_at FROM wake_reminders"""
        )
        db.execute(
            """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state,ended_at)
               SELECT agent,generation,through_event_id,open_count,baseline_at,due_at,step,state,ended_at FROM wake_reminders"""
        )
        db.execute(
            """INSERT INTO wake_reminders(agent,generation,through_event_id,open_count,baseline_at,due_at,step,state)
               SELECT agent,generation,through_event_id,open_count,baseline_at,due_at,step,'queued' FROM wake_reminders LIMIT 1"""
        )
        for expected in (2, 0):
            recovery.prune(db, now + recovery.RETENTION, 2)
            assert db.execute("SELECT count(*) FROM wake_reminders WHERE state='settled'").fetchone()[0] == expected
        assert db.execute("SELECT count(*) FROM wake_reminders WHERE state='queued'").fetchone()[0] == 1


def test_status_posts_do_not_recount_each_bindings_open_work(wake_recovery: RecoveryBoard, monkeypatch) -> None:
    from agent_board import store_actions

    question, = wake_recovery.read_initial()
    calls = []
    count = store_actions.recovery_counts

    def record(*args):
        calls.append(1)
        return count(*args)

    monkeypatch.setattr(store_actions, "recovery_counts", record)
    wake_recovery.store.post(wake_recovery.window.name, question.task_id, "A status update")
    assert calls == []
    wake_recovery.resolve(question)
    assert calls


@pytest.mark.parametrize("read_first", [False, True], ids=["unreceived", "received"])
@pytest.mark.parametrize("closure", ["answer", "ack", "ack_all"])
def test_resolved_advertised_duty_releases_next_forward_notice(wake_recovery: RecoveryBoard, read_first: bool, closure: str) -> None:
    board = wake_recovery
    if closure == "answer":
        advertised, = board.questions(1)
    else:
        task = board.store.create_task(board.sender, "general", "Replies", team="codex")
        ask = board.store.ask(board.window.name, task.task_id, board.sender, "Fixture")
        advertised = board.store.answer(board.sender, ask.data["question_id"], "Fixture reply")
    board.tick(dispatch.COALESCE_SECONDS)
    assert board.notices[-1][1].event_id == int(advertised.id[2:])
    if read_first:
        assert advertised.id in board.page().ids
    mark = board.receipt_mark()
    board.clock.advance(10)
    if closure == "answer":
        board.resolve(advertised)
    elif closure == "ack_all":
        assert board.store.ack_all(board.window.name, event_types=["question.answer"]) == 1
    else:
        assert board.store.ack(board.window.name, [advertised.id]) == 1
    with board.store._read():
        active = board.store._db.execute("SELECT count(*) FROM wake_reminders WHERE state IN ('queued','sent')").fetchone()[0]
    assert active == 0, "Resolution must retire its own reminder atomically"
    followup, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert [job.event_id for _, job, _ in board.notices] == [int(event.id[2:]) for event in (advertised, followup)]
    assert board.receipt_mark() == mark


def notices(board: RecoveryBoard, start: float) -> list[tuple[float, int, int, bool]]:
    return [(when - start, job.event_id, count, job.reminder_notice_id is not None) for when, job, count in board.notices]


def live_reminders(board: RecoveryBoard) -> list[tuple[int, str, float]]:
    with board.store._read():
        return [tuple(row) for row in board.store._db.execute(
            "SELECT through_event_id,state,due_at FROM wake_reminders WHERE state IN ('queued','sent') ORDER BY id",
        )]


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
@pytest.mark.parametrize("received", [False, True], ids=["unreceived", "received"])
def test_resolved_notice_does_not_delay_new_forward_work(wake_recovery: RecoveryBoard, received: bool) -> None:
    board = wake_recovery
    (original,) = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    start = board.clock.now()
    old_number = int(original.id.removeprefix("e-"))
    assert notices(board, start) == [(0, old_number, 1, False)]
    if received:
        assert board.page().ids == (original.id,)

    board.clock.advance(10)
    board.resolve(original)
    old_live_after_resolution = live_reminders(board)
    (later,) = board.questions(1)
    new_number = int(later.id.removeprefix("e-"))
    for offset in (12, 20, 135, 630, 1860, 3710):
        board.tick(start + offset - board.clock.now())
    observed = notices(board, start)
    first_new_notice = next((when for when, number, _, reminder in observed if number == new_number and not reminder), None)
    assert first_new_notice == 10 + dispatch.COALESCE_SECONDS
    assert not any(when > 10 and number == old_number for when, number, _, _ in observed)
    assert not old_live_after_resolution


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
@pytest.mark.parametrize("cause", ["pickup-hold", "restart-and-read"])
def test_overdue_reminders_keep_normal_spacing(wake_recovery: RecoveryBoard, cause: str) -> None:
    board = wake_recovery
    (original,) = board.read_initial()
    start = board.clock.now()
    number = int(original.id.removeprefix("e-"))
    if cause == "pickup-hold":
        board.store.pickup(board.window.name, original.id)
        offset = POLICY.pickup_hold
    else:
        board.restart()
        offset = 2100
    board.tick(offset)
    if cause == "restart-and-read":
        assert board.page().ids == (original.id,)
    board.tick(1)
    first_window = notices(board, start)
    approved = POLICY.codex_retry_delays if board.method == "codex_queue" else POLICY.retry_delays
    earlier = offset + 1
    next_at = offset
    for first, second in pairwise(approved):
        next_at += second - first
        for checkpoint in (next_at - 1, next_at):
            board.tick(checkpoint - earlier)
            earlier = checkpoint
    observed = notices(board, start)
    expected = [(0, number, 1, False)] + [
        (offset + due - approved[0], number, 1, True) for due in approved
    ]
    if board.method == "codex_queue":
        expected = expected[:1]
    assert first_window == expected[:2]
    assert observed == expected


def test_duty_resolved_during_initial_host_call_releases_the_forward_gate(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    (original,) = board.questions(1)
    board.on_send = lambda _: board.resolve(original)
    board.tick(dispatch.COALESCE_SECONDS)
    assert live_reminders(board) == []
    board.on_send = lambda _: None
    (later,) = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert [job.event_id for _, job, _ in board.notices] == [int(event.id[2:]) for event in (original, later)]
    assert board.receipt_mark() is None


def _sent_range(board: RecoveryBoard) -> tuple[str, int]:
    with board.store._read():
        return tuple(board.store._db.execute(
            "SELECT state,notified_event_id FROM wake_dispatch WHERE agent=?", (board.window.name,),
        ).fetchone())


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
def test_partially_resolved_advertised_range_remains_sent(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    first, second = board.questions(2)
    board.tick(dispatch.COALESCE_SECONDS)
    board.resolve(first)
    assert _sent_range(board) == ("sent", int(second.id[2:]))
    assert [row[0] for row in live_reminders(board)] == [int(second.id[2:])]
    assert board.receipt_mark() is None


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
def test_new_duty_already_waiting_at_resolution_gets_a_forward_notice(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    (original,) = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    start = board.clock.now()
    board.clock.advance(8)
    (waiting,) = board.questions(1)
    board.clock.advance(2)
    board.resolve(original)
    board.tick()
    assert notices(board, start) == [(0, int(original.id[2:]), 1, False), (10, int(waiting.id[2:]), 1, False)]
    assert board.receipt_mark() is None


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
def test_resolving_an_older_reminder_preserves_a_newer_sent_range(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    (original,) = board.read_initial()
    (newer,) = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert [job.event_id for _, job, _ in board.notices] == [int(event.id[2:]) for event in (original, newer)]
    assert [row[0] for row in live_reminders(board)] == [int(original.id[2:])]
    board.resolve(original)
    assert _sent_range(board) == ("sent", int(newer.id[2:]))
    assert board.receipt_mark() == int(original.id[2:])


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
@pytest.mark.parametrize("nested", [False, True], ids=["self", "nested-helper"])
def test_bulk_ack_releases_a_sent_range_without_an_active_reminder(wake_recovery: RecoveryBoard, nested: bool) -> None:
    board = wake_recovery
    recipient = board.window
    if nested:
        middle = board.store.join("middle", "codex", parent=board.window)
        recipient = board.store.join("leaf", "codex", parent=middle)
    task = board.store.create_task(board.sender, "general", "Replies", team="codex")
    ask = board.store.ask(recipient.name, task.task_id, board.sender, "Fixture")
    answer = board.store.answer(board.sender, ask.data["question_id"], "Fixture reply")
    board.tick(dispatch.COALESCE_SECONDS)
    with board.store._write() as now:
        # A migrated v15 send has no reminder row until the recovery scan adopts it.
        board.store._db.execute("UPDATE wake_reminders SET state='settled',ended_at=? WHERE state='sent'", (now,))
    assert _sent_range(board) == ("sent", int(answer.id[2:])) and not live_reminders(board)
    (waiting,) = board.questions(1)
    assert board.store.ack_all(recipient.name, event_types=["question.answer"]) == 1
    board.tick(dispatch.COALESCE_SECONDS)
    assert [job.event_id for _, job, _ in board.notices] == [int(answer.id[2:]), int(waiting.id[2:])]
    assert board.receipt_mark() is None


@pytest.mark.parametrize("wake_recovery", ["claude_channel", "codex_queue"], indirect=True)
@pytest.mark.parametrize("resolve", ["answer", "ack", "ack_all"])
@pytest.mark.parametrize("nested", [False, True], ids=["self", "nested-helper"])
def test_completion_before_scheduler_adoption_releases_the_next_notice(wake_recovery: RecoveryBoard, resolve: str, nested: bool) -> None:
    board = wake_recovery
    (earlier,) = board.read_initial()
    recipient = board.window
    if nested:
        middle = board.store.join("middle", "codex", parent=board.window)
        recipient = board.store.join("leaf", "codex", parent=middle)
    task = board.store.create_task(board.sender, "general", "Recovery timeline", team="codex")
    if resolve == "answer":
        advertised = board.store.ask(board.sender, task.task_id, recipient.name, "Fixture")
    else:
        asked = board.store.ask(recipient.name, task.task_id, board.sender, "Fixture")
        advertised = board.store.answer(board.sender, asked.data["question_id"], "Fixture reply")
    board.tick(dispatch.COALESCE_SECONDS)
    board.resolve(earlier)
    assert _sent_range(board) == ("sent", int(advertised.id[2:]))
    assert not live_reminders(board)
    board.clock.advance(60)
    if resolve == "answer":
        board.store.answer(recipient.name, advertised.data["question_id"], "Resolved")
    elif resolve == "ack":
        assert board.store.ack(recipient.name, [advertised.id]) == 1
    else:
        assert board.store.ack_all(recipient.name, event_types=["question.answer"]) == 1
    (later,) = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert [job.event_id for _, job, _ in board.notices] == [int(e.id[2:]) for e in (earlier, advertised, later)]
    assert board.receipt_mark() == int(earlier.id[2:])


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
@pytest.mark.parametrize("confirmed", [True, False])
def test_codex_submitted_duty_survives_read_stop_and_manual_resume(wake_recovery, confirmed):
    from agent_board.wake_codex import ConfirmedEnqueue

    board = wake_recovery
    board.send_outcome = ConfirmedEnqueue("00000000-0000-7000-8000-000000000010") if confirmed else "uncertain"
    question, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    assert board.page().ids == (question.id,)
    board.restart()
    assert board.delivery_state() == ("Awaiting_pickup" if confirmed else "Delivery_unconfirmed")
    before = board.event_total()
    board.tick(POLICY.codex_retry_delays[0])
    board.tick(1200)
    assert len(board.notices) == 1
    assert board.event_total() == before + 1
    assert board.page().ids == (question.id,)
    board.store.pickup(board.window.name, question.id)
    board.resolve(question)
    assert board.page().ids == ()


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_distinct_new_codex_ranges_charge_the_budget_without_reannouncing_old_work(wake_recovery):
    board = wake_recovery
    expected = []
    for _ in range(3):
        event, = board.questions(1)
        expected.append(int(event.id[2:]))
        board.tick(dispatch.COALESCE_SECONDS)
    assert len(board.notices) == 2
    board.tick(60)
    board.tick(600)
    board.tick(1800)
    assert [(job.event_id, count) for _, job, count in board.notices] == [(number, 1) for number in expected]


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_partial_resolution_never_resubmits_the_remaining_covered_duty(wake_recovery):
    board = wake_recovery
    first, second = board.read_initial(2)
    board.resolve(first)
    board.tick(POLICY.codex_retry_delays[0])
    board.tick(1800)
    assert len(board.notices) == 1
    assert board.page().ids == (second.id,)


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_old_submitted_range_keeps_receipt_until_its_last_duty_resolves(wake_recovery):
    from agent_board.wake_codex import ConfirmedEnqueue

    board = wake_recovery
    board.send_outcome = ConfirmedEnqueue("00000000-0000-7000-8000-000000000010")
    first, = board.read_initial()
    later, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    board.resolve(first)
    assert board.page().ids == (later.id,)
    # A user can renew a binding throughout a long-lived duty.
    board.clock.advance(6 * 86400)
    board.page()
    board.clock.advance(2 * 86400)
    with board.store._write() as now:
        dispatch.prune(board.store._db, now)
        row = board.store._db.execute(
            "SELECT native_item_id FROM wake_dispatch_attempts WHERE event_id=?", (int(later.id[2:]),),
        ).fetchone()
    assert row is not None and row[0] == board.send_outcome.item_id


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_coordinator_deadline_is_from_the_possible_send_after_a_definite_failure(wake_recovery):
    board = wake_recovery
    board.send_outcome = "failed"
    question, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    board.send_outcome = "uncertain"
    board.tick(5)
    before = board.event_total()
    board.tick(POLICY.codex_retry_delays[0] - 1)
    assert board.event_total() == before
    board.tick(1)
    assert board.event_total() == before + 1
    board.tick(60)
    with board.store._read():
        rows = board.store._db.execute(
            "SELECT a.state,a.coordinator_notice_id,e.cause FROM wake_dispatch_attempts a LEFT JOIN events e "
            "ON e.id=a.coordinator_notice_id ORDER BY a.id"
        ).fetchall()
    assert [row["state"] for row in rows] == ["failed", "uncertain"]
    assert rows[0]["coordinator_notice_id"] is None
    assert rows[1]["coordinator_notice_id"] and rows[1]["cause"] == int(question.id[2:])
    assert board.event_total() == before + 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
@pytest.mark.parametrize("picked", [1, 2])
def test_notice_requires_a_still_open_unpicked_duty_in_the_submitted_range(wake_recovery, picked):
    board = wake_recovery
    questions = board.read_initial(2)
    board.clock.advance(10)
    for question in questions[:picked]:
        board.store.pickup(board.window.name, question.id)
    before = board.event_total()
    board.tick(POLICY.codex_retry_delays[0])
    assert board.event_total() == before + (picked == 1)
    assert len(board.notices) == 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_two_submitted_ranges_each_post_one_independent_notice(wake_recovery):
    board = wake_recovery
    first, = board.read_initial()
    board.clock.advance(100)
    second, = board.questions(1)
    board.tick(dispatch.COALESCE_SECONDS)
    before = board.event_total()
    board.tick(500)
    assert board.event_total() == before + 1
    board.tick(100)
    assert board.event_total() == before + 2
    with board.store._read():
        causes = board.store._db.execute("SELECT cause FROM events WHERE type='post' AND author IS NULL ORDER BY id").fetchall()
    assert [r[0] for r in causes] == [int(q.id[2:]) for q in (first, second)]


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_notice_failure_rolls_back_only_its_target_and_retries_next_maintenance(wake_recovery, caplog):
    board = wake_recovery
    board.read_initial()
    other = board.store.join("second-reader", "codex", channels=["general"])
    with board.store._write():
        board.store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
               generation_floor,channel,repo_id,expires_at) SELECT ?,method,?,state,?,set_at,generation,
               generation_floor,channel,repo_id,expires_at FROM wake_targets WHERE agent=?""",
            (other.name, "00000000-0000-7000-8000-000000000020", other.handle, board.window.name),
        )
    task = board.store.create_task(board.sender, "general", "Independent notice", team="codex")
    board.store.ask(board.sender, task.task_id, other.name, "Fixture")
    board.tick(dispatch.COALESCE_SECONDS)
    board.clock.advance(POLICY.codex_retry_delays[0])
    before = board.event_total()
    with board.store._write():
        board.store._db.execute("""CREATE TEMP TRIGGER fault_notice BEFORE UPDATE OF coordinator_notice_id
                                  ON wake_dispatch_attempts WHEN NEW.agent='recovery-window' BEGIN SELECT raise(ABORT,'synthetic fault'); END""")
        board.store._db.execute("UPDATE wake_dispatch SET state='sent',retry_at=0")
    board.schedule()
    assert board.event_total() == before + 1
    assert "wake_coordinator_notice_failed" in caplog.text and "synthetic fault" not in caplog.text
    with board.store._write():
        assert board.store._db.execute("SELECT state FROM wake_dispatch").fetchone()[0] == "queued"
        board.store._db.execute("DROP TRIGGER fault_notice")
    board.schedule(30)
    assert board.event_total() == before + 2


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
@pytest.mark.parametrize("fault_mode", ["ABORT", "ROLLBACK"])
def test_reconcile_integrity_failure_rolls_back_safely_and_recovers_after_restart(wake_recovery: RecoveryBoard, caplog, fault_mode):
    board = wake_recovery
    first, = board.questions(1)
    other = board.store.join("second-reader", "codex", channels=["general"])
    with board.store._write():
        board.store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
               generation_floor,channel,repo_id,expires_at) SELECT ?,method,?,state,?,set_at,generation,
               generation_floor,channel,repo_id,expires_at FROM wake_targets WHERE agent=?""",
            (other.name, "00000000-0000-7000-8000-000000000020", other.handle, board.window.name),
        )
    task = board.store.create_task(board.sender, "general", "Independent recovery", team="codex")
    second = board.store.ask(board.sender, task.task_id, other.name, "Fixture")
    board.clock.advance(dispatch.COALESCE_SECONDS)  # Both submissions are eligible on the release baseline, too.
    with board.store._write() as now:
        db = board.store._db
        # Two existing submissions without recovery watches, as reconciliation can encounter after restart.
        for key in (board.key, dispatch.BindingKey(other.name, 1)):
            attempt = dispatch.begin(db, key, now)
            assert attempt is not None and dispatch.mark_emitting(db, attempt, now)
            assert dispatch.finish(db, attempt, "sent", now)
        assert db.execute("SELECT count(*) FROM wake_reminders").fetchone()[0] == 0
        # Fail after the watch insert, before its attempt link is committed.
        trigger = """CREATE TEMP TRIGGER reconcile_fault BEFORE INSERT ON wake_reminder_sends
                     WHEN NEW.agent='recovery-window' BEGIN SELECT raise(ABORT,'synthetic reconcile fault'); END"""
        db.execute(trigger.replace("ABORT", fault_mode))

    if fault_mode == "ROLLBACK":
        with pytest.raises(sqlite3.IntegrityError, match="synthetic reconcile fault"):
            board.schedule()
    else:
        board.schedule()
    with board.store._read():
        rows = board.store._db.execute(
            """SELECT r.id,r.agent,r.through_event_id,s.attempt_id FROM wake_reminders r
               LEFT JOIN wake_reminder_sends s ON s.reminder_id=r.id ORDER BY r.agent""",
        ).fetchall()
    healthy = None
    if fault_mode == "ABORT":
        assert len(rows) == 1 and (rows[0]["agent"], rows[0]["through_event_id"]) == (other.name, int(second.id[2:]))
        assert rows[0]["attempt_id"] is not None
        healthy = tuple(rows[0])
        warning = f"wake_reconcile_agent_failed code=integrity_error agent={board.window.name}"
        assert caplog.messages.count(warning) == 1
        board.schedule(TIMING.scan_interval)
        assert caplog.messages.count(warning) == 1
    else:
        # SQLite aborted the enclosing transaction, so no later agent may write in autocommit.
        assert rows == []
    assert "synthetic reconcile fault" not in caplog.text

    # A restart clears the injected temporary fault, but retains the unaffected agent's exact watch.
    board.restart()
    board.schedule()
    with board.store._read():
        rows = board.store._db.execute(
            """SELECT r.id,r.agent,r.through_event_id,s.attempt_id FROM wake_reminders r
               LEFT JOIN wake_reminder_sends s ON s.reminder_id=r.id ORDER BY r.agent""",
        ).fetchall()
    assert len(rows) == 2
    assert (rows[0]["agent"], rows[0]["through_event_id"]) == (board.window.name, int(first.id[2:]))
    assert (rows[1]["agent"], rows[1]["through_event_id"]) == (other.name, int(second.id[2:]))
    assert all(row["attempt_id"] is not None for row in rows)
    if healthy is not None:
        assert tuple(rows[1]) == healthy
    assert board.notices == [] and board.charged() == 1


def test_reconcile_warning_limit_is_per_agent_and_resets_with_the_runtime(wake_recovery: RecoveryBoard, caplog):
    board = wake_recovery
    first, other = board.window.name, "second-reader"

    def warn(agent: str) -> None:
        board.doorbells._warn_reconcile_failure(agent, board.clock.now())

    def count(agent: str) -> int:
        return caplog.messages.count(f"wake_reconcile_agent_failed code=integrity_error agent={agent}")

    warn(first)
    board.clock.advance(100)
    warn(first)
    warn(other)
    assert (count(first), count(other)) == (1, 1)
    board.clock.advance(3499)
    warn(first)
    assert count(first) == 1
    board.clock.advance(1)
    warn(first)
    warn(other)
    assert (count(first), count(other)) == (2, 1)
    board.clock.advance(100)
    warn(other)
    assert count(other) == 2

    board.clock.timestamp -= 200
    warn(first)
    assert count(first) == 3  # A backward clock adjustment must not silence the warning indefinitely.
    board.restart()
    warn(first)
    assert count(first) == 4


def test_reconcile_warning_limit_keeps_bounded_keys_without_eviction(wake_recovery: RecoveryBoard, caplog):
    board = wake_recovery
    now = board.clock.now()
    for index in range(dispatch.READY_CAPACITY + 2):
        board.doorbells._warn_reconcile_failure(f"reader-{index}", now)
    board.doorbells._warn_reconcile_failure("reader-0", now)
    assert len(caplog.messages) == dispatch.READY_CAPACITY
    assert len(board.doorbells._reconcile_warnings) == dispatch.READY_CAPACITY

    board.clock.advance(3600)
    board.doorbells._warn_reconcile_failure("reader-new", board.clock.now())
    assert len(caplog.messages) == dispatch.READY_CAPACITY + 1
    assert len(board.doorbells._reconcile_warnings) == 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_same_recipient_is_not_notified_of_its_own_missed_range(wake_recovery):
    board = wake_recovery
    board.read_initial()
    with board.store._write():
        board.store._db.execute("UPDATE teams SET coordinator=? WHERE channel=? AND name='codex'", (board.window.name, "general"))
        board.store._db.execute("UPDATE channels SET lead=? WHERE channel=?", (board.window.name, "general"))
    before = board.event_total()
    board.tick(POLICY.codex_retry_delays[0])
    assert board.event_total() == before


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_slow_queue_response_keeps_first_possible_emission_deadline(wake_recovery):
    board = wake_recovery
    board.questions(1)
    board.on_send = lambda _: board.clock.advance(10)
    board.tick(dispatch.COALESCE_SECONDS)
    before = board.event_total()
    board.tick(POLICY.codex_retry_delays[0] - 10)
    assert board.event_total() == before + 1
