"""Explicit pickup, replay and transaction seams against a temporary store."""

from types import SimpleNamespace

import pytest

from agent_board import store as store_module
from agent_board import store_pickup_action
from agent_board.errors import BoardError, InvalidInput, NotAllowed
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER

_SHA = "a1b2c30" + "0" * 33
_OTHER_SHA = "f9e8d70" + "0" * 33


def test_reconcile_observes_final_pointers_in_the_writer(board, monkeypatch):
    seen = []

    def record(db, written, now):
        assert db.in_transaction
        for event_id, thread_id in written:
            (kind,) = db.execute("SELECT type FROM events WHERE id=?", (event_id,)).fetchone()
            if kind == "review.request":
                (current,) = db.execute("SELECT review_request_id FROM tasks WHERE id=?", (thread_id,)).fetchone()
                seen.append((current, event_id, now))

    monkeypatch.setattr(store_module, "store_pickup", SimpleNamespace(reconcile=record), raising=False)
    task, claim = board.start()
    request = board.store.review_request(BUILDER, task, claim.id, _SHA)
    event_id = int(request.id.removeprefix("e-"))
    assert seen == [(event_id, event_id, board.clock.now())]


def test_reconcile_sees_committed_expiry_but_not_refused_events(board, monkeypatch):
    seen = []

    def record(db, written, now):
        assert db.in_transaction
        for event_id, _ in written:
            (kind,) = db.execute("SELECT type FROM events WHERE id=?", (event_id,)).fetchone()
            seen.append(kind)

    monkeypatch.setattr(store_module, "store_pickup", SimpleNamespace(reconcile=record), raising=False)
    store = board.store
    task, _ = board.start()
    seen.clear()
    board.clock.advance(600)
    with pytest.raises(InvalidInput), store._thread_write(BUILDER, task) as (row, now):
        store._append(row, "post", BUILDER, now, {"text": "discarded"})
        raise InvalidInput()

    assert seen == ["claim.stale"]
    assert store.handoff(BUILDER, task).state == "stale"
    assert store._written == []


def test_pickup_fences_review_and_replay_cannot_close_new_target(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, _SHA)
    with pytest.raises(NotAllowed):
        store.pickup(OBSERVER, request.id)
    with pytest.raises(BoardError, match="stale_pickup"):
        store.pickup(REVIEWER, request.id, commit=_OTHER_SHA)
    receipt = store.pickup(REVIEWER, request.id)
    assert (receipt.type, receipt.cause, receipt.data) == (
        "pickup", request.id, {"request": request.id, "commit": _SHA},
    )
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    changes = store._db.total_changes
    assert store.pickup(REVIEWER, request.id, commit=_SHA.upper()) == receipt
    assert store._db.total_changes == changes
    assert store.open_pickups(OBSERVER, "#ctx-fix")[0].target == OBSERVER
    assert store.pickup(OBSERVER, request.id).id != receipt.id


def test_review_without_receipt_is_stale_after_request_changes(board):
    task, claim = board.start()
    store = board.store
    request = store.review_request(BUILDER, task, claim.id, _SHA)
    new = store.review_request(BUILDER, task, claim.id, _OTHER_SHA)
    with pytest.raises(BoardError, match="stale_pickup"):
        store.pickup(REVIEWER, request.id)
    assert store.pickup(REVIEWER, new.id).data["commit"] == _OTHER_SHA


def test_question_pickup_in_room_uses_current_route_and_delivers_receipt(board):
    store = board.store
    subject = store.sidebar_rooms(["#ctx-fix"])["#ctx-fix"]
    request = store.ask(BUILDER, subject, f"@{REVIEWER}", "Read the fictional review notes?")
    with pytest.raises(NotAllowed):
        store.pickup("owner", request.id)
    with pytest.raises(NotAllowed):
        store.pickup(OBSERVER, request.id)
    with pytest.raises(InvalidInput):
        store.pickup(REVIEWER, request.id, commit=_SHA)
    receipt = store.pickup(REVIEWER, request.id)
    assert receipt.cause == request.id and receipt.data == {"request": request.id}
    assert receipt in store.inbox(BUILDER)
    assert store.pickup(REVIEWER, request.id) == receipt


def test_question_pickup_follows_lead_handover(board):
    store = board.store
    subject = store.sidebar_rooms(["#ctx-fix"])["#ctx-fix"]
    request = store.ask(BUILDER, subject, "@lead", "Check the fictional notes?")
    assert request.recipients == (COORDINATOR,)
    store.lead_take(OBSERVER, "#ctx-fix", replace=True, expect=f"{COORDINATOR}:1")

    with pytest.raises(NotAllowed):
        store_pickup_action.pickup_with_request(store, COORDINATOR, request.id)

    receipt, original = store_pickup_action.pickup_with_request(store, OBSERVER, request.id)
    assert (receipt.author, receipt.cause, original.id) == (OBSERVER, request.id, request.id)
    assert receipt in store.inbox(BUILDER)
    assert store.open_pickups(OBSERVER, "#ctx-fix") == []
    changes = store._db.total_changes
    assert store_pickup_action.pickup_with_request(store, OBSERVER, request.id) == (receipt, original)
    assert store._db.total_changes == changes


def test_reconciler_failure_rolls_back_event_and_clears_written(board, monkeypatch):
    calls = []

    def reject(db, written, now):
        calls.extend(written)
        raise InvalidInput("fixture reconciliation failure")

    store = board.store
    task = board.create()
    monkeypatch.setattr(store_module, "store_pickup", SimpleNamespace(reconcile=reject), raising=False)
    with pytest.raises(InvalidInput, match="fixture reconciliation failure"):
        store.post(BUILDER, task, "Will roll back")
    assert len(calls) == 1
    assert [event.type for event in store.read_thread(BUILDER, task, snapshot=True)] == ["task.create"]
    assert store._written == []


def test_pickup_due_passes_writer_clock_limit_and_reserver(board, monkeypatch):
    from agent_board import store_pickup_due

    calls = []

    def reserve(*args):
        return None

    def tick(store, now, *, limit, reserve):
        assert store._db.in_transaction
        calls.append((now, limit, reserve))
        return store_pickup_due.DueBatch(0, 0, ())

    monkeypatch.setattr(store_pickup_due, "tick", tick)
    assert board.store.pickup_due(limit=7, reserve=reserve).processed == 0
    assert board.store.pickup_due(reserve=reserve).processed == 0
    assert calls == [(board.clock.now(), 7, reserve), (board.clock.now(), store_pickup_due._BATCH_LIMIT, reserve)]


def test_question_rejects_commit_before_recording_a_receipt(board):
    store = board.store
    task = board.create()
    request = store.ask(BUILDER, task, f"@{REVIEWER}", "Check the release note?")
    with store._write() as now:
        store._db.execute(
            """
            INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at)
            VALUES(?,?,'question',?,?,?) ON CONFLICT DO NOTHING
            """,
            (int(request.id[2:]), int(task[1:]), request.data["question_id"], REVIEWER, now),
        )
    with pytest.raises(InvalidInput):
        store.pickup(REVIEWER, request.id, commit=_SHA)
    assert store._db.execute("SELECT COUNT(*) FROM action_results WHERE action='pickup'").fetchone()[0] == 0


def test_pickup_receipt_delivers_to_requester_and_current_nudged_members_only(board):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, _SHA)
    request_id, thread_id = int(request.id[2:]), int(task[1:])
    outsider = store.join("other-channel", "codex", channels=["unrelated"]).name
    with store._write() as now:
        (pickup_id,) = store._db.execute(
            "SELECT id FROM pickups WHERE request_id=? AND closed_at IS NULL", (request_id,),
        ).fetchone()
        nudge = store._write_event(
            thread_id, "pickup.nudge", None, "in_review", now, {"request": request.id, "stage": 1},
            {REVIEWER, OBSERVER, outsider}, cause=request_id,
        )
        store._db.execute(
            "INSERT INTO pickup_nudges(pickup_id,stage,event_id) VALUES(?,1,?)",
            (pickup_id, int(nudge.id[2:])),
        )

    receipt = store.pickup(REVIEWER, request.id)
    assert receipt in store.inbox(BUILDER)
    assert receipt in store.inbox(OBSERVER)
    assert receipt not in store.inbox(REVIEWER)
    assert receipt not in store.inbox(outsider)
    assert receipt not in store.inbox("owner")


@pytest.mark.parametrize("other_picked", [False, True])
def test_returning_reviewer_reuses_receipt_and_closes_new_obligation(board, other_picked):
    store = board.store
    task, claim = board.start()
    request = store.review_request(BUILDER, task, claim.id, _SHA)
    original = store.pickup(REVIEWER, request.id)
    store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    if other_picked:
        store.pickup(OBSERVER, request.id)
    store.task_assign(COORDINATOR, task, reviewer=REVIEWER)

    assert store.open_pickups(REVIEWER, "#ctx-fix")[0].target == REVIEWER
    before = store._db.execute("SELECT COUNT(*) FROM events WHERE type='pickup'").fetchone()[0]
    board.clock.advance(5)
    assert store.pickup(REVIEWER, request.id, commit=_SHA) == original

    assert store.open_pickups(REVIEWER, "#ctx-fix") == []
    receipt, closed_at, reason, next_due, wake_due = store._db.execute(
        """SELECT pickup_event_id,closed_at,closed_reason,next_due,wake_due
           FROM pickups WHERE request_id=? ORDER BY id DESC LIMIT 1""",
        (int(request.id[2:]),),
    ).fetchone()
    assert (receipt, closed_at, reason) == (int(original.id[2:]), board.clock.now(), "picked")
    assert next_due is None and wake_due is None
    assert store._db.execute("SELECT COUNT(*) FROM events WHERE type='pickup'").fetchone()[0] == before
    changes = store._db.total_changes
    assert store.pickup(REVIEWER, request.id) == original
    assert store._db.total_changes == changes


@pytest.mark.parametrize("kind", ["assignment", "question", "decision"])
def test_non_review_pickup_replay_does_not_recheck_a_closed_obligation(board, monkeypatch, kind):
    store = board.store
    if kind == "assignment":
        task = board.create()
        request = store.read_thread(BUILDER, task, snapshot=True)[0]
    elif kind == "question":
        subject = store.sidebar_rooms(["#ctx-fix"])["#ctx-fix"]
        request = store.ask(REVIEWER, subject, f"@{BUILDER}", "Read the fictional notes?")
    else:
        task, claim = board.start()
        asked = board.question(task, claim)
        request = store.decision_answer(COORDINATOR, asked.data["decision_id"], "overall")

    receipt, original = store_pickup_action.pickup_with_request(store, BUILDER, request.id)
    changes = store._db.total_changes
    checked = []
    current_obligation = store_pickup_action._current_obligation

    def record(*args):
        checked.append(args[2:])
        return current_obligation(*args)

    monkeypatch.setattr(store_pickup_action, "_current_obligation", record)
    assert store_pickup_action.pickup_with_request(store, BUILDER, request.id) == (receipt, original)
    assert not checked
    assert store._db.total_changes == changes
