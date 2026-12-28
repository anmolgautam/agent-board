"""Reviewer pools, lead-accepted deltas and the shared review-authority gate."""

import multiprocessing
import time

import pytest

from agent_board import api, store_eligibility
from agent_board.errors import CauseReused, InvalidInput, NotAllowed, NotFound, NotInTeam, StaleVerdict, TooLarge
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER
from waits import MUST_HAPPEN

CHANNEL = "#ctx-fix"
DESK = "claude-desk-2"  # same kind as the reviewer, a different model from the codex builder
CURSOR = "cursor-desk"
CODEX_DESK = "codex-desk"  # same model as the builder
GUEST = "guest-claude"  # stand-in for a guest owner's agent until guest identities exist
COMMIT = "a" * 40
OTHER_COMMIT = "d" * 40


def _call(store, actor, method, path, **values):
    return api.dispatch(store, store._agent(actor), method, path, values)


def _pool(store, actor, task, *members):
    return _call(store, actor, "POST", f"/tasks/{task}/reviewer-pool", members=list(members))


def _accept(store, actor, task, commit=COMMIT, reason="One-line delta, reviewed in the thread"):
    return _call(store, actor, "POST", f"/tasks/{task}/review/accept", commit=commit, reason=reason)


@pytest.fixture
def review(board):
    for name, kind in [(DESK, "claude"), (CURSOR, "cursor"), (CODEX_DESK, "codex"), (GUEST, "claude")]:
        board.store.join(name, kind, channels=[CHANNEL], team="claude")
    task, claim = board.start()
    return board, task, claim


def _request(board, task, claim, commit=COMMIT):
    return board.store.review_request(BUILDER, task, claim.id, commit)


def test_same_model_is_one_predicate_for_create_assign_and_claim(board, monkeypatch):
    monkeypatch.setattr(store_eligibility, "_same_model", lambda db, left, right: "0", raising=False)
    created = board.store.create_task(COORDINATOR, CHANNEL, "codex pair", builder=BUILDER, reviewer=REPLACEMENT,
                                      owned_files=["pair/a.py"])
    other = board.create()
    assigned = board.store.task_assign(COORDINATOR, other, reviewer=REPLACEMENT)
    claim = board.store.claim(BUILDER, other, worktree=board.worktree)
    assert created.data["reviewer"] == REPLACEMENT
    assert assigned.data == {"builder": BUILDER, "reviewer": REPLACEMENT, "team": "claude"}
    assert claim.task_id == other


def test_same_model_compares_agent_kinds(review):
    board, task, _ = review
    db, row = board.store._db, board.store._task(int(task[1:]))
    assert store_eligibility.reviewer_refusal(db, CODEX_DESK, row) == "reviewer_kind"
    assert store_eligibility.reviewer_refusal(db, REVIEWER, row) is None


# Setting a pool.

def test_lead_sets_pool_and_first_member_becomes_the_reviewer(review):
    board, task, _ = review
    event = _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    assert event["type"] == "review.pool" and event["author"] == COORDINATOR
    assert event["data"] == {"reviewer": REVIEWER, "members": [REVIEWER, DESK, CURSOR]}
    assert {DESK, CURSOR} <= set(event["recipients"])
    assert board.store.handoff(BUILDER, task).reviewer == REVIEWER
    with board.store._read():
        row = board.store._task(int(task[1:]))
        assert store_eligibility.reviewer_pool(board.store._db, row) == (REVIEWER, DESK, CURSOR)


def test_pool_primary_must_be_another_model_than_the_bound_builder(review):
    board, task, _ = review
    with pytest.raises(NotAllowed) as refused:
        _pool(board.store, COORDINATOR, task, CODEX_DESK, DESK)
    assert refused.value.details["reason"] == "reviewer_kind"
    # A same-model member may sit later in the pool; the verdict path refuses it on its own.
    assert _pool(board.store, COORDINATOR, task, DESK, CODEX_DESK)["data"]["reviewer"] == DESK


def test_pool_members_are_validated(review):
    board, task, _ = review
    board.store.join("claude-elsewhere", "claude", channels=["#other"])
    with pytest.raises(NotInTeam):
        _pool(board.store, COORDINATOR, task, REVIEWER, "claude-elsewhere")
    with pytest.raises(NotFound):
        _pool(board.store, COORDINATOR, task, REVIEWER, "nobody-here")
    with pytest.raises(InvalidInput):
        _pool(board.store, COORDINATOR, task, REVIEWER, DESK, REVIEWER)
    with pytest.raises(InvalidInput):
        _pool(board.store, COORDINATOR, task)
    with pytest.raises(InvalidInput):
        _call(board.store, COORDINATOR, "POST", f"/tasks/{task}/reviewer-pool", members=REVIEWER)


def test_pool_size_limit_refuses_one_over_and_takes_ten_times_a_realistic_pool(review):
    board, task, _ = review
    limit = store_eligibility.MAX_REVIEWER_POOL
    assert limit == 32  # a realistic pool is two or three review desks
    names = [f"claude-desk-x{number}" for number in range(limit + 1)]
    for name in names:
        board.store.join(name, "claude", channels=[CHANNEL], team="claude")
    with pytest.raises(TooLarge):
        _pool(board.store, COORDINATOR, task, *names)
    assert len(_pool(board.store, COORDINATOR, task, *names[:limit])["data"]["members"]) == limit


def test_pool_on_a_closed_task_is_refused(review):
    board, task, _ = review
    board.store.task_cancel(COORDINATOR, task, "superseded")
    with pytest.raises(Exception) as refused:
        _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    assert refused.value.code == "invalid_transition"


def test_review_request_reaches_every_pool_member(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    assert {REVIEWER, DESK, CURSOR} <= set(request.recipients)


def test_pool_set_during_review_hands_the_open_request_to_new_members(review):
    board, task, claim = review
    request = _request(board, task, claim)
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    assert request.id in [event.id for event in board.store.inbox(DESK)]


def test_reassigning_a_single_reviewer_ends_the_pool(review):
    board, task, _ = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    board.store.task_assign(COORDINATOR, task, reviewer=REVIEWER)
    with board.store._read():
        assert store_eligibility.reviewer_pool(board.store._db, board.store._task(int(task[1:]))) == ()


def test_assigning_only_a_builder_keeps_the_pool(board):
    for name, kind in [(DESK, "claude")]:
        board.store.join(name, kind, channels=[CHANNEL], team="claude")
    task = board.create()
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, builder=REPLACEMENT)
    with board.store._read():
        assert store_eligibility.reviewer_pool(board.store._db, board.store._task(int(task[1:]))) == (REVIEWER, DESK)


# Owner and guest: one gate decides who shapes a task's review.

def test_guest_agent_cannot_add_itself_to_a_host_task_pool(review):
    board, task, _ = review
    for actor in (GUEST, DESK, BUILDER):
        with pytest.raises(NotAllowed) as refused:
            _pool(board.store, actor, task, REVIEWER, actor)
        assert refused.value.details["reason"] == "not_lead"
    assert _pool(board.store, COORDINATOR, task, REVIEWER, DESK)["type"] == "review.pool"


# Verdicts from pool members.

def test_any_eligible_pool_member_posts_the_verdict(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    verdict = board.store.verdict(DESK, task, COMMIT, "pass", "delta reviewed", cause=request.id)
    assert (verdict.type, verdict.author, verdict.state) == ("verdict", DESK, "passed_review")
    assert board.store.verdict(DESK, task, COMMIT, "pass", "delta reviewed", cause=request.id) == verdict


def test_pool_member_of_the_builders_model_is_refused(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, CODEX_DESK)
    request = _request(board, task, claim)
    with pytest.raises(NotAllowed) as refused:
        board.store.verdict(CODEX_DESK, task, COMMIT, "pass", "", cause=request.id)
    assert refused.value.details["reason"] == "reviewer_kind"
    assert board.store.verdict(REVIEWER, task, COMMIT, "pass", "", cause=request.id).author == REVIEWER


@pytest.mark.parametrize("settlement", ["verdict", "accept"])
def test_generic_pool_members_are_checked_by_tool_slug(board, settlement):
    store = board.store
    store.join("gemini-builder", "other", channels=[CHANNEL], team="claude", tool="Gemini CLI")
    store.join("gemini-reviewer", "other", channels=[CHANNEL], team="claude", tool=".GEMINI-pro")
    store.join("aider-reviewer", "other", channels=[CHANNEL], team="claude", tool="Aider")
    task = store.create_task(COORDINATOR, CHANNEL, "Generic tools", team="claude",
                             builder="gemini-builder", reviewer=REVIEWER).task_id
    _pool(store, COORDINATOR, task, "aider-reviewer", "gemini-reviewer")
    claim = store.claim("gemini-builder", task, worktree=board.worktree)
    request = store.review_request("gemini-builder", task, claim.id, COMMIT)

    if settlement == "verdict":
        with pytest.raises(NotAllowed) as refused:
            store.verdict("gemini-reviewer", task, COMMIT, "pass", "", cause=request.id)
        assert refused.value.details["reason"] == "reviewer_kind"
        assert store.verdict("aider-reviewer", task, COMMIT, "pass", "", cause=request.id).author == "aider-reviewer"
    else:
        store.post("gemini-reviewer", task, "Reviewed the delta")
        with pytest.raises(NotFound, match="review post"):
            _accept(store, COORDINATOR, task)
        store.post("aider-reviewer", task, "Reviewed the delta")
        assert _accept(store, COORDINATOR, task)["data"]["reviewer"] == "aider-reviewer"


def test_builder_in_the_pool_never_reviews_its_own_task(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, BUILDER, DESK)
    with board.store._write():  # DESK once held a claim on this task, as a replaced builder would
        board.store._db.execute(
            "INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)", (int(task[1:]), DESK),
        )
    request = _request(board, task, claim)
    for former in (BUILDER, DESK):
        with pytest.raises(NotAllowed) as refused:
            board.store.verdict(former, task, COMMIT, "pass", "", cause=request.id)
        assert refused.value.details["reason"] == "same_builder"


def test_agent_outside_the_pool_is_refused(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    request = _request(board, task, claim)
    for outsider in (OBSERVER, GUEST, COORDINATOR):
        with pytest.raises(NotAllowed):
            board.store.verdict(outsider, task, COMMIT, "pass", "", cause=request.id)


def test_pool_members_lose_review_rights_when_a_single_reviewer_replaces_the_pool(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    request = _request(board, task, claim)
    with pytest.raises(NotAllowed):
        board.store.verdict(DESK, task, COMMIT, "pass", "", cause=request.id)
    assert board.store.verdict(OBSERVER, task, COMMIT, "pass", "", cause=request.id).author == OBSERVER


def test_second_pool_verdict_on_the_same_request_is_stale(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CURSOR)
    request = _request(board, task, claim)
    board.store.verdict(CURSOR, task, COMMIT, "findings", "P2 naming", cause=request.id)
    with pytest.raises(StaleVerdict):
        board.store.verdict(DESK, task, COMMIT, "pass", "", cause=request.id)
    assert board.store._db.execute("SELECT count(*) FROM verdicts").fetchone()[0] == 1


def _verdict_worker(path, task, actor, commit, cause, barrier, results):
    from agent_board.clock import FakeClock
    from agent_board.errors import BoardError
    from agent_board.store import Store

    store = Store(path, clock=FakeClock(100), busy_timeout=15)
    try:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            event = store.verdict(actor, task, commit, "pass", f"{actor} looked", cause=cause)
        except BoardError as error:
            results.put((actor, error.code))
        else:
            results.put((actor, event.id))
    finally:
        store.close()


def test_six_pool_members_race_in_real_processes_and_one_verdict_counts(review):
    board, task, claim = review
    desks = [f"claude-race-{number}" for number in range(6)]
    for name in desks:
        board.store.join(name, "claude", channels=[CHANNEL], team="claude")
    _pool(board.store, COORDINATOR, task, *desks)
    request = _request(board, task, claim)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(len(desks))
    results = context.Queue()
    workers = [
        context.Process(target=_verdict_worker, args=(board.path, task, name, COMMIT, request.id, barrier, results))
        for name in desks
    ]
    try:
        for process in workers:
            process.start()
        deadline = time.monotonic() + 30
        for process in workers:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
            assert process.exitcode == 0
        outcomes = dict(results.get(timeout=max(0.0, deadline - time.monotonic())) for _ in workers)
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
    winners = {actor: outcome for actor, outcome in outcomes.items() if outcome.startswith("e-")}
    assert len(winners) == 1, outcomes
    assert sorted(outcome for outcome in outcomes.values() if not outcome.startswith("e-")) == ["stale_verdict"] * 5
    (winner, event_id), = winners.items()
    rows = board.store._db.execute("SELECT request_id, event_id FROM verdicts").fetchall()
    assert [tuple(row) for row in rows] == [(int(request.id[2:]), int(event_id[2:]))]
    verdicts = [event for event in board.store.read_thread(BUILDER, task, limit=50) if event.type == "verdict"]
    assert [(event.id, event.author) for event in verdicts] == [(event_id, winner)]


# The lead's acceptance of a delta reviewed only in a post.

def _reviewed_in_post(board, task, claim, author=DESK, members=(REVIEWER, DESK)):
    _pool(board.store, COORDINATOR, task, *members)
    request = _request(board, task, claim)
    post = board.store.post(author, task, f"Delta at {COMMIT} reviewed: no findings")
    return request, post


def test_lead_accepts_a_delta_a_pool_member_reviewed_in_a_post(review):
    board, task, claim = review
    request, post = _reviewed_in_post(board, task, claim)
    accepted = _accept(board.store, COORDINATOR, task)
    assert (accepted["type"], accepted["author"], accepted["state"]) == ("review.accept", COORDINATOR, "passed_review")
    assert accepted["cause"] == request.id
    assert accepted["data"] == {
        "commit": COMMIT, "reason": "One-line delta, reviewed in the thread", "result": "pass",
        "review_post": post.id, "reviewer": DESK,
        "reviewer_kind": "claude", "reviewer_tool": None, "builder": BUILDER, "builder_kind": "codex",
        "builder_tool": None, "reviewer_set_by": COORDINATOR, "shared_parent": False, "basis": "different_tool",
        "connection_evidence": "unknown",
    }
    assert BUILDER in accepted["recipients"]
    assert [event.type for event in board.store.read_thread(BUILDER, task, limit=50)].count("verdict") == 0
    assert board.store.handoff(BUILDER, task).state == "passed_review"
    done = board.store.mark_done(COORDINATOR, task, merged=OTHER_COMMIT, cause=accepted["id"])
    assert done.state == "done"


def test_accept_with_a_single_assigned_reviewers_post(review):
    board, task, claim = review
    _request(board, task, claim)
    post = board.store.post(REVIEWER, task, "Reviewed the delta, fine")
    assert _accept(board.store, COORDINATOR, task)["data"]["review_post"] == post.id


def test_accept_refuses_a_commit_that_is_not_the_current_review_request(review):
    board, task, claim = review
    _reviewed_in_post(board, task, claim)
    with pytest.raises(StaleVerdict):
        _accept(board.store, COORDINATOR, task, commit=OTHER_COMMIT)


def test_accept_refuses_before_any_review_request(board):
    board.store.join(DESK, "claude", channels=[CHANNEL], team="claude")
    task, _ = board.start()
    board.store.post(REVIEWER, task, "looks fine")
    with pytest.raises(StaleVerdict):
        _accept(board.store, COORDINATOR, task)


def test_accept_needs_a_post_from_an_eligible_pool_member_after_the_request(review):
    board, task, claim = review
    board.store.post(DESK, task, "early look, before the request")
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK, CODEX_DESK)
    _request(board, task, claim)
    board.store.post(CODEX_DESK, task, "same model as the builder")
    board.store.post(OBSERVER, task, "not in the pool")
    board.store.post(BUILDER, task, "self review")
    with pytest.raises(NotFound) as refused:
        _accept(board.store, COORDINATOR, task)
    assert "review post" in str(refused.value)


def test_only_the_review_authority_may_accept(review):
    board, task, claim = review
    _reviewed_in_post(board, task, claim)
    for actor in (DESK, REVIEWER, BUILDER, GUEST):
        with pytest.raises(NotAllowed) as refused:
            _accept(board.store, actor, task)
        assert refused.value.details["reason"] == "not_lead"


def test_acceptance_and_a_verdict_exclude_each_other(review):
    board, task, claim = review
    request, _ = _reviewed_in_post(board, task, claim)
    _accept(board.store, COORDINATOR, task)
    with pytest.raises(StaleVerdict):
        board.store.verdict(DESK, task, COMMIT, "findings", "late", cause=request.id)
    task2, claim2 = board.start()
    request2, _ = _reviewed_in_post(board, task2, claim2)
    board.store.verdict(REVIEWER, task2, COMMIT, "pass", "", cause=request2.id)
    with pytest.raises(StaleVerdict):
        _accept(board.store, COORDINATOR, task2)


def test_accept_replays_and_refuses_a_changed_reason(review):
    board, task, claim = review
    _reviewed_in_post(board, task, claim)
    accepted = _accept(board.store, COORDINATOR, task)
    assert _accept(board.store, COORDINATOR, task) == accepted
    with pytest.raises(CauseReused):
        _accept(board.store, COORDINATOR, task, reason="another reason")


def test_accept_reason_is_bounded_and_single_line(review):
    board, task, claim = review
    _reviewed_in_post(board, task, claim)
    with pytest.raises(TooLarge):
        _accept(board.store, COORDINATOR, task, reason="x" * 501)
    for reason in ("", "   ", "two\nlines", "bidi \u202e text"):
        with pytest.raises(InvalidInput):
            _accept(board.store, COORDINATOR, task, reason=reason)
    assert _accept(board.store, COORDINATOR, task, reason="y" * 500)["data"]["reason"] == "y" * 500


def test_review_authority_is_the_single_gate_for_pools_and_acceptance(review, monkeypatch):
    """Placeholder for the two-owners work: a guest check added to the helper covers both actions."""
    board, task, claim = review
    calls = []

    def refuse(db, actor, row):
        calls.append(actor)
        raise NotAllowed(reason="not_lead")

    monkeypatch.setattr(store_eligibility, "review_authority", refuse)
    with pytest.raises(NotAllowed):
        _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    assert calls == [COORDINATOR]
    calls.clear()
    _request(board, task, claim)
    board.store.post(REVIEWER, task, "reviewed")
    with pytest.raises(NotAllowed):
        _accept(board.store, COORDINATOR, task)
    # Acceptance checks authority during preflight and again in the write transaction.
    assert calls == [COORDINATOR, COORDINATOR]

    calls.clear()
    monkeypatch.setattr(store_eligibility, "review_authority", lambda db, actor, row: calls.append(actor))
    assert _pool(board.store, GUEST, task, REVIEWER, GUEST)["type"] == "review.pool"
    assert calls == [GUEST]
    calls.clear()
    assert _accept(board.store, GUEST, task)["type"] == "review.accept"
    assert calls == [GUEST, GUEST]


# Settling a request by a pool member or by acceptance ends the review pickup for the assigned reviewer.

def _review_pickups(board, request):
    return [row for row in board.store.open_pickups(COORDINATOR, CHANNEL) if row.request == request.id]


def test_pool_member_verdict_closes_the_review_pickup(review):
    board, task, claim = review
    _pool(board.store, COORDINATOR, task, REVIEWER, DESK)
    request = _request(board, task, claim)
    assert [row.target for row in _review_pickups(board, request)] == [REVIEWER]
    board.store.verdict(DESK, task, COMMIT, "pass", "", cause=request.id)
    assert _review_pickups(board, request) == []


def test_acceptance_closes_the_review_pickup(review):
    board, task, claim = review
    request, _ = _reviewed_in_post(board, task, claim)
    assert _review_pickups(board, request) != []
    _accept(board.store, COORDINATOR, task)
    assert _review_pickups(board, request) == []


def test_an_accepted_review_can_record_its_pr_and_close(review):
    board, task, claim = review
    _reviewed_in_post(board, task, claim)
    accepted = _accept(board.store, COORDINATOR, task)
    pr = board.store.record_pr(BUILDER, task, url="https://github.com/example/board/pull/7", head=COMMIT)
    assert (pr.type, pr.cause, pr.state) == ("pr.opened", accepted["id"], "passed_review")
    done = board.store.mark_done(COORDINATOR, task, merged=OTHER_COMMIT, cause=accepted["id"])
    assert done.state == "done"
