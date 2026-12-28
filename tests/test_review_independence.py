"""Who may review a task: helpers of its builders, shared connections, and the record each outcome keeps."""

from contextlib import closing, contextmanager
from functools import partial
import multiprocessing
import time

import pytest

from agent_board import api, cli_show, server_connection, store_eligibility
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, CauseReused, NotAllowed, NotFound, StaleVerdict, why_line
from agent_board.store import Store
from agent_board.store_records import Provenance, bind_provenance, reset_provenance
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, init_git
from helpers_server import http_board as http_board
from test_reclaim_store import recovery as recovery
from waits import MUST_HAPPEN

CHANNEL = "#ctx-fix"
COMMIT = "a" * 40
OTHER_COMMIT = "d" * 40
BUILDER_CONNECTION = "c-00000000000c"
REVIEWER_CONNECTION = "c-00000000000d"
DESK = "claude-desk"


@contextmanager
def _through(connection):
    """Send the enclosed store calls as one MCP connection, or as the CLI when it is None."""
    token = bind_provenance(Provenance("cli" if connection is None else "mcp", connection))
    try:
        yield
    finally:
        reset_provenance(token)


def _join(board, name, kind="claude", *, started_by=None):
    board.store.join(name, kind, channels=[CHANNEL], team="claude")
    if started_by is not None:
        _started_by(board, name, started_by)
    return name


def _started_by(board, child, parent):
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (parent, child))


def _chain(board, length, *, top):
    """Join ``length`` claude agents, each started by the previous one; the first was started by ``top``."""
    for number in range(1, length + 1):
        _join(board, f"claude-link-{number}", started_by=top if number == 1 else f"claude-link-{number - 1}")
    return f"claude-link-{length}"


def _former_holder(board, task, agent):
    with board.store._write():
        board.store._db.execute(
            "INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)", (int(task[1:]), agent),
        )


def _pool(board, task, *members):
    return api.dispatch(board.store, board.store._agent(COORDINATOR), "POST", f"/tasks/{task}/reviewer-pool",
                        {"members": list(members)})


def _accept(board, task, commit=COMMIT, reason="Reviewed in the thread"):
    return api.dispatch(board.store, board.store._agent(COORDINATOR), "POST", f"/tasks/{task}/review/accept",
                        {"commit": commit, "reason": reason})


def _request(board, task, claim, commit=COMMIT):
    return board.store.review_request(BUILDER, task, claim.id, commit)


def _verdict(board, actor, task, request, *, commit=COMMIT, result="pass", text="Looked at it"):
    return board.store.verdict(actor, task, commit, result, text, cause=request.id)


def _refused(call, reason):
    with pytest.raises(NotAllowed) as refused:
        call()
    assert refused.value.details["reason"] == reason
    return refused.value


# A helper of a builder may not review that builder's work.

def test_a_task_cannot_start_with_the_builders_helper_as_reviewer(board):
    _started_by(board, REVIEWER, BUILDER)
    _refused(board.create, "builder_helper")


def test_assigning_a_builder_whose_helper_reviews_is_refused(board):
    task = board.create()
    _started_by(board, REVIEWER, REPLACEMENT)
    _refused(lambda: board.store.task_assign(COORDINATOR, task, builder=REPLACEMENT), "builder_helper")
    assert board.store.handoff(COORDINATOR, task).builder == BUILDER


def test_the_queue_and_the_claim_agree_on_a_task_reviewed_by_the_claimants_helper(board):
    task = board.store.create_task(COORDINATOR, CHANNEL, "Unbound", team="claude", reviewer=REVIEWER).task_id
    assert task in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]
    _started_by(board, REVIEWER, REPLACEMENT)
    assert task not in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]
    _refused(lambda: board.store.claim(REPLACEMENT, task, worktree=board.worktree), "builder_helper")


def test_takeover_by_the_reviewers_parent_is_refused_with_the_helper_reason(board):
    task, claim = board.start()
    _started_by(board, REVIEWER, REPLACEMENT)
    board.clock.advance(601)
    _refused(lambda: board.store.takeover(REPLACEMENT, task, board.replacement, from_claim=claim.id), "builder_helper")


@pytest.mark.parametrize("started", [False, True], ids=["ready", "in-review"])
def test_assigning_only_a_reviewer_the_builder_started_is_refused(board, started):
    if started:
        task, claim = board.start()
        _request(board, task, claim)
    else:
        task = board.create()
    _join(board, DESK, started_by=BUILDER)
    error = _refused(lambda: board.store.task_assign(COORDINATOR, task, reviewer=DESK), "builder_helper")
    assert error.details["why"] == "builder_helper"
    assert board.store.handoff(COORDINATOR, task).reviewer == REVIEWER
    assert board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER).data["reviewer"] == OBSERVER


def test_assigning_a_reviewer_an_earlier_claim_holder_started_is_refused(board):
    task, _ = board.start()
    _former_holder(board, task, REPLACEMENT)
    _join(board, DESK, started_by=REPLACEMENT)
    _refused(lambda: board.store.task_assign(COORDINATOR, task, reviewer=DESK), "builder_helper")


def test_assigning_an_earlier_claim_holder_as_the_reviewer_is_refused(board):
    task, _ = board.start()
    _join(board, DESK)
    _former_holder(board, task, DESK)
    _refused(lambda: board.store.task_assign(COORDINATOR, task, reviewer=DESK), "same_builder")


def test_assigning_builder_and_reviewer_together_checks_earlier_holders(board):
    task = board.create()
    _former_holder(board, task, BUILDER)
    _join(board, DESK, started_by=BUILDER)
    _refused(lambda: board.store.task_assign(COORDINATOR, task, builder=REPLACEMENT, reviewer=DESK), "builder_helper")


# An earlier claim holder's helper is refused before anyone builds, not when the work is reviewed.

def _return_to_ready(board, task):
    """Leave the task ready and unbound, as a move does; its earlier claims stay on record."""
    with board.store._write():
        board.store._db.execute("UPDATE claims SET superseded=1 WHERE task_id=?", (int(task[1:]),))
        board.store._db.execute("UPDATE tasks SET state='ready', builder=NULL, worktree=NULL WHERE id=?", (int(task[1:]),))


def _enter(board, path):
    """Return a task a former holder once claimed, and the call that puts a builder on it."""
    store = board.store
    _join(board, "codex-former", "codex")
    if path == "assign":
        task = board.create()
        enter = partial(store.task_assign, COORDINATOR, task, builder=REPLACEMENT)
    elif path == "claim":
        task, _ = board.start()
        _return_to_ready(board, task)
        enter = partial(store.claim, REPLACEMENT, task, worktree=board.replacement)
    else:
        task, claim = board.start()
        board.clock.advance(601)
        enter = partial(store.takeover, REPLACEMENT, task, board.replacement, from_claim=claim.id)
    return task, enter


_PATHS = ["assign", "claim", "takeover"]


@pytest.mark.parametrize("path", _PATHS)
def test_an_earlier_holders_helper_as_reviewer_stops_the_next_builder(board, path):
    task, enter = _enter(board, path)
    _former_holder(board, task, "codex-former")
    _started_by(board, REVIEWER, "codex-former")
    before = board.store.handoff(COORDINATOR, task)
    error = _refused(enter, "builder_helper")
    assert error.details["why"] == ("builder_helper" if path == "assign" else "reviewer_is_helper")
    after = board.store.handoff(COORDINATOR, task)
    assert (after.state, after.builder, after.claim_id) == (before.state, before.builder, before.claim_id)
    # The lead names another reviewer and the same call goes through.
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    enter()


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("related", ["no-earlier-holder", "unrelated-reviewer"])
def test_the_next_builder_may_start_when_no_holder_started_the_reviewer(board, path, related):
    task, enter = _enter(board, path)
    if related == "no-earlier-holder":
        _started_by(board, REVIEWER, "codex-former")
    else:
        _former_holder(board, task, "codex-former")
    enter()


@pytest.mark.parametrize("held", [True, False], ids=["earlier-holder", "no-earlier-holder"])
def test_recovering_a_stale_claim_checks_who_started_the_reviewer(recovery, held):
    store, number = recovery.store, int(recovery.task[1:])
    with store._write():
        if held:
            store._db.execute(
                "INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)", (number, REPLACEMENT))
        store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (REPLACEMENT, REVIEWER))
    recovery.expire()
    if not held:
        assert recovery.reclaim()[0].agent == BUILDER
        return
    error = _refused(recovery.reclaim, "builder_helper")
    assert error.details["why"] == "reviewer_is_helper"
    assert recovery.handoff().state == "stale"
    store.join("claude-other", "claude", channels=["#reclaim"], team=recovery.handoff().team)
    store.task_assign(COORDINATOR, recovery.task, reviewer="claude-other")
    assert recovery.reclaim()[0].agent == BUILDER


def _parked(board):
    """Return a ready task without a builder that ``codex-former`` once claimed, and a second team to move it to."""
    task, _ = board.start()
    _join(board, "codex-former", "codex")
    _former_holder(board, task, "codex-former")
    _return_to_ready(board, task)
    board.store.team_create(COORDINATOR, CHANNEL, "other")
    return task


@pytest.mark.parametrize("builder", [None, "codex-mover"], ids=["no-builder", "with-builder"])
def test_a_move_may_not_name_an_earlier_claim_holder_as_the_reviewer(board, builder):
    task = _parked(board)
    _join(board, DESK)
    _former_holder(board, task, DESK)
    if builder:
        board.store.join(builder, "codex", channels=[CHANNEL], team="other")
    before = board.store.handoff(COORDINATOR, task)
    move = partial(board.store.task_move, COORDINATOR, task, team="other", builder=builder,
                   cause=board.store.read_thread(COORDINATOR, task, limit=50)[0].id)
    error = _refused(partial(move, reviewer=DESK), "same_builder")
    assert error.details["why"] == "same_builder"
    after = board.store.handoff(COORDINATOR, task)
    assert (after.team, after.reviewer) == (before.team, before.reviewer)
    assert move(reviewer=OBSERVER).data["reviewer"] == OBSERVER


def _move(board, task, **changes):
    cause = board.store.read_thread(COORDINATOR, task, limit=50)[0].id
    return board.store.task_move(COORDINATOR, task, team="other", cause=cause, **changes)


_NAMING = ["assign", "pool", "move"]


def _name_reviewer(board, path, task, reviewer):
    if path == "assign":
        return board.store.task_assign(COORDINATOR, task, reviewer=reviewer)
    return _pool(board, task, reviewer) if path == "pool" else _move(board, task, reviewer=reviewer)


@pytest.mark.parametrize("path", _NAMING)
@pytest.mark.parametrize("reason", ["same_builder", "builder_helper"])
def test_a_reviewer_tied_to_an_earlier_holder_is_refused_while_the_task_has_no_builder(board, path, reason):
    task = _parked(board)
    _join(board, DESK, started_by="codex-former" if reason == "builder_helper" else None)
    if reason == "same_builder":
        _former_holder(board, task, DESK)
    error = _refused(lambda: _name_reviewer(board, path, task, DESK), reason)
    assert error.details["why"] == reason
    assert board.store.handoff(COORDINATOR, task).reviewer == REVIEWER
    _name_reviewer(board, path, task, OBSERVER)
    assert board.store.handoff(COORDINATOR, task).reviewer == OBSERVER


@pytest.mark.parametrize("reason", ["same_builder", "builder_helper"])
def test_a_move_naming_a_builder_checks_the_tasks_reviewer_against_earlier_holders(board, reason):
    task = _parked(board)
    board.store.join("codex-mover", "codex", channels=[CHANNEL], team="other")
    if reason == "same_builder":
        _former_holder(board, task, REVIEWER)
    else:
        _started_by(board, REVIEWER, "codex-former")
    error = _refused(lambda: _move(board, task, builder="codex-mover"), reason)
    assert error.details["why"] == reason
    assert board.store.handoff(COORDINATOR, task).builder is None
    assert _move(board, task, builder="codex-mover", reviewer=OBSERVER).data["builder"] == "codex-mover"


@pytest.mark.parametrize("related", [True, False], ids=["related", "unrelated"])
def test_a_move_keeps_the_named_builder_only_when_the_reviewer_may_still_review(board, related):
    """An unnamed builder that no longer fits is left off the moved task, as for a team or kind mismatch."""
    task = _parked(board)
    board.store.join("codex-mover", "codex", channels=[CHANNEL], team="other")
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET builder='codex-mover' WHERE id=?", (int(task[1:]),))
    if related:
        _started_by(board, REVIEWER, "codex-former")
    assert _move(board, task).data["builder"] == (None if related else "codex-mover")


@pytest.mark.parametrize("reason", ["same_builder", "builder_helper"])
def test_promoting_a_task_checks_its_reviewer_against_earlier_holders(board, reason):
    task = _parked(board)
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET state='backlog', builder=? WHERE id=?", (REPLACEMENT, int(task[1:])))
    if reason == "same_builder":
        _former_holder(board, task, REVIEWER)
    else:
        _started_by(board, REVIEWER, "codex-former")
    error = _refused(lambda: board.store.task_set_state(COORDINATOR, task, "ready"), reason)
    assert error.details["why"] == reason
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    board.store.task_set_state(COORDINATOR, task, "ready")


@pytest.mark.parametrize("path", ["claim", "takeover"])
def test_a_reviewer_who_held_the_claim_earlier_stops_the_next_builder(board, path):
    task, enter = _enter(board, path)
    assert path == "takeover" or task in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]
    _former_holder(board, task, REVIEWER)
    assert task not in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]
    error = _refused(enter, "same_builder")
    assert error.details["why"] == "reviewer_held_claim"
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    enter()


def test_recovering_a_stale_claim_is_refused_when_the_reviewer_held_the_task(recovery):
    with recovery.store._write():
        recovery.store._db.execute("INSERT INTO claims(task_id, agent, worktree, superseded) VALUES (?, ?, '/gone', 1)",
                                   (int(recovery.task[1:]), REVIEWER))
    recovery.expire()
    assert _refused(recovery.reclaim, "same_builder").details["why"] == "reviewer_held_claim"
    assert recovery.handoff().state == "stale"


def test_the_queue_hides_a_task_whose_reviewer_an_earlier_holder_started(board):
    task, _ = _enter(board, "claim")
    assert task in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]
    _former_holder(board, task, "codex-former")
    _started_by(board, REVIEWER, "codex-former")
    assert task not in [row.id for row in board.store.task_next(REPLACEMENT, channel=CHANNEL)]


@pytest.mark.parametrize("path", ["claim", "takeover"])
def test_a_repeated_claim_or_takeover_is_replayed_and_not_refused(board, path):
    store = board.store
    _join(board, "codex-former", "codex")
    task, claim = board.start()
    cause = store.read_thread(BUILDER, task, limit=50)[0].id
    if path == "claim":
        _return_to_ready(board, task)
        enter = partial(store.claim, REPLACEMENT, task, worktree=board.replacement, cause=cause)
    else:
        board.clock.advance(601)
        enter = partial(store.takeover, REPLACEMENT, task, board.replacement, from_claim=claim.id, cause=cause)
    first = enter()
    _former_holder(board, task, "codex-former")
    _started_by(board, REVIEWER, "codex-former")
    assert enter().id == first.id


def test_the_builder_check_is_one_query_that_reads_claims_by_key(board):
    task, _ = _enter(board, "claim")
    statements = []
    board.store._db.set_trace_callback(statements.append)
    try:
        store_eligibility.check(board.store._db, REPLACEMENT, CHANNEL, "claude", REVIEWER, claiming=int(task[1:]))
    finally:
        board.store._db.set_trace_callback(None)
    (statement,) = [sql for sql in statements if "builder_helper" in sql]
    plan = " ".join(row["detail"] for row in board.store._db.execute(f"EXPLAIN QUERY PLAN {statement}"))
    assert "SEARCH held USING COVERING INDEX claims_by_agent (agent=? AND task_id=?)" in plan
    assert "SCAN held" not in plan and "SCAN child" not in plan and "SCAN agents" not in plan


def test_the_same_kind_reason_is_unchanged(board):
    task = board.create()
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    _join(board, "claude-builder")
    _refused(lambda: board.store.task_assign(COORDINATOR, task, builder="claude-builder"), "reviewer_kind")


def test_pool_primary_started_by_the_builder_is_refused(board):
    task, _ = board.start()
    _join(board, DESK, started_by=BUILDER)
    error = _refused(lambda: _pool(board, task, DESK, REVIEWER), "builder_helper")
    assert error.details["why"] == "builder_helper"
    assert board.store.handoff(COORDINATOR, task).reviewer == REVIEWER


def test_a_later_pool_member_started_by_the_builder_cannot_give_the_verdict(board):
    task, claim = board.start()
    _join(board, DESK, started_by=BUILDER)
    _pool(board, task, REVIEWER, DESK)
    request = _request(board, task, claim)
    _refused(lambda: _verdict(board, DESK, task, request), "builder_helper")
    assert _verdict(board, REVIEWER, task, request).author == REVIEWER


def test_a_helper_of_an_earlier_claim_holder_cannot_give_the_verdict(board):
    task, claim = board.start()
    _former_holder(board, task, REPLACEMENT)
    _started_by(board, REVIEWER, REPLACEMENT)
    request = _request(board, task, claim)
    _refused(lambda: _verdict(board, REVIEWER, task, request), "builder_helper")


def test_accept_refuses_a_post_from_the_builders_helper(board):
    task, claim = board.start()
    _join(board, DESK, started_by=BUILDER)
    _pool(board, task, REVIEWER, DESK)
    _request(board, task, claim)
    board.store.post(DESK, task, "Looks fine")
    assert _refused(lambda: _accept(board, task), "builder_helper").details["why"] == "review_post_helper"
    post = board.store.post(REVIEWER, task, "Read it, fine")
    assert _accept(board, task)["data"]["review_post"] == post.id


@pytest.mark.parametrize("length", [2, 8])
def test_a_descendant_at_any_depth_within_the_cap_is_refused(board, length):
    task, claim = board.start()
    last = _chain(board, length, top=BUILDER)
    _pool(board, task, REVIEWER, last)
    request = _request(board, task, claim)
    _refused(lambda: _verdict(board, last, task, request), "builder_helper")


@pytest.mark.parametrize(("length", "allowed"), [(8, True), (9, False)])
def test_an_unrelated_chain_is_followed_for_eight_steps_and_refused_past_them(board, length, allowed):
    """The top agent has no parent, so eight links are read in full and nine are not."""
    task, claim = board.start()
    last = _chain(board, length, top=OBSERVER)
    _pool(board, task, REVIEWER, last)
    request = _request(board, task, claim)
    if allowed:
        assert _verdict(board, last, task, request).author == last
    else:
        _refused(lambda: _verdict(board, last, task, request), "builder_helper")


def test_a_loop_in_the_parent_chain_is_refused(board):
    task, claim = board.start()
    _join(board, DESK, started_by=REVIEWER)
    _started_by(board, REVIEWER, DESK)
    request = _request(board, task, claim)
    _refused(lambda: _verdict(board, REVIEWER, task, request), "builder_helper")


def test_a_parent_may_review_its_helper(board):
    _started_by(board, BUILDER, REVIEWER)
    task, claim = board.start()
    event = _verdict(board, REVIEWER, task, _request(board, task, claim))
    assert event.state == "passed_review" and event.data["shared_parent"] is False


def test_two_helpers_of_one_parent_may_review_each_other(board):
    _started_by(board, BUILDER, COORDINATOR)
    _started_by(board, REVIEWER, COORDINATOR)
    task, claim = board.start()
    event = _verdict(board, REVIEWER, task, _request(board, task, claim))
    assert event.state == "passed_review" and event.data["shared_parent"] is True


# The connection that carried the review may not be one a builder wrote on this task from.

def _builder_posts(board, task, connection=BUILDER_CONNECTION, author=BUILDER):
    with _through(connection):
        return board.store.post(author, task, "Working on it")


def test_a_verdict_from_the_builders_connection_is_refused(board):
    task, claim = board.start()
    _builder_posts(board, task)
    request = _request(board, task, claim)
    with _through(BUILDER_CONNECTION):
        error = _refused(lambda: _verdict(board, REVIEWER, task, request), "shared_connection")
    assert error.details["why"] == "shared_connection"
    assert board.store.handoff(COORDINATOR, task).state == "in_review"
    with _through(REVIEWER_CONNECTION):
        assert _verdict(board, REVIEWER, task, request).data["connection_evidence"] == "none_shared"


def test_a_verdict_from_an_earlier_holders_connection_is_refused(board):
    task, claim = board.start()
    _former_holder(board, task, REPLACEMENT)
    _builder_posts(board, task, author=REPLACEMENT)
    request = _request(board, task, claim)
    with _through(BUILDER_CONNECTION):
        _refused(lambda: _verdict(board, REVIEWER, task, request), "shared_connection")


def test_only_builders_writes_on_this_task_count(board):
    task, claim = board.start()
    _builder_posts(board, task, author=OBSERVER)
    _builder_posts(board, task, "c-00000000000e")
    other = board.create()
    _builder_posts(board, other)
    request = _request(board, task, claim)
    with _through(BUILDER_CONNECTION):
        assert _verdict(board, REVIEWER, task, request).data["connection_evidence"] == "none_shared"


def test_a_verdict_without_a_connection_is_recorded_as_unknown(board):
    task, claim = board.start()
    _builder_posts(board, task)
    request = _request(board, task, claim)
    with _through(None):
        assert _verdict(board, REVIEWER, task, request).data["connection_evidence"] == "unknown"


@pytest.mark.parametrize("writer", [None, BUILDER, REPLACEMENT, OBSERVER], ids=["none", "builder", "holder", "other"])
@pytest.mark.parametrize("settle", ["verdict", "accept"])
def test_separate_is_recorded_only_when_a_builders_own_connection_is_known(board, settle, writer):
    task, claim = board.start()
    _former_holder(board, task, REPLACEMENT)
    _builder_posts(board, task, None)
    _builder_posts(board, board.create())
    if writer is not None:
        _builder_posts(board, task, author=writer)
    request = _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        if settle == "verdict":
            data = _verdict(board, REVIEWER, task, request).data
        else:
            board.store.post(REVIEWER, task, "Read it")
            data = _accept(board, task)["data"]
    assert data["connection_evidence"] == ("none_shared" if writer in (BUILDER, REPLACEMENT) else "unknown")


def test_a_replay_keeps_the_evidence_recorded_first(board):
    task, claim = board.start()
    request = _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        recorded = _verdict(board, REVIEWER, task, request, result="findings")
    assert recorded.data["connection_evidence"] == "unknown"
    _builder_posts(board, task)
    with _through(REVIEWER_CONNECTION):
        assert _verdict(board, REVIEWER, task, request, result="findings") == recorded


def test_accept_checks_the_review_post_and_not_the_leads_request(board):
    task, claim = board.start()
    _builder_posts(board, task)
    _request(board, task, claim)
    with _through(BUILDER_CONNECTION):
        board.store.post(REVIEWER, task, "Looks fine")
    with _through(None):
        error = _refused(lambda: _accept(board, task), "shared_connection")
    assert error.details["why"] == "review_post_shared"
    with _through(REVIEWER_CONNECTION):
        post = board.store.post(REVIEWER, task, "Read it in my own chat")
    with _through(BUILDER_CONNECTION):
        data = _accept(board, task)["data"]
    assert (data["review_post"], data["connection_evidence"]) == (post.id, "none_shared")


def test_a_later_shared_comment_blocks_accept_until_a_new_separate_post(board):
    task, claim = board.start()
    _builder_posts(board, task)
    _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        board.store.post(REVIEWER, task, "Read it, no findings")
    with _through(BUILDER_CONNECTION):
        board.store.post(REVIEWER, task, "One more comment")
    _refused(lambda: _accept(board, task), "shared_connection")
    with _through(REVIEWER_CONNECTION):
        renewed = board.store.post(REVIEWER, task, "Still no findings")
    assert _accept(board, task)["data"]["review_post"] == renewed.id


def test_accept_uses_an_older_separate_post_when_the_newest_is_shared(board):
    task, claim = board.start()
    _join(board, DESK)
    _pool(board, task, REVIEWER, DESK)
    _builder_posts(board, task)
    _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        separate = board.store.post(DESK, task, "Read it")
    with _through(BUILDER_CONNECTION):
        board.store.post(REVIEWER, task, "Looks fine")
    data = _accept(board, task)["data"]
    assert (data["review_post"], data["reviewer"]) == (separate.id, DESK)


@pytest.mark.parametrize("recorded", ["cli", "unknown"])
def test_accept_of_a_post_without_a_connection_is_recorded_as_unknown(board, recorded):
    task, claim = board.start()
    _builder_posts(board, task)
    _request(board, task, claim)
    if recorded == "cli":
        with _through(None):
            board.store.post(REVIEWER, task, "Read it")
    else:
        board.store.post(REVIEWER, task, "Read it")  # outside a request: stored like a row from before connections
    with _through(BUILDER_CONNECTION):
        assert _accept(board, task)["data"]["connection_evidence"] == "unknown"


def test_accept_refuses_a_post_from_an_earlier_holders_connection(board):
    task, claim = board.start()
    _former_holder(board, task, REPLACEMENT)
    _builder_posts(board, task, author=REPLACEMENT)
    _request(board, task, claim)
    with _through(BUILDER_CONNECTION):
        board.store.post(REVIEWER, task, "Looks fine")
    _refused(lambda: _accept(board, task), "shared_connection")


def test_accept_still_reports_no_post_when_only_ineligible_kinds_posted(board):
    task, claim = board.start()
    _join(board, "codex-desk", "codex")
    _pool(board, task, REVIEWER, "codex-desk")
    _request(board, task, claim)
    board.store.post("codex-desk", task, "Looks fine")
    with pytest.raises(NotFound):
        _accept(board, task)


def test_the_connection_check_reads_only_this_tasks_events(board):
    task, _ = board.start()
    for connection in (BUILDER_CONNECTION, None):
        plan = " ".join(row["detail"] for row in board.store._db.execute(
            f"EXPLAIN QUERY PLAN {store_eligibility.BUILDER_CONNECTION_SQL}", {"task": int(task[1:]), "connection": connection},
        ))
        assert "SEARCH e USING INDEX events_by_thread (thread_id=?)" in plan
        assert "SCAN" not in plan


# A recorded verdict is replayed before any rule runs.

def test_a_retry_is_replayed_after_the_reviewer_changed(board):
    task, claim = board.start()
    request = _request(board, task, claim)
    recorded = _verdict(board, REVIEWER, task, request, result="findings")
    board.store.task_assign(COORDINATOR, task, reviewer=OBSERVER)
    assert _verdict(board, REVIEWER, task, request, result="findings") == recorded


def test_a_retry_is_replayed_after_the_builder_used_that_connection(board):
    task, claim = board.start()
    request = _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        recorded = _verdict(board, REVIEWER, task, request, result="findings")
        board.store.post(BUILDER, task, "Fixing")
        assert _verdict(board, REVIEWER, task, request, result="findings") == recorded
        with pytest.raises(CauseReused) as changed:
            _verdict(board, REVIEWER, task, request, result="findings", text="Reworded")
    assert changed.value.details["why"] == "verdict_recorded"


def test_an_older_request_replays_its_verdict_and_never_records_a_new_one(board):
    task, claim = board.start()
    _join(board, DESK)
    _pool(board, task, REVIEWER, DESK)
    first = _request(board, task, claim)
    with _through(REVIEWER_CONNECTION):
        recorded = _verdict(board, REVIEWER, task, first, result="findings")
        _builder_posts(board, task, REVIEWER_CONNECTION)
    _request(board, task, claim, OTHER_COMMIT)
    with _through(REVIEWER_CONNECTION):
        assert _verdict(board, REVIEWER, task, first, result="findings") == recorded
        for actor, commit in ((REVIEWER, OTHER_COMMIT), (DESK, COMMIT)):
            with pytest.raises(StaleVerdict) as stale:
                _verdict(board, actor, task, first, commit=commit, result="findings")
            assert stale.value.details["why"] == "request_settled"


def test_a_second_pool_member_is_told_the_request_was_answered(board):
    task, claim = board.start()
    _join(board, DESK)
    _pool(board, task, REVIEWER, DESK)
    request = _request(board, task, claim)
    _verdict(board, REVIEWER, task, request)
    with pytest.raises(StaleVerdict) as stale:
        _verdict(board, DESK, task, request, result="findings")
    assert stale.value.details["why"] == "request_settled"


def test_a_wrong_commit_or_cause_on_an_open_request_is_not_called_answered(board):
    task, claim = board.start()
    request = _request(board, task, claim)
    created = board.store.read_thread(BUILDER, task, limit=50)[0]
    for commit, cause in ((OTHER_COMMIT, request.id), (COMMIT, created.id), (COMMIT, None)):
        with pytest.raises(StaleVerdict) as stale:
            board.store.verdict(REVIEWER, task, commit, "pass", "ok", cause=cause)
        assert "why" not in stale.value.details


# What each outcome records about the pair.

_KEYS = {"reviewer_kind", "reviewer_tool", "builder", "builder_kind", "builder_tool", "reviewer_set_by",
         "shared_parent", "basis", "connection_evidence"}


def test_a_verdict_records_the_pair_and_replays_equal(board):
    task, claim = board.start()
    request = _request(board, task, claim)
    event = _verdict(board, REVIEWER, task, request)
    assert {key: event.data[key] for key in _KEYS} == {
        "reviewer_kind": "claude", "reviewer_tool": None, "builder": BUILDER, "builder_kind": "codex",
        "builder_tool": None, "reviewer_set_by": COORDINATOR, "shared_parent": False, "basis": "different_tool",
        "connection_evidence": "unknown",
    }
    assert event.data.keys() == _KEYS | {"commit", "result", "text"}
    assert _verdict(board, REVIEWER, task, request) == event


def test_an_acceptance_records_the_posts_author_as_the_reviewer_and_replays_equal(board):
    task, claim = board.start()
    board.store.join("aider-desk", "other", channels=[CHANNEL], team="claude", tool="Aider")
    _pool(board, task, REVIEWER, "aider-desk")
    _request(board, task, claim)
    post = board.store.post("aider-desk", task, "Read it")
    accepted = _accept(board, task)
    data = accepted["data"]
    assert (data["reviewer"], data["reviewer_kind"], data["reviewer_tool"]) == ("aider-desk", "other", "Aider")
    assert data.keys() == _KEYS | {"commit", "reason", "result", "review_post", "reviewer"}
    assert data["review_post"] == post.id
    assert _accept(board, task) == accepted


def test_reviewer_set_by_names_the_author_of_the_last_real_change(board):
    _join(board, "codex-lead", "codex")
    task, claim = board.start()
    with board.store._write():
        board.store._db.execute("UPDATE teams SET coordinator=? WHERE channel=? AND name='claude'", (BUILDER, CHANNEL))
    board.store.task_assign(BUILDER, task, reviewer=OBSERVER)
    with board.store._write() as now:  # a later assignment that repeats the reviewer is not a change
        board.store._append(board.store._task(int(task[1:])), "task.assign", COORDINATOR, now,
                            {"builder": BUILDER, "reviewer": OBSERVER, "team": "claude"})
    event = _verdict(board, OBSERVER, task, _request(board, task, claim))
    assert event.data["reviewer_set_by"] == BUILDER


def test_reviewer_set_by_for_a_later_pool_member_is_the_pools_author(board):
    task, claim = board.start()
    _join(board, DESK)
    with board.store._write():
        board.store._db.execute("UPDATE teams SET coordinator=? WHERE channel=? AND name='claude'", (BUILDER, CHANNEL))
    board.store.task_assign(BUILDER, task, reviewer=OBSERVER)
    _pool(board, task, OBSERVER, DESK)
    event = _verdict(board, DESK, task, _request(board, task, claim))
    assert event.data["reviewer_set_by"] == COORDINATOR


def test_the_caller_cannot_supply_the_record(http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Change for review")
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"claim_id": claim, "commit": commit})
    reply = http_board.call("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER, body={
        "commit": commit, "result": "pass", "text": "ok", "cause": request["id"], "basis": "different_person"})
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")


def test_the_wire_carries_the_refusal_and_its_fixed_text_key(http_board):
    task, claim = http_board.start()
    opened = http_board.ok("POST", "/connections", unix=True)
    header = {server_connection.CONNECTION_HEADER: f"{opened['id']}.{opened['secret']}"}
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "Ready"}, headers=header)
    commit = http_board.make_commit("Change for review")
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"claim_id": claim, "commit": commit})
    body = {"commit": commit, "result": "pass", "text": "ok", "cause": request["id"]}
    refused = http_board.call("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER, body=body, headers=header)
    assert (refused.status, refused.data) == (
        403, {"error": "not_allowed", "reason": "shared_connection", "why": "shared_connection"})
    recorded = http_board.ok("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER, body=body)
    assert recorded["data"]["connection_evidence"] == "unknown"


# Owner sign-off waits for an available reviewer only when the rules would let that agent review.

@pytest.fixture
def signed(tmp_path):
    """A task whose owner signed off, on a board where nobody but the builder's own tool is available."""
    with closing(Store(tmp_path / "signed.sqlite", clock=FakeClock(100))) as store:
        store.join(COORDINATOR, "codex", channels=["build"])
        builder = store.join(BUILDER, "codex", channels=["build"])
        store.lead_take(COORDINATOR, "build")
        task = store.create_task(COORDINATOR, "build", "Ship it", builder=BUILDER).task_id
        init_git(tmp_path / "builder")
        store.claim(BUILDER, task, worktree=tmp_path / "builder")
        ready = store.post(BUILDER, task, "Ready")
        ask = store.decision_ask(COORDINATOR, task, f"Sign off on commit {COMMIT}?", "yes", ["yes", "no"], cause=ready.id)
        answer = store.decision_answer(COORDINATOR, ask.data["decision_id"], "yes")
        yield store, builder, lambda: store.mark_done(COORDINATOR, task, merged=COMMIT, cause=answer.id)


def test_signoff_skips_the_builders_helper_and_names_the_eligible_reviewer(signed):
    store, builder, close = signed
    store.join("a-helper", "claude", channels=["build"], parent=builder)
    store.join("z-independent", "claude", channels=["build"])
    with pytest.raises(NotAllowed) as refused:
        close()
    assert refused.value.details == {"why": "independent_reviewer_available", "reviewer": "z-independent"}


def test_signoff_closes_when_the_only_other_tool_is_the_builders_helper(signed):
    store, builder, close = signed
    store.join("a-helper", "claude", channels=["build"], parent=builder)
    closed = close()
    assert (closed.state, closed.data["close_basis"]) == ("done", "owner_signoff")


# Six reviewers, two of them ineligible, still produce one outcome.

def _race(path, task, actor, connection, cause, barrier, results):
    store = Store(path, clock=FakeClock(100), busy_timeout=15)
    try:
        with _through(connection):
            barrier.wait(timeout=MUST_HAPPEN)
            try:
                event = store.verdict(actor, task, COMMIT, "pass", f"{actor} looked", cause=cause)
            except BoardError as error:
                results.put((actor, error.details.get("reason") or error.code))
            else:
                results.put((actor, event.id))
    finally:
        store.close()


def test_six_processes_race_and_exactly_one_eligible_reviewer_wins(board):
    task, claim = board.start()
    desks = [_join(board, f"claude-race-{number}") for number in range(6)]
    _started_by(board, desks[5], BUILDER)
    _pool(board, task, *desks)
    _builder_posts(board, task)
    request = _request(board, task, claim)
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(6), context.Queue()
    connections = [REVIEWER_CONNECTION] * 4 + [BUILDER_CONNECTION, None]
    workers = [context.Process(target=_race, args=(board.path, task, name, connection, request.id, barrier, results))
               for name, connection in zip(desks, connections, strict=True)]
    try:
        for process in workers:
            process.start()
        deadline = time.monotonic() + 30
        outcomes = dict(results.get(timeout=max(0.0, deadline - time.monotonic())) for _ in workers)
        for process in workers:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
            assert process.exitcode == 0
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
    winners = [actor for actor, outcome in outcomes.items() if outcome.startswith("e-")]
    assert len(winners) == 1 and winners[0] in desks[:4], outcomes
    assert outcomes[desks[4]] in {"shared_connection", "stale_verdict"}
    assert outcomes[desks[5]] == "builder_helper"
    assert board.store._db.execute("SELECT count(*) FROM verdicts").fetchone()[0] == 1


# One readable line in `board show`, and the fixed hint texts.

def _shown(data, **event):
    return cli_show.render({"id": "e-9", "type": "verdict", "author": "claude-reviewer", "data": data, **event})


def test_show_prints_one_line_for_the_recorded_pair(board):
    task, claim = board.start()
    event = _verdict(board, REVIEWER, task, _request(board, task, claim))
    text = _shown(event.data)
    assert (f"independence: {REVIEWER} (declared claude) reviewed {BUILDER} (declared codex)"
            f" | basis different_tool | reviewer set by {COORDINATOR} | shared parent no | connection evidence unknown") in text
    assert not any(line.startswith(key + ":") for line in text.splitlines() for key in _KEYS)


def test_show_names_the_posts_author_and_the_declared_tool_for_an_acceptance():
    text = _shown({"reviewer": "aider-desk", "reviewer_kind": "other", "reviewer_tool": "Aider", "builder": "b",
                   "builder_kind": "codex", "builder_tool": None, "reviewer_set_by": "lead", "shared_parent": True,
                   "basis": "different_tool", "connection_evidence": "none_shared"}, type="review.accept", author="lead")
    assert ("independence: aider-desk (declared Aider) reviewed b (declared codex) | basis different_tool"
            " | reviewer set by lead | shared parent yes | connection evidence none_shared") in text


def test_show_keeps_the_plain_fields_of_an_event_without_the_record():
    text = _shown({"commit": COMMIT, "result": "pass", "text": "ok", "builder": "b"})
    assert "independence" not in text and "builder: b" in text


@pytest.mark.parametrize(("code", "why", "line"), [
    ("stale_verdict", "request_settled",
     "stale_verdict: This request was already answered or replaced. Fix: Read the task's handoff for the current one."),
    ("cause_reused", "verdict_recorded",
     "cause_reused: Your verdict is already recorded. Fix: Read the task's handoff; do not resend reworded text."),
    ("not_allowed", "shared_connection",
     "not_allowed: This review came from a connection that a builder of this task also used."
     " Fix: Post your findings as an ordinary post on the task and ask the lead to reassign."),
    ("not_allowed", "builder_helper",
     "not_allowed: A builder of this task started this reviewer, or the reviewer's parent chain is too long to check."
     " Fix: To assign, choose a reviewer that no builder of this task started."
     " If you are the reviewer: Post your findings as an ordinary post on the task and ask the lead to reassign."),
    ("not_allowed", "reviewer_is_helper",
     "not_allowed: A builder of this task started its reviewer, or the reviewer's parent chain is too long to check."
     " Fix: Ask the lead to name a different reviewer, then try again."),
    ("not_allowed", "same_builder",
     "not_allowed: The named reviewer builds this task or held its claim earlier, so it cannot review it."
     " Fix: Name a different reviewer."),
    ("not_allowed", "reviewer_held_claim",
     "not_allowed: This task's reviewer held its claim earlier, so it cannot review it."
     " Fix: Ask the lead to name a different reviewer, then try again."),
    ("not_allowed", "review_post_shared",
     "not_allowed: The review post was sent on a builder's connection, so it cannot be accepted."
     " Fix: Ask the reviewer to post the review again from its own session, or name a different reviewer."),
    ("not_allowed", "review_post_helper",
     "not_allowed: A builder of this task started the reviewer who posted, or that reviewer's parent chain is too"
     " long to check. Fix: Name a different reviewer."),
    ("busy", "deadline_exceeded",
     "busy: The board did not answer this tool call in time. Fix: Retry a read. A write may still have been applied:"
     " check with board_read before repeating it. Repeating with the same cause is safe."
     " The same op_key is safe to repeat for 24 hours, or until this MCP server process restarts,"
     " whichever comes first."),
    ("busy", "join_deadline_exceeded",
     "busy: The board did not answer this join in time; it may have created an agent."
     " Fix: Join again with the same op_key if you passed one in the last 24 hours and this MCP server process has"
     " not restarted:"
     " join_reply_lost names the agent it created."
     " A join without that key creates another agent and leaves the first idle."),
    ("busy", "resume_deadline_exceeded",
     "busy: The board did not answer this resume in time; it may have replaced the session."
     " Fix: Resume again with the same op_key if you passed one in the last 24 hours and this MCP server process has"
     " not restarted:"
     " session_lost means the resume was applied."
     " Without that key a repeat may answer session_replaced. After either answer, join fresh."),
])
def test_fixed_hint_texts(code, why, line):
    assert why_line(code, why) == line
