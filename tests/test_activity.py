"""The live-activity derivation: one phrase per (agent, task) from claims, slots and review pickups."""

from agent_board.activity import (
    LEASE_RENEWED_WITHIN,
    Facts,
    SlotUse,
    derive,
)
from agent_board.store import LEASE_SECONDS

NOW = 10_000.0


def facts(**over: object) -> Facts:
    base: dict[str, object] = {
        "agent": "codex-builder", "role": "builder", "state": "building", "lease_until": NOW + LEASE_SECONDS - 400,
        "since": NOW - 900, "slot": None, "review_commit": None, "review_picked_at": None,
    }
    return Facts(**{**base, **over})  # type: ignore[arg-type]


def test_holding_the_suite_slot_reads_running_the_suite() -> None:
    result = derive(facts(slot=SlotUse(name="suite", held=True, since=NOW - 120)), NOW)
    assert result is not None
    assert (result.phrase, result.freshness, result.source, result.since) == ("running the suite", "active", "slot", NOW - 120)


def test_queued_for_the_suite_slot_is_waiting() -> None:
    result = derive(facts(slot=SlotUse(name="suite", held=False, since=NOW - 30)), NOW)
    assert result is not None
    assert (result.phrase, result.freshness) == ("waiting for suite", "waiting")


def test_another_slot_names_itself() -> None:
    result = derive(facts(slot=SlotUse(name="gpu", held=True, since=NOW - 5)), NOW)
    assert result is not None and result.phrase == "running gpu"


def test_reviewer_with_a_picked_up_request_reads_reviewing_the_short_sha() -> None:
    result = derive(facts(agent="claude-reviewer", role="reviewer", state="in_review", lease_until=None,
                          review_commit="4e1c2a9" + "f" * 33, review_picked_at=NOW - 60), NOW)
    assert result is not None
    assert (result.phrase, result.freshness, result.source, result.since) == ("reviewing 4e1c2a9", "active", "review", NOW - 60)


def test_reviewer_before_pickup_has_no_activity() -> None:
    assert derive(facts(agent="claude-reviewer", role="reviewer", state="in_review", lease_until=None,
                        review_commit="4e1c2a9" + "f" * 33), NOW) is None


def test_a_fresh_renewal_reads_running_a_command() -> None:
    renewed = NOW + LEASE_SECONDS - (LEASE_RENEWED_WITHIN - 1)
    result = derive(facts(lease_until=renewed), NOW)
    assert result is not None
    assert (result.phrase, result.source, result.freshness) == ("running a command", "run", "active")
    assert result.since == renewed - LEASE_SECONDS


def test_an_old_renewal_falls_back_to_the_task_state() -> None:
    old = NOW + LEASE_SECONDS - (LEASE_RENEWED_WITHIN + 1)
    assert derive(facts(lease_until=old), NOW).phrase == "building"  # type: ignore[union-attr]
    assert derive(facts(state="fixing", lease_until=old), NOW).phrase == "fixing"  # type: ignore[union-attr]


def test_an_expired_claim_is_quiet_with_no_time() -> None:
    result = derive(facts(state="stale", lease_until=NOW - 5), NOW)
    assert result is not None
    assert (result.freshness, result.since, result.phrase) == ("quiet", None, "quiet")


def test_a_slot_ticket_never_outranks_a_stale_claim() -> None:
    result = derive(facts(state="stale", lease_until=NOW - 5, slot=SlotUse(name="suite", held=True, since=NOW - 9)), NOW)
    assert result is not None and result.freshness == "quiet"


def test_states_with_no_live_work_have_no_activity() -> None:
    for state in ("ready", "passed_review", "done", "cancelled", "blocked_owner"):
        assert derive(facts(state=state, lease_until=None), NOW) is None


def test_the_builder_has_no_activity_while_the_task_is_in_review() -> None:
    assert derive(facts(state="in_review", lease_until=None), NOW) is None


# The batched read, against a real board.

from agent_board import store_slots as slots  # noqa: E402
from agent_board.activity import TaskRow, read_activity  # noqa: E402
from conftest import BUILDER, REVIEWER, Board  # noqa: E402


def rows(board: Board, task: str, state: str, now: float) -> list[TaskRow]:
    row = board.store._db.execute("SELECT id, builder, reviewer FROM tasks WHERE id = ?", (int(task[1:]),)).fetchone()
    return [TaskRow(row["id"], state, row["builder"], row["reviewer"])]


def test_the_batched_read_follows_the_board(board: Board) -> None:
    task, claim = board.start()
    number = int(task[1:])
    found = read_activity(board.store._db, rows(board, task, "building", board.clock.now()), board.clock.now())
    assert [(a.agent, a.phrase, a.freshness) for a in found[number]] == [(BUILDER, "running a command", "active")]

    board.clock.advance(300)
    found = read_activity(board.store._db, rows(board, task, "building", board.clock.now()), board.clock.now())
    assert [a.phrase for a in found[number]] == ["building"]
    assert found[number][0].since is not None

    assert slots.take(board.store, BUILDER, "suite") is not None
    found = read_activity(board.store._db, rows(board, task, "building", board.clock.now()), board.clock.now())
    assert [(a.phrase, a.source) for a in found[number]] == [("running the suite", "slot")]

    commit = "4e1c2a9" + "0" * 33
    request = board.store.review_request(BUILDER, task, claim.id, commit)
    board.store.pickup(REVIEWER, request.id, commit=commit)
    found = read_activity(board.store._db, rows(board, task, "in_review", board.clock.now()), board.clock.now())
    assert [(a.agent, a.phrase) for a in found[number]] == [(REVIEWER, "reviewing 4e1c2a9")]


def test_the_batched_read_ignores_tasks_with_no_live_work(board: Board) -> None:
    task = board.create()
    assert read_activity(board.store._db, rows(board, task, "ready", board.clock.now()), board.clock.now()) == {}
    assert read_activity(board.store._db, [], 0.0) == {}


# The API field: lane previews and task detail.

from agent_board.store_threads import Boards  # noqa: E402
from agent_board.web_api import task_catalog, tasks  # noqa: E402


def lane_group(board: Board, key: str) -> task_catalog.LaneGroup:
    scope = Boards(frozenset({"#ctx-fix"}))
    lane = task_catalog.read_lane(board.store._db, scope, "#ctx-fix", board.clock.now(), 0, 0)
    return next(group for group in lane.groups if group.key == key)


def test_the_lane_preview_carries_the_activity(board: Board) -> None:
    task, _ = board.start()
    row = lane_group(board, "in_motion").preview[0]
    assert row.id == task
    assert [(a.agent, a.phrase, a.freshness, a.source) for a in row.activity] == [(BUILDER, "running a command", "active", "run")]
    assert row.activity[0].since is not None


def test_the_lane_reads_activity_once_however_many_rows(board: Board) -> None:
    board.start()

    def selects(count: int) -> list[str]:
        for _ in range(count):
            board.start()
        seen: list[str] = []
        board.store._db.set_trace_callback(seen.append)
        try:
            lane_group(board, "in_motion")
        finally:
            board.store._db.set_trace_callback(None)
        return [sql for sql in seen if "slot_tickets" in sql]

    assert len(selects(0)) == 1
    assert len(selects(4)) == 1


def test_task_detail_carries_the_activity(board: Board) -> None:
    task, _ = board.start()
    scope = Boards(frozenset({"#ctx-fix"}))
    detail, _evidence = tasks._read_task_detail(board.store._db, scope, task, now=board.clock.now())
    assert [(a.agent, a.phrase) for a in detail.activity] == [(BUILDER, "running a command")]


def test_a_task_with_no_live_work_has_an_empty_activity_list(board: Board) -> None:
    board.create()
    group = lane_group(board, "ready")
    assert group.preview[0].activity == []


def test_the_slot_start_time_uses_the_holder_history_index_among_many_unrelated_events(board: Board) -> None:
    task, _ = board.start()
    db = board.store._db
    db.executemany("INSERT INTO events(thread_id, type, state, created_at, data) VALUES (?, 'note', 'open', 1, '{}')",
                   [(int(task[1:]),)] * 3000)
    assert slots.take(board.store, BUILDER, "suite") is not None
    seen: list[str] = []
    db.set_trace_callback(seen.append)
    try:
        found = read_activity(db, rows(board, task, "building", board.clock.now()), board.clock.now())
    finally:
        db.set_trace_callback(None)
    assert [(a.phrase, a.since is not None) for a in found[int(task[1:])]] == [("running the suite", True)]
    history = [sql for sql in seen if "slot.release" in sql]
    assert len(history) == 1
    plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + history[0])]
    assert any("USING INDEX slot_holder_history" in step for step in plan), plan
    assert not any(step.startswith("SCAN") for step in plan), plan
