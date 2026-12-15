"""Pickup evidence in channel-scoped presence reads."""

from dataclasses import asdict

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER, legacy_channels
from helpers_server import CHANNEL


def _member(page, name):
    return next(member for member in page.agents if member.name == name)


def _who(board, name):
    return _member(board.store.who(BUILDER, CHANNEL), name)


def test_pickup_age_and_review_evidence_follow_open_obligations(board):
    store = board.store
    task, claim = board.start()
    room = store.sidebar_rooms([CHANNEL])[CHANNEL]
    assert asdict(_who(board, REVIEWER).pickup) == {
        "source": "w2", "open": 0, "oldest_request": None, "oldest_waited_s": None, "capped": False,
    }
    question = store.ask(BUILDER, room, f"@{REVIEWER}", "Please read the fictional notes.")
    board.clock.advance(7)
    request = store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    store.ack(REVIEWER, [request.id])
    board.clock.advance(11)

    reviewer = _who(board, REVIEWER)
    assert asdict(reviewer.pickup) == {
        "source": "w2", "open": 2, "oldest_request": question.id, "oldest_waited_s": 18, "capped": False,
    }
    owed, = reviewer.reviews_owed
    assert asdict(owed) == {"task": task, "request_event": request.id, "picked_up": False}

    store.pickup(REVIEWER, question.id)
    reviewer = _who(board, REVIEWER)
    assert reviewer.pickup.oldest_request == request.id
    assert reviewer.pickup.oldest_waited_s == 11
    store.pickup(REVIEWER, request.id)
    reviewer = _who(board, REVIEWER)
    assert reviewer.pickup.open == 0
    assert reviewer.reviews_owed[0].picked_up is True


def test_full_channel_window_preserves_observed_and_omitted_review_evidence(board):
    store = board.store
    task, claim = board.start()
    early = store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    subjects = [board.start()[0] for _ in range(3)]
    for index in range(49):
        store.ask(BUILDER, subjects[index // 17], f"@{REVIEWER}", f"Fictional question {index}?")
    exact = _who(board, REVIEWER)
    assert exact.pickup.capped and exact.pickup.open == 50

    later = store.create_task(COORDINATOR, CHANNEL, "Later review", builder=BUILDER, reviewer=OBSERVER)
    later_claim = store.claim(BUILDER, later.task_id, worktree=board.replacement)
    late = store.review_request(BUILDER, later.task_id, later_claim.id, "abcdef1" + "0" * 33)
    page = store.who(BUILDER, CHANNEL)
    reviewer = _member(page, REVIEWER)
    observer = _member(page, OBSERVER)
    assert reviewer.pickup.capped and reviewer.pickup.open == 50
    assert (reviewer.reviews_owed[0].request_event, reviewer.reviews_owed[0].picked_up) == (early.id, False)
    assert observer.pickup.capped and observer.pickup.open == 0
    assert (observer.reviews_owed[0].request_event, observer.reviews_owed[0].picked_up) == (late.id, None)


def test_owner_batch_reads_each_unique_channel_once_without_writes(board):
    store = board.store
    other = "other"
    for member in (BUILDER, REVIEWER):
        legacy_channels(store, member, [CHANNEL, other], team="claude")
    rooms = store.sidebar_rooms([CHANNEL, other])
    local = store.ask(BUILDER, rooms[CHANNEL], f"@{REVIEWER}", "Local fictional question?")
    board.clock.advance(9)
    foreign = store.ask(BUILDER, rooms[other], f"@{REVIEWER}", "Other fictional question?")
    changes = store._db.total_changes
    statements = []
    store._db.set_trace_callback(statements.append)
    try:
        pages = store.who_owner([CHANNEL, other, CHANNEL])
    finally:
        store._db.set_trace_callback(None)
    local_pickup = _member(pages[CHANNEL], REVIEWER).pickup
    foreign_pickup = _member(pages[other], REVIEWER).pickup
    assert (local_pickup.open, local_pickup.oldest_request, local_pickup.oldest_waited_s) == (1, local.id, 9)
    assert (foreign_pickup.open, foreign_pickup.oldest_request, foreign_pickup.oldest_waited_s) == (1, foreign.id, 0)
    reads = [sql for sql in statements if sql.lstrip().startswith(("SELECT", "WITH"))]
    assert len(reads) == 6
    assert sum("FROM pickups p" in sql for sql in reads) == 2
    assert store._db.total_changes == changes
