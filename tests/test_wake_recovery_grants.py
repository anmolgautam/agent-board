"""Durable wake budgets and delivery reservation recovery contracts."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_board import store_wake_dispatch as dispatch
from _wake_recovery import RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY, WAKE_RECOVERY_TIMING as TIMING, wake_recovery as wake_recovery
from waits import MUST_HAPPEN


def test_minute_budget_is_per_agent_across_a_new_binding(wake_recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.minute_budget):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(dispatch.COALESCE_SECONDS)
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.minute_budget

    wake_recovery.bind(2)
    next_question, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert len(wake_recovery.notices) == POLICY.minute_budget, "A fresh binding must inherit the same agent's rolling cap"

    first_at = wake_recovery.notices[0][0]
    wake_recovery.tick(first_at + POLICY.minute_window - TIMING.tick - wake_recovery.clock.now())
    assert len(wake_recovery.notices) == POLICY.minute_budget
    wake_recovery.tick(2 * TIMING.tick)
    assert wake_recovery.notices[-1][1].event_id == int(next_question.id[2:])
    assert len(wake_recovery.notices) == POLICY.minute_budget + 1


def test_third_transport_retry_becomes_a_separately_charged_reminder(wake_recovery: RecoveryBoard) -> None:
    original, = wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    first_notice = wake_recovery.notice_id(wake_recovery.notices[0][1])
    started = wake_recovery.clock.now()
    for observed, deadline in enumerate(POLICY.retry_delays, start=1):
        wake_recovery.tick(started + deadline - TIMING.tick - wake_recovery.clock.now())
        assert len(wake_recovery.notices) == observed
        wake_recovery.tick(2 * TIMING.tick)
        assert len(wake_recovery.notices) == observed + 1, "An unresolved notice requires a bounded re-offer"

    notice_ids = [wake_recovery.notice_id(job) for _, job, _ in wake_recovery.notices]
    same_notice = 1 + POLICY.transport_retries
    assert notice_ids[:same_notice] == [first_notice] * same_notice, "The first two re-sends use the same notice"
    assert len(notice_ids) == same_notice + 1 and notice_ids[-1] != first_notice, "The third retry needs a new notice"

    assert wake_recovery.page().ids == (original.id,)
    wake_recovery.resolve(original)
    # Channel writes can each start a turn, including the newly identified reminder.
    for _ in range(POLICY.hourly_budget - len(notice_ids)):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(TIMING.spacing("hour"))
        assert question.id in wake_recovery.page().ids
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.hourly_budget
    wake_recovery.questions(1)
    wake_recovery.tick(TIMING.spacing("hour"))
    assert len(wake_recovery.notices) == POLICY.hourly_budget, "The third retry must consume the reminder's budget slot"


@pytest.mark.parametrize("window", ["hour", "day"])
def test_budget_survives_progress_restart_and_rebinding(
    wake_recovery: RecoveryBoard, window: str,
) -> None:
    cap = POLICY.hourly_budget if window == "hour" else POLICY.daily_budget
    spacing = TIMING.spacing(window)
    for _ in range(cap):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(spacing)
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == cap

    overage = []
    budget_holds = []
    for change in (lambda: None, wake_recovery.restart, lambda: wake_recovery.bind(2)):
        change()
        newer, = wake_recovery.questions(1)
        before = len(wake_recovery.notices)
        wake_recovery.tick(spacing)
        overage.append(len(wake_recovery.notices) - before)
        budget_holds.append(wake_recovery.budget_held())
        assert newer.id in wake_recovery.page().ids
        wake_recovery.resolve(newer)
    assert overage == [0, 0, 0], "Progress, restart and rebinding must preserve the charged budget"
    assert budget_holds == [True] * 3


def test_last_hourly_slot_counts_an_emission_in_flight_across_rebinding(wake_recovery: RecoveryBoard) -> None:
    for _ in range(POLICY.hourly_budget - 1):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(TIMING.spacing("hour"))
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.resolve(question)
    assert len(wake_recovery.notices) == POLICY.hourly_budget - 1

    outside_transaction, release = Event(), Event()
    first_key = wake_recovery.key

    def pause_first_emission(job: dispatch.Dispatch) -> None:
        if job.binding.key == first_key:
            outside_transaction.set()
            assert release.wait(timeout=MUST_HAPPEN)

    wake_recovery.on_send = pause_first_emission
    wake_recovery.questions(1)
    wake_recovery.clock.advance(TIMING.spacing("hour"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(wake_recovery.deliver, first_key)
        try:
            assert outside_transaction.wait(timeout=MUST_HAPPEN), "The first contender must reach the fake host"
            wake_recovery.bind(2)
            wake_recovery.questions(1)
            wake_recovery.tick(dispatch.COALESCE_SECONDS)
        finally:
            release.set()
        sending.result(timeout=5)
    assert len(wake_recovery.notices) == POLICY.hourly_budget, "The separately eligible generation overspent the last slot"


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_second_unreceived_codex_submission_charges_an_independent_slot(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert wake_recovery.charged() == 1
    wake_recovery.tick(POLICY.codex_retry_delays[0] - TIMING.tick)
    assert len(wake_recovery.notices) == 1
    wake_recovery.tick(2 * TIMING.tick)
    assert wake_recovery.charged() == 1
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert wake_recovery.charged() == 2, "A distinct new range must consume a separate slot"


def test_helper_lost_before_emission_can_be_replaced_after_restart(wake_recovery: RecoveryBoard) -> None:
    question, = wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    winners = wake_recovery.reserve_concurrently()
    assert len(winners) == 1, "Two simultaneous requests must have one winner"
    original, = winners
    assert wake_recovery.charged() == 0, "A grant request without emission does not spend budget"

    wake_recovery.clock.advance(POLICY.grant_lifetime - TIMING.tick)
    assert wake_recovery.reserve() is None, "The first grant still holds before its expiry"
    wake_recovery.clock.advance(2 * TIMING.tick)
    wake_recovery.restart()
    winners = wake_recovery.reserve_concurrently()
    assert len(winners) == 1, "A pre-emission crash must leave one fresh grant for the same owed notice"
    replacement, = winners
    assert replacement.event_id == original.event_id == int(question.id[2:])
    assert not wake_recovery.may_emit(original)
    assert wake_recovery.may_emit(replacement)
    assert wake_recovery.charged() == 0


@pytest.mark.parametrize("received_before_retry", [True, False], ids=["receipt", "no-receipt"])
def test_helper_lost_after_possible_emission_reconciles_before_regrant(
    wake_recovery: RecoveryBoard, received_before_retry: bool,
) -> None:
    question, = wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = wake_recovery.reserve()
    assert original is not None
    assert wake_recovery.mark_emitting(original)
    wake_recovery.clock.advance(POLICY.grant_lifetime + TIMING.tick)
    wake_recovery.restart()
    assert wake_recovery.delivery_state() == "uncertain"
    assert wake_recovery.charged() == 1, "A possible emission consumes a slot even before a receipt"
    assert wake_recovery.reserve() is None, "The recovering board must not immediately offer a second emission"
    until_retry = POLICY.retry_delays[0] - POLICY.grant_lifetime - 2 * TIMING.tick
    wake_recovery.tick(until_retry)
    assert wake_recovery.notices == []
    if received_before_retry:
        assert wake_recovery.page().ids == (question.id,)
        wake_recovery.tick(POLICY.grant_lifetime + 2 * TIMING.tick)
        assert wake_recovery.notices == [], "A delivered notice with a receipt must not be retransmitted"
        assert wake_recovery.receipt_mark() == int(question.id[2:])
        # The duty is still open. Only a later reminder gets a fresh notice.
        wake_recovery.tick(POLICY.retry_delays[0] + POLICY.max_read_delay)
        assert len(wake_recovery.notices) == 1
        assert wake_recovery.notice_id(wake_recovery.notices[0][1]) != wake_recovery.notice_id(original)
    else:
        wake_recovery.tick(POLICY.grant_lifetime + 2 * TIMING.tick)
        assert [job.event_id for _, job, _ in wake_recovery.notices] == [original.event_id], (
            "A possible emission without a receipt may be retried only after the wait and reconciliation"
        )


def test_late_helper_cannot_emit_under_a_replacement_reservation(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = wake_recovery.reserve()
    assert original is not None

    # A definite failure before emission makes the same work eligible again.
    assert wake_recovery.finish(original, "failed")
    assert wake_recovery.charged() == 0
    wake_recovery.clock.advance(POLICY.grant_lifetime + TIMING.tick)
    assert not wake_recovery.may_emit(original)
    replacement = wake_recovery.reserve()
    assert replacement is not None and replacement.event_id == original.event_id
    assert wake_recovery.may_emit(replacement)
    assert not wake_recovery.may_emit(original), "An expired holder cannot borrow the new holder's lease"


def test_budget_defaults_and_limits_belong_to_the_board_policy() -> None:
    from agent_board.board_policy import BoardPolicy

    policy = BoardPolicy()
    assert (policy.wake_minute_budget, policy.wake_hourly_budget, policy.wake_daily_budget) == (2, 10, 200)


def test_only_the_exact_grant_holder_can_consume_and_settle(wake_recovery: RecoveryBoard) -> None:
    from dataclasses import replace

    wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    offer = wake_recovery.reserve()
    assert offer is not None and offer.grant_id is not None
    stale = replace(offer, grant_id=offer.grant_id + 1)
    assert not wake_recovery.mark_emitting(stale)
    assert not wake_recovery.finish(stale, "failed")
    assert wake_recovery.charged() == 0
    assert wake_recovery.mark_emitting(offer)
    assert not wake_recovery.mark_emitting(offer)
    assert wake_recovery.finish(offer, "sent")
    assert wake_recovery.charged() == 1


def _contend(pipe, path, key, now, barrier, legacy_source) -> None:
    from contextlib import closing
    from agent_board.clock import FakeClock
    from agent_board.store import Store
    from agent_board import store_wake_budget as budget

    with closing(Store(path, clock=FakeClock(now))) as store:
        barrier.wait(timeout=MUST_HAPPEN)
        with store._write() as when:
            if legacy_source is None:
                won = dispatch.begin(store._db, key, when) is not None
            else:
                won = budget.acquire(store._db, key.agent, "legacy_attempt_id", legacy_source, when)
        pipe.send(won)


@pytest.mark.parametrize("race", ["grant", "budget"])
def test_four_processes_have_one_remaining_winner(wake_recovery: RecoveryBoard, race: str) -> None:
    from contextlib import ExitStack
    from _sqlite_procs import SPAWN, spawn_worker

    contenders = 4
    sources = []
    if race == "budget":
        for _ in range(POLICY.hourly_budget - 1):
            (question,) = wake_recovery.questions(1)
            wake_recovery.tick(TIMING.spacing("hour"))
            wake_recovery.page()
            wake_recovery.resolve(question)
        assert wake_recovery.charged() == POLICY.hourly_budget - 1
        # Use distinct sources for the same actor, so per-attempt or per-binding
        # uniqueness cannot accidentally make the last-slot test pass.
        with wake_recovery.store._write() as now:
            for _ in range(contenders):
                sources.append(
                    wake_recovery.store._db.execute(
                        "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'dispatching') RETURNING id",
                        (wake_recovery.key.agent, now),
                    ).fetchone()[0]
                )
    else:
        wake_recovery.questions(1)
        sources = [None] * contenders
    wake_recovery.clock.advance(TIMING.spacing("hour"))
    barrier = SPAWN.Barrier(contenders + 1)
    with ExitStack() as cleanup:
        children = [
            cleanup.enter_context(
                spawn_worker(
                    _contend, wake_recovery.path, wake_recovery.key, wake_recovery.clock.now(), barrier, source
                )
            )
            for source in sources
        ]
        barrier.wait(timeout=MUST_HAPPEN)
        assert sum(child.receive() is True for child in children) == 1
        for child in children:
            child.wait()
    assert wake_recovery.charged() == (POLICY.hourly_budget if race == "budget" else 0)


def test_duplicate_channel_polls_have_one_durable_write(wake_recovery: RecoveryBoard) -> None:
    from contextlib import closing
    from agent_board.api_wake import current_notice
    from agent_board.store import Store
    from agent_board.wake_channel_registry import ChannelNotice, Connector

    accepted = []

    def take_twice(job: dispatch.Dispatch) -> None:
        lease = Connector(job.binding.key.agent, job.binding.handle, job.binding.thread, "test-instance", 300)
        notice = ChannelNotice(job.attempt_id, count=1, generation=job.binding.key.generation)
        with closing(Store(wake_recovery.path, clock=wake_recovery.clock)) as other:
            accepted.extend([current_notice(wake_recovery.store, lease, notice), current_notice(other, lease, notice)])

    wake_recovery.on_send = take_twice
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert accepted == [True, False]
    assert wake_recovery.charged() == 1


def test_definite_pre_emission_failure_frees_budget(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.send_outcome = "failed"
    wake_recovery.questions(1)
    wake_recovery.tick(dispatch.COALESCE_SECONDS)
    assert len(wake_recovery.notices) == 1 and wake_recovery.charged() == 0
    wake_recovery.send_outcome = "sent"
    wake_recovery.tick(5)
    assert len(wake_recovery.notices) == 2 and wake_recovery.charged() == 1


def test_rebind_revokes_the_old_grant_without_charging_it(wake_recovery: RecoveryBoard) -> None:
    wake_recovery.questions(1)
    wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
    original = wake_recovery.reserve()
    assert original is not None
    wake_recovery.bind(2)
    assert not wake_recovery.mark_emitting(original)
    assert not wake_recovery.finish(original, "sent")
    assert wake_recovery.charged() == 0
    with wake_recovery.store._read():
        assert wake_recovery.store._db.execute("SELECT count(*) FROM wake_grants").fetchone()[0] == 0


def test_handshake_cannot_emit_after_doorbells_consume_the_last_slot(wake_recovery: RecoveryBoard) -> None:
    from agent_board.store_wake_delivery import begin_handshake, prepare_handshake

    for _ in range(POLICY.minute_budget):
        question, = wake_recovery.questions(1)
        wake_recovery.tick(dispatch.COALESCE_SECONDS)
        wake_recovery.page()
        wake_recovery.resolve(question)
    agent = wake_recovery.key.agent
    db = wake_recovery.store._db
    with wake_recovery.store._write() as now:
        db.execute(
            """UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL,
               state='approved',approved_by=? WHERE agent=?""",
            (wake_recovery.sender, agent),
        )
        held = prepare_handshake(db, agent, now)
        assert held is not None
        assert begin_handshake(db, held, now) is None
        assert db.execute("SELECT state FROM wake_attempts WHERE id=?", (held.attempt_id,)).fetchone()[0] == "rate_limited"
    wake_recovery.clock.advance(POLICY.minute_window)
    with wake_recovery.store._write() as now:
        ready = prepare_handshake(db, agent, now)
        assert ready is not None and begin_handshake(db, ready, now) is not None
        charge = db.execute("SELECT agent FROM wake_budget_charges WHERE legacy_attempt_id=?", (ready.attempt_id,)).fetchone()
        assert charge is not None and charge[0] == agent


@pytest.mark.parametrize("read_after_emit", [False, True], ids=["unreceived", "received"])
def test_crashed_reminder_accounts_for_the_possible_send_once(wake_recovery: RecoveryBoard, read_after_emit: bool) -> None:
    from agent_board import store_wake_recovery as recovery

    board = wake_recovery
    question, = board.read_initial()
    board.clock.advance(POLICY.retry_delays[0])
    key = board.key
    with board.store._write() as emitted_at:
        db = board.store._db
        target = dispatch.binding(db, key, emitted_at)
        assert target is not None
        offer = recovery.offer(db, key.agent, key.generation, target.channel, target.method, emitted_at)
        assert offer is not None
        reservation = recovery.lease(db, key.agent, key.generation, offer, emitted_at, emitted_at + POLICY.grant_lifetime)
        assert reservation is not None
        attempt, logical = reservation
        job = dispatch.issue_grant(db, attempt, target, offer.through, emitted_at, logical)
        assert dispatch.mark_emitting(db, job, emitted_at)
    assert board.charged() == 2
    if read_after_emit:
        board.clock.advance(1)
        assert board.page().ids == (question.id,)
    board.clock.advance(emitted_at + POLICY.grant_lifetime + 1 - board.clock.now())
    board.restart()
    board.tick()
    assert len(board.notices) == 1 and board.charged() == 2, "Restart must not repeat or recharge a possible reminder"
    board.restart()
    next_at = emitted_at + POLICY.retry_delays[1] - POLICY.retry_delays[0]
    board.tick(next_at - 1 - board.clock.now())
    assert len(board.notices) == 1 and board.charged() == 2
    board.tick(1)
    assert len(board.notices) == 2 and board.charged() == 3
    assert (board.notice_id(board.notices[-1][1]) != logical) == read_after_emit


def _legacy_attempt(db, agent, now):
    return db.execute(
        "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'dispatching') RETURNING id", (agent, now),
    ).fetchone()[0]


@pytest.mark.parametrize("outcome", ["unavailable", "cancelled"])
def test_definite_legacy_failure_refunds_its_emission(wake_recovery: RecoveryBoard, outcome: str) -> None:
    from agent_board import store_wake_budget as budget
    from agent_board.store_wake_delivery import finish_delivery

    db, agent = wake_recovery.store._db, wake_recovery.key.agent
    with wake_recovery.store._write() as now:
        source = _legacy_attempt(db, agent, now)
        assert budget.acquire(db, agent, "legacy_attempt_id", source, now)
        assert finish_delivery(db, source, "dispatching", outcome)
    assert wake_recovery.charged() == 0


def test_granted_channel_attempt_requires_an_emitting_holder(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    grant = board.reserve()
    assert grant is not None
    with board.store._write() as now:
        db = board.store._db
        args = (db, grant.attempt_id, grant.binding.key, grant.binding.handle, grant.binding.thread, now)
        assert not dispatch.channel_notice_current(*args)
        assert dispatch.mark_emitting(db, grant, now)
        assert dispatch.channel_notice_current(*args)


def test_charge_pruning_is_bounded_and_keeps_the_current_day(wake_recovery: RecoveryBoard) -> None:
    from agent_board import store_wake_budget as budget

    db, agent = wake_recovery.store._db, wake_recovery.key.agent
    with wake_recovery.store._write() as now:
        for when in [now] * 501 + [now + 1]:
            source = _legacy_attempt(db, agent, when)
            db.execute("INSERT INTO wake_budget_charges(agent,at,legacy_attempt_id) VALUES (?,?,?)", (agent, when, source))
        budget.prune(db, now + 86400)
        assert [row[0] for row in db.execute("SELECT at FROM wake_budget_charges ORDER BY at")] == [now, now + 1]
        budget.prune(db, now + 86400)
        assert [row[0] for row in db.execute("SELECT at FROM wake_budget_charges")] == [now + 1]


@pytest.mark.parametrize("forward", [True, False], ids=["forward", "reminder"])
def test_scheduler_does_not_offer_work_while_the_agent_budget_is_full(wake_recovery: RecoveryBoard, forward: bool) -> None:
    from agent_board import store_wake_budget as budget

    board = wake_recovery
    if forward:
        board.questions(1)
    else:
        board.read_initial()
    board.clock.advance(POLICY.retry_delays[0])
    with board.store._write() as now:
        db, agent = board.store._db, board.key.agent
        for _ in range(POLICY.minute_budget):
            source = _legacy_attempt(db, agent, now)
            assert budget.acquire(db, agent, "legacy_attempt_id", source, now)
    assert board.key not in board.schedule()
    assert board.key in board.schedule(POLICY.minute_window)


def _try_emitting(pipe, path, offer, now, start, barrier):
    from contextlib import closing
    from agent_board.clock import FakeClock
    from agent_board.store import Store

    with closing(Store(path, clock=FakeClock(now))) as store:
        barrier.wait(timeout=MUST_HAPPEN)
        assert start.wait(timeout=MUST_HAPPEN)
        with store._write() as when:
            won = dispatch.mark_emitting(store._db, offer, when)
        pipe.send(won)


def test_replaced_process_cannot_emit_and_current_grant_wins_once(wake_recovery: RecoveryBoard) -> None:
    from contextlib import ExitStack
    from dataclasses import replace
    from _sqlite_procs import SPAWN, spawn_worker

    board = wake_recovery
    board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    original = board.reserve()
    assert original is not None
    board.clock.advance(POLICY.grant_lifetime)
    board.restart()
    current = board.reserve()
    assert current is not None and current.grant_id != original.grant_id
    # Give a stale holder the current attempt envelope while keeping its old
    # grant ID. That isolates the ID check from the attempt-ID check.
    stale = replace(current, grant_id=original.grant_id)
    old_ready, current_ready = SPAWN.Event(), SPAWN.Event()
    start = SPAWN.Barrier(5)
    with ExitStack() as cleanup:
        children = [
            cleanup.enter_context(spawn_worker(_try_emitting, board.path, offer, board.clock.now(), ready, start))
            for offer, ready in ((original, old_ready), (stale, old_ready), (current, current_ready), (current, current_ready))
        ]
        start.wait(timeout=MUST_HAPPEN)
        old_ready.set()
        assert [worker.receive() for worker in children[:2]] == [False, False]
        current_ready.set()
        assert sum(worker.receive() is True for worker in children[2:]) == 1
        for child in children:
            child.wait()
    assert board.charged() == 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_codex_crash_after_emitting_posts_overdue_notice_on_restart(wake_recovery):
    board = wake_recovery
    board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    original = board.reserve()
    assert original is not None and board.mark_emitting(original)
    before = board.event_total()
    board.clock.advance(POLICY.codex_retry_delays[0] + 1)
    board.restart()
    board.tick()
    assert board.notices == []
    assert board.event_total() == before + 1
    assert board.delivery_state() == "Delivery_unconfirmed"
    assert board.charged() == 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_final_grant_check_refuses_a_range_already_submitted(wake_recovery):
    board = wake_recovery
    board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    offer = board.reserve()
    assert offer is not None and board.may_emit(offer)
    with board.store._write() as now:
        board.store._db.execute("""INSERT INTO wake_dispatch_attempts(agent,generation,event_id,at,state)
                                  VALUES (?,1,?,?,'uncertain')""", (board.window.name, offer.event_id, now))
    assert not board.may_emit(offer)
