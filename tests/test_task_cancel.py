"""Core task cancellation and its transactional claim effects."""

import pytest

from agent_board import states, store_roles, store_tasks
from agent_board.errors import BlankText, CauseReused, ClaimLost, InvalidInput, InvalidTransition, NotAllowed, TooLarge
from conftest import BUILDER, COORDINATOR, REVIEWER


def test_cancelled_is_a_terminal_state():
    assert states.CLOSED_STATES == ("done", "cancelled")
    assert all(states.is_closed(state) == (state in {"done", "cancelled"}) for state in states.STATES)
    assert states.lease_runs("cancelled") is False
    with pytest.raises(InvalidTransition):
        states.transition("cancelled", "claim")


@pytest.mark.parametrize("state", ["ready", "building", "blocked_owner", "in_review", "fixing", "stale", "passed_review"])
def test_lead_can_cancel_from_every_open_state(board, state):
    store = board.store
    task = board.create()
    with store._write():
        store._db.execute("UPDATE tasks SET state=? WHERE id=?", (state, int(task[1:])))

    event = store_tasks.cancel(store, COORDINATOR, task, "Superseded")
    assert (event.type, event.state, event.author, event.data["reason"]) == (
        "task.cancel", "cancelled", COORDINATOR, "Superseded",
    )
    assert store.handoff(COORDINATOR, task).state == "cancelled"


def _take_team(store, actor=REVIEWER):
    slot = store_roles.team_slot(store._db, "#ctx-fix", "claude")
    store.team_take(actor, "#ctx-fix", "claude", replace=True, expect=f"{slot['holder']}:{slot['generation']}")


def test_own_team_coordinator_can_cancel_claimed_task(board):
    store = board.store
    task, claim = board.start()
    _take_team(store)
    event = store.task_cancel(REVIEWER, task, "Superseded")
    assert (event.author, event.state) == (REVIEWER, "cancelled")
    assert store.task_cancel(REVIEWER, task, "Superseded") == event
    with pytest.raises(ClaimLost):
        store.claim_check(BUILDER, task, claim.id)
    assert [item.type for item in store.inbox(BUILDER)][-2:] == ["claim.lost", "task.cancel"]


@pytest.mark.parametrize("scope", ["other_team", "unrouted", "member", "former_coordinator"])
def test_cancellation_requires_current_coordinator_of_the_target_team_or_channel_lead(board, scope):
    store = board.store
    task = board.create()
    _take_team(store)
    actor = REVIEWER
    if scope == "other_team":
        store.team_create(COORDINATOR, "#ctx-fix", "other")
        store.task_assign(COORDINATOR, task, team="other")
    elif scope == "unrouted":
        with store._write():
            store._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    elif scope == "member":
        actor = BUILDER
    elif scope == "former_coordinator":
        _take_team(store, BUILDER)
    before = store.read_thread(COORDINATOR, task)
    with pytest.raises(NotAllowed) as refusal:
        store.task_cancel(actor, task, "Superseded")
    assert refusal.value.details["reason"] == "not_lead"
    assert store.read_thread(COORDINATOR, task) == before
    assert store.handoff(COORDINATOR, task).state == "ready"


def test_own_team_coordinator_cannot_move_answer_decision_or_mark_done(board):
    store = board.store
    ready = board.create()
    task, claim = board.start()
    _take_team(store)
    store.team_create(COORDINATOR, "#ctx-fix", "other")
    with pytest.raises(NotAllowed):
        store.task_assign(REVIEWER, ready, team="other")
    decision = board.question(task, claim).data["decision_id"]
    with pytest.raises(NotAllowed):
        store.decision_answer(REVIEWER, decision, "overall")
    store.decision_answer(COORDINATOR, decision, "overall")
    request = store.review_request(BUILDER, task, claim.id, "abcdef0")
    passed = store.verdict(REVIEWER, task, "abcdef0", "pass", "", cause=request.id)
    with pytest.raises(NotAllowed):
        store.mark_done(REVIEWER, task, merged="abcdef1", cause=passed.id)


@pytest.mark.parametrize("reason, error", [
    ("", BlankText), ("   ", BlankText), ("x" * 501, TooLarge), ("\udcff", InvalidInput),
    ("\nreason", InvalidInput), ("reason\r", InvalidInput), ("reason\x1b[0", InvalidInput),
    ("reason\x85", InvalidInput),
])
def test_cancel_validates_reason(board, reason, error):
    task = board.create()
    with pytest.raises(error):
        store_tasks.cancel(board.store, COORDINATOR, task, reason)
    assert board.store.handoff(COORDINATOR, task).state == "ready"


@pytest.mark.parametrize("character", [
    "\u2028", "\u2029", "\u061c", "\u200e", "\u200f",
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
])
def test_cancel_rejects_line_separators_and_bidi_controls(board, character):
    task = board.create()
    with pytest.raises(InvalidInput):
        board.store.task_cancel(COORDINATOR, task, f"Before{character}after")
    assert board.store.handoff(COORDINATOR, task).state == "ready"


def test_cancel_allows_joiners_and_arabic_text(board):
    task = board.create()
    reason = "مراجعة 👩\u200d💻"
    assert board.store.task_cancel(COORDINATOR, task, reason).data["reason"] == reason


def test_cancel_accepts_500_unicode_characters(board):
    task = board.create()
    reason = "é" * 500
    assert store_tasks.cancel(board.store, COORDINATOR, task, reason).data["reason"] == reason


def test_done_cannot_be_cancelled(board):
    store = board.store
    task = board.create()
    with store._write():
        store._db.execute("UPDATE tasks SET state='done' WHERE id=?", (int(task[1:]),))
    with pytest.raises(InvalidTransition):
        store_tasks.cancel(store, COORDINATOR, task, "Superseded")


def test_cancel_replays_one_event_and_preserves_cause_conflict(board):
    store = board.store
    task = board.create()
    cause = store.post(COORDINATOR, task, "Retire this task").id
    event = store_tasks.cancel(store, COORDINATOR, task, "Superseded", cause)
    assert store_tasks.cancel(store, COORDINATOR, task, "Superseded", cause) == event
    assert store_tasks.cancel(store, COORDINATOR, task, "  Superseded  ") == event
    another_cause = store.post(COORDINATOR, task, "Confirm retirement").id
    assert store_tasks.cancel(store, COORDINATOR, task, "Superseded", another_cause) == event
    with pytest.raises(CauseReused):
        store_tasks.cancel(store, COORDINATOR, task, "Changed", another_cause)
    with pytest.raises(CauseReused):
        store_tasks.cancel(store, COORDINATOR, task, "Changed", cause)
    with pytest.raises(InvalidTransition):
        store_tasks.cancel(store, COORDINATOR, task, "Changed")
    assert sum(item.type == "task.cancel" for item in store.read_thread(COORDINATOR, task)) == 1


def test_cancel_ends_claim_and_notifies_holder_once(board, monkeypatch):
    store = board.store
    task, claim = board.start()
    ended = []
    monkeypatch.setattr(store, "_on_claim_end", ended.append)
    first = store_tasks.cancel(store, COORDINATOR, task, "Superseded")
    assert store_tasks.cancel(store, COORDINATOR, task, "Superseded") == first
    assert ended == [claim]
    with pytest.raises(ClaimLost):
        store.claim_status(BUILDER, task, claim.id)
    assert store._current_claim(store._task(int(task[1:]))) is None
    event, = [item for item in store.read_thread(BUILDER, task) if item.type == "claim.lost"]
    assert event.data["claim_id"] == claim.id
    assert event.data["agent"] == BUILDER
    assert BUILDER in event.recipients


def test_cancel_closes_review_pickup_and_cancels_its_reserved_wake(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, "abc1234")
    with store._write() as now:
        pickup = store._db.execute(
            "SELECT id,closed_at,wake_due FROM pickups WHERE request_id=?", (int(request.id[2:]),),
        ).fetchone()
        assert pickup["closed_at"] is None and pickup["wake_due"] is not None
        store._db.execute(
            "INSERT INTO wake_attempts(pickup_id,stage,agent,at,state) VALUES (?,'W',?,?,'reserved')",
            (pickup["id"], REVIEWER, now),
        )

    cancelled = store.task_cancel(COORDINATOR, task, "Superseded")
    result = store._db.execute(
        """SELECT p.closed_at,p.closed_reason,p.next_due,p.wake_due,w.state
           FROM pickups p JOIN wake_attempts w ON w.pickup_id=p.id
           WHERE p.id=? AND w.stage='W'""",
        (pickup["id"],),
    ).fetchone()
    assert tuple(result) == (cancelled.created_at, "done", None, None, "cancelled")


def test_cancel_rolls_back_claim_and_events_if_cancel_event_write_fails(board, monkeypatch):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, "abc1234")
    claim = store.claim_status(BUILDER, task, claim.id)
    writes = []
    ended = []

    def fail_second_event(event_id):
        writes.append(event_id)
        if len(writes) == 2:
            raise RuntimeError("synthetic write failure")

    monkeypatch.setattr(store, "_event_fault", fail_second_event)
    monkeypatch.setattr(store, "_on_claim_end", ended.append)
    with pytest.raises(RuntimeError, match="synthetic write failure"):
        store_tasks.cancel(store, COORDINATOR, task, "Superseded")
    assert len(writes) == 2
    assert ended == []
    assert store.handoff(COORDINATOR, task).state == "in_review"
    pickup = store._db.execute("SELECT closed_at FROM pickups WHERE request_id=?", (int(request.id[2:]),)).fetchone()
    assert pickup["closed_at"] is None
    active = store._current_claim(store._task(int(task[1:])))
    assert active is not None and store._claim_record(active) == claim
    assert not {"claim.lost", "task.cancel"}.intersection(item.type for item in store.read_thread(BUILDER, task))


def test_cancel_releases_reserved_files_for_a_new_task(board):
    store = board.store
    task = board.create()
    store_tasks.cancel(store, COORDINATOR, task, "Superseded")
    replacement = store.create_task(
        COORDINATOR, "#ctx-fix", "Reuse the file reservation", builder=BUILDER, reviewer=REVIEWER,
        owned_files=["context/clear.py"], team="claude",
    )
    assert replacement.task_id != task

def test_cancelled_task_cannot_be_reassigned(board):
    store = board.store
    task = board.create()
    store_tasks.cancel(store, COORDINATOR, task, "Superseded")
    with pytest.raises(InvalidTransition):
        store.task_assign(COORDINATOR, task, reviewer=REVIEWER)
