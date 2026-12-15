"""Pickup transitions under the ordinary store transaction seam."""

import pytest

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER


REVIEW_COMMIT = "a" * 40
NEXT_COMMIT = "d" * 40
MERGED_COMMIT = "f" * 40


def _id(event):
    return int(event.id[2:])


def _row(store, request, slot=0):
    row = store._db.execute(
        "SELECT * FROM pickups WHERE request_id=? AND slot=? ORDER BY id DESC LIMIT 1", (_id(request), slot)
    ).fetchone()
    assert row is not None
    return dict(row)


def _review(board):
    task, claim = board.start()
    return task, claim, board.store.review_request(BUILDER, task, claim.id, REVIEW_COMMIT)


def _ask(store, task):
    return store.ask(BUILDER, task, f"@{REVIEWER}", "Which example?")


@pytest.mark.parametrize("evidence", ["post", "question.ask", "verdict"])
def test_review_only_picked_by_reviewer_with_related_evidence(board, evidence):
    store = board.store
    task, _, request = _review(board)
    first = _row(store, request)
    assert (first["key"], first["target"], first["stage"]) == (REVIEW_COMMIT, REVIEWER, 0)
    assert first["wake_due"] == first["next_due"] == first["armed_at"] + 120
    store.ack(REVIEWER, [request.id])
    store.post(OBSERVER, task, "Reading", cause=request.id)
    store.post(REVIEWER, task, "Another topic")
    assert _row(store, request) == first
    if evidence == "verdict":
        event = store.verdict(REVIEWER, task, REVIEW_COMMIT, "pass", "Verified", cause=request.id)
    elif evidence == "question.ask":
        event = store.ask(REVIEWER, task, f"@{BUILDER}", "Example?", cause=request.id)
        assert _row(store, event)["closed_at"] is None
    else:
        event = store.post(REVIEWER, task, "Reading", cause=request.id)
    row = _row(store, request)
    assert row["closed_reason"] == "picked"
    assert row["pickup_event_id"] == _id(event)


def test_answers_close_question_named_by_answer_even_with_unrelated_cause(board):
    store, task = board.store, board.create()
    first, second = _ask(store, task), _ask(store, task)
    answer = store.answer(REVIEWER, second.data["question_id"], "Second", cause=first.id)
    assert _row(store, second)["pickup_event_id"] == _id(answer)
    assert _row(store, first)["closed_at"] is None
    store.answer(BUILDER, first.data["question_id"], "Resolved")
    assert _row(store, first)["closed_reason"] == "answered"


@pytest.mark.parametrize("budget", ["initial", "retry", "backfilled", "spent", "picked"])
def test_supersede_inherits_only_outstanding_budget(board, budget):
    store = board.store
    task, claim, previous = _review(board)
    if budget == "picked":
        store.post(REVIEWER, task, "Reading", cause=previous.id)
    if budget in {"retry", "backfilled", "spent"}:
        store._db.execute("UPDATE pickups SET wake_due=?, stage=?, next_due=?, paused_s=5 WHERE request_id=?",
                          (705 if budget == "retry" else None, int(budget == "spent"),
                           1905 if budget == "spent" else 705, _id(previous)))
    prior = _row(store, previous)
    board.clock.advance(10)
    current = store.review_request(BUILDER, task, claim.id, NEXT_COMMIT)
    row = _row(store, current)
    assert row["key"] == NEXT_COMMIT and row["pickup_event_id"] is None
    if budget == "picked":
        assert _row(store, previous)["closed_reason"] == "picked"
        assert row["armed_at"] == board.clock.now()
    else:
        assert _row(store, previous)["closed_reason"] == "superseded"
        for key in ("armed_at", "paused_s", "stage", "next_due", "wake_due"):
            assert row[key] == prior[key]


@pytest.mark.parametrize("picked", [False, True])
def test_assign_reviewer_retargets_only_review_and_preserves_receipt(board, picked):
    store = board.store
    task, _, request = _review(board)
    question = _ask(store, task)
    first = _row(store, request)
    if picked:
        store.post(REVIEWER, task, "Reading", cause=request.id)
    board.clock.advance(10)
    store.task_assign(COORDINATOR, task, reviewer=COORDINATOR)
    current = _row(store, request)
    assert current["target"] == COORDINATOR and current["closed_at"] is None
    assert (current["id"] != first["id"]) == picked
    assert current["armed_at"] == (board.clock.now() if picked else first["armed_at"])
    assert _row(store, question)["target"] == REVIEWER


def test_owner_pause_shifts_deadlines_without_resetting_start(board):
    store = board.store
    task, claim = board.start()
    request = _ask(store, task)
    first = _row(store, request)
    board.clock.advance(10)
    decision = board.question(task, claim)
    paused = _row(store, request)
    assert paused["paused_at"] == board.clock.now() and paused["next_due"] is None
    board.clock.advance(600)
    store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    row = _row(store, request)
    assert row["paused_at"] is None and row["paused_s"] == 600
    assert row["armed_at"] == first["armed_at"]
    assert row["next_due"] == row["wake_due"] == first["wake_due"] + 600


def test_evidence_is_slot_specific_and_supersede_closes_all_slots(board):
    store = board.store
    task, claim, request = _review(board)
    store._db.execute(
        "INSERT INTO pickups(request_id,thread_id,kind,slot,key,target,armed_at) "
        "SELECT request_id,thread_id,kind,1,key,?,armed_at FROM pickups WHERE request_id=?",
        (COORDINATOR, _id(request)),
    )
    store.post(REVIEWER, task, "Reviewing", cause=request.id)
    assert _row(store, request)["closed_reason"] == "picked"
    assert _row(store, request, 1)["closed_at"] is None
    store.review_request(BUILDER, task, claim.id, NEXT_COMMIT)
    assert _row(store, request, 1)["closed_reason"] == "superseded"


def test_direct_request_and_reassignment_copy_to_helper_parent_atomically(board):
    store = board.store
    parent = store.join("parent", "claude", channels=["#ctx-fix"], team="claude")
    store.join("helper", "claude", parent=parent)
    task, _, request = _review(board)
    question = store.ask(BUILDER, task, "@helper", "Which example?")
    store.task_assign(COORDINATOR, task, reviewer="helper")
    ids = [r[0] for r in store._db.execute(
        "SELECT event_id FROM parent_copies WHERE parent='parent' AND for_agent='helper' ORDER BY event_id"
    )]
    assert ids == [_id(request), _id(question)]
    store.ack("parent", [request.id, question.id])
    assert _row(store, request)["closed_at"] is _row(store, question)["closed_at"] is None


def test_legacy_seed_reconciles_normally_after_backfill(tmp_path, monkeypatch):
    from contextlib import closing

    from agent_board.clock import FakeClock
    from agent_board.store import Store
    from conftest import init_git
    from test_store_migrate import seed_v4

    path = tmp_path / "legacy.db"
    checkout = tmp_path / "checkout"
    init_git(checkout)
    with seed_v4(path, monkeypatch) as store:
        store.join("chief", "claude")
        store.lead_take("chief", "general")
        store.join("builder", "codex", team="claude")
        task = store.create_task("chief", "general", "Legacy", builder="builder", reviewer="chief").task_id
        claim = store.claim("builder", task, worktree=checkout)
        review = store.review_request("builder", task, claim.id, REVIEW_COMMIT)
        question = store.ask("builder", task, "@lead", "Which example?")
    with closing(Store(path, clock=FakeClock(500))) as store:
        for request in (review, question):
            row = _row(store, request)
            assert row["target"] == "chief" and row["wake_due"] is None
            assert row["next_due"] == 1100
            receipt = store.post("chief", task, "Reading", cause=request.id)
            assert _row(store, request)["pickup_event_id"] == _id(receipt)


def test_done_retires_unanswered_question_without_pickup(board):
    store = board.store
    task, _, request = _review(board)
    question = _ask(store, task)
    verdict = store.verdict(REVIEWER, task, REVIEW_COMMIT, "pass", "Checked", cause=request.id)
    store.mark_done(COORDINATOR, task, merged=MERGED_COMMIT, cause=verdict.id)
    row = _row(store, question)
    assert row["closed_reason"] == "done"
    assert row["pickup_event_id"] is row["next_due"] is row["wake_due"] is None


def test_second_open_obligation_in_same_slot_is_refused(board):
    import sqlite3

    _, _, request = _review(board)
    db = board.store._db
    with pytest.raises(sqlite3.IntegrityError, match=r"UNIQUE constraint failed: pickups[.]request_id, pickups[.]slot"):
        db.execute(
            "INSERT INTO pickups(request_id,thread_id,kind,slot,key,target,armed_at) "
            "SELECT request_id,thread_id,kind,slot,key,target,armed_at FROM pickups WHERE request_id=?",
            (_id(request),),
        )


def test_lead_handover_preserves_open_and_picked_obligations(board):
    store = board.store
    task, _ = board.start()
    first = store.ask(BUILDER, task, "@lead", "First?")
    second = store.ask(BUILDER, task, "@lead", "Second?")
    receipt = store.post(COORDINATOR, task, "Reading", cause=first.id)
    before = [_row(store, q)["id"] for q in (first, second)]
    store.lead_take(OBSERVER, "#ctx-fix", replace=True, expect=f"{COORDINATOR}:1")
    assert [_row(store, q)["id"] for q in (first, second)] == before
    assert _row(store, first)["pickup_event_id"] == _id(receipt)
    pending = store.open_pickups(OBSERVER, "#ctx-fix")
    assert [(p.request, p.target) for p in pending] == [(second.id, OBSERVER)]


def test_new_question_on_done_task_does_not_arm_pickup(board):
    store = board.store
    task, _, request = _review(board)
    verdict = store.verdict(REVIEWER, task, REVIEW_COMMIT, "pass", "Checked", cause=request.id)
    store.mark_done(COORDINATOR, task, merged=MERGED_COMMIT, cause=verdict.id)
    question = _ask(store, task)
    assert question.type == "question.ask"
    assert store._db.execute("SELECT 1 FROM pickups WHERE request_id=?", (_id(question),)).fetchone() is None


@pytest.mark.parametrize("paused", [False, True])
def test_pool_replacing_a_picked_primary_rearms_the_review_for_the_successor(board, paused):
    from agent_board import store_review

    store = board.store
    parent = store.join("parent", "claude", channels=["#ctx-fix"], team="claude")
    store.join("helper", "claude", parent=parent)
    task, claim, request = _review(board)
    store.post(REVIEWER, task, "Reading", cause=request.id)
    first = _row(store, request)
    assert first["closed_reason"] == "picked"
    if paused:
        board.question(task, claim)
    board.clock.advance(10)
    store_review.set_pool(store, COORDINATOR, task, ["helper", REVIEWER])
    current = _row(store, request)
    assert current["id"] != first["id"] and current["closed_at"] is None
    assert current["target"] == "helper" and current["armed_at"] == board.clock.now()
    assert (current["paused_at"] is not None) == paused
    copies = [r[0] for r in store._db.execute(
        "SELECT event_id FROM parent_copies WHERE parent='parent' AND for_agent='helper'"
    )]
    assert copies == [_id(request)]
    if not paused:
        receipt = store.pickup("helper", request.id)
        assert receipt.type == "pickup"
        assert _row(store, request)["closed_reason"] == "picked"


def test_pool_returning_the_primary_role_reopens_its_acked_request(board):
    from agent_board import store_review

    store = board.store
    store.join("desk", "claude", channels=["#ctx-fix"], team="claude")
    task, _, request = _review(board)
    store.ack(REVIEWER, [request.id])
    store_review.set_pool(store, COORDINATOR, task, ["desk", REVIEWER])
    assert request.id not in {event.id for event in store.inbox(REVIEWER)}
    store_review.set_pool(store, COORDINATOR, task, [REVIEWER, "desk"])
    assert request.id in {event.id for event in store.inbox(REVIEWER)}
