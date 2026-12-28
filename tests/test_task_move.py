"""Task movement between teams, preserving the thread and assignment pickup."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event

import pytest

from agent_board.errors import BoardError
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git

from test_reclaim_store import CHANNEL as RECOVERY_CHANNEL, recovery as recovery
from waits import MUST_HAPPEN

CHANNEL = "#ctx-fix"
NEXT = "destination"
TARGET = "new-builder"
SAME_KIND = "other-claude"


@pytest.fixture
def moving(board):
    store = board.store
    store.team_create(COORDINATOR, CHANNEL, NEXT)
    store.join(TARGET, "codex", channels=[CHANNEL], team=NEXT)
    store.join(SAME_KIND, "claude", channels=[CHANNEL], team=NEXT)
    task = board.create()
    cause = store.read_thread(COORDINATOR, task)[0].id
    return board, task, cause


def move(moving, **params):
    board, task, cause = moving
    actor = params.pop("actor", COORDINATOR)
    return board.store.task_move(actor, task, **{"team": NEXT, "cause": cause, **params})


def denied(code, call, *args, **kwargs):
    with pytest.raises(BoardError) as exc:
        call(*args, **kwargs)
    assert exc.value.code == code
    return exc.value.details


def test_ready_move_keeps_history_and_retargets_pickup(moving):
    board, task, cause = moving
    s = board.store
    post = s.post(BUILDER, task, "history")
    event = move(moving, builder=TARGET, reviewer=OBSERVER)
    assert (event.type, event.cause, event.task_id, event.author, event.state) == ("task.move", cause, task, COORDINATOR, "ready")
    assert {key: event.data[key] for key in ("old_team", "team", "old_builder", "builder", "old_reviewer", "reviewer", "retired_claim", "head")} == {
        "old_team": "claude",
        "team": NEXT,
        "old_builder": BUILDER,
        "builder": TARGET,
        "old_reviewer": REVIEWER,
        "reviewer": OBSERVER,
        "retired_claim": None,
        "head": None,
    }
    assert [e.id for e in s.read_thread(TARGET, task)] == [cause, post.id, event.id]
    h = s.handoff(TARGET, task)
    assert h.last_move.id == event.id and h.last_move.data == event.data
    assert (h.team, h.builder, h.reviewer, h.claim_id, h.worktree) == (NEXT, TARGET, OBSERVER, None, None)
    assert event in s.inbox(TARGET)
    denied("stale_pickup", s.pickup, BUILDER, cause)
    assert s.pickup(TARGET, event.id).cause == event.id


def test_ineligible_inherited_builder_cleared_and_coordinator_can_pick_up(moving):
    board, task, _ = moving
    s = board.store
    event = move(moving)
    assert event.data["builder"] is None
    assert event.data["reviewer"] == REVIEWER
    assert event in s.inbox(TARGET) and event in s.inbox(SAME_KIND)
    assert s.pickup(TARGET, event.id).cause == event.id
    assert task not in [item.id for item in s.task_next(BUILDER)]
    assert task in [item.id for item in s.task_next(TARGET)]
    denied("not_allowed", s.claim, SAME_KIND, task, worktree=board.worktree)


def test_eligible_inherited_builder_retained_when_unrouted(moving):
    board, task, _ = moving
    board.store._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    event = move(moving, team="claude")
    assert event.data["old_team"] is None and event.data["builder"] == BUILDER


@pytest.mark.parametrize(
    ("args", "code", "reason"),
    [
        ({"team": "claude"}, "invalid_input", None),
        ({"team": "absent"}, "no_team", None),
        ({"builder": BUILDER}, "not_in_team", None),
        ({"builder": SAME_KIND}, "not_allowed", "reviewer_kind"),
        ({"builder": TARGET, "reviewer": BUILDER}, "not_allowed", "reviewer_kind"),
        ({"cause": None}, "invalid_input", None),
        ({"cause": "bad"}, "invalid_input", None),
        ({"cause": "e-99999"}, "not_found", None),
    ],
)
def test_ready_move_refusals_are_atomic(moving, args, code, reason):
    board, task, _ = moving
    s = board.store
    before = s.handoff(COORDINATOR, task)
    details = denied(code, move, moving, **args)
    if reason:
        assert details["reason"] == reason
    assert s.handoff(COORDINATOR, task) == before
    assert not s.inbox(TARGET)


def test_reviewer_must_belong_to_board_and_lead_cannot_build(moving):
    board, task, _ = moving
    s = board.store
    s.join("elsewhere", "claude", channels=["elsewhere"])
    denied("not_in_team", move, moving, reviewer="elsewhere")
    s._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    denied("lead_cannot_build", move, moving, team="claude", builder=COORDINATOR)


def test_foreign_cause_or_files_overlap_refused(moving):
    board, task, _ = moving
    s = board.store
    other = board.create()
    denied("invalid_input", move, moving, cause=s.read_thread(COORDINATOR, other)[0].id)
    s._db.execute("UPDATE tasks SET owned_files=(SELECT owned_files FROM tasks WHERE id=?) WHERE id=?", (int(task[1:]), int(other[1:])))
    denied("files_overlap", move, moving)


def test_retry_original_even_after_another_move_and_changed_inputs_refused(moving):
    first = move(moving)
    move(moving, team="claude", cause=first.id)
    assert move(moving) == first
    for args in ({"team": "claude"}, {"builder": TARGET}, {"reviewer": REVIEWER}):
        denied("cause_reused", move, moving, **args)


@pytest.mark.parametrize("state", ["building", "fixing", "in_review", "blocked_owner", "passed_review", "done", "cancelled", "stale"])
def test_nonmovable_states_and_missing_stale_claim(moving, state):
    board, task, _ = moving
    board.store._db.execute("UPDATE tasks SET state=? WHERE id=?", (state, int(task[1:])))
    denied("invalid_transition", move, moving)


@pytest.mark.parametrize("reverse", [False, True])
def test_competing_ready_moves_from_one_snapshot(moving, reverse):
    board, task, cause = moving
    s = board.store
    s.team_create(COORDINATOR, CHANNEL, "third")
    snapshot = s.move_snapshot(COORDINATOR, task)
    second_cause = s.post(BUILDER, task, "unrelated").id
    choices = [(NEXT, cause), ("third", second_cause)]
    a, b = choices[::-1] if reverse else choices
    with closing(Store(board.path, clock=board.clock)) as rival:
        assert s.task_move(COORDINATOR, task, team=a[0], cause=a[1], expected=snapshot).type == "task.move"
        denied("claim_changed", rival.task_move, COORDINATOR, task, team=b[0], cause=b[1], expected=snapshot)
    assert sum(e.type == "task.move" for e in s.read_thread(COORDINATOR, task)) == 1


def test_snapshot_fences_return_to_original_team(moving):
    board, task, _ = moving
    snapshot = board.store.move_snapshot(COORDINATOR, task)
    moved = move(moving)
    back = move(moving, team="claude", cause=moved.id)
    denied("claim_changed", move, moving, cause=back.id, expected=snapshot)


def start(moving):
    board, task, _ = moving
    init_committed_git(board.worktree)
    return board.store.claim(BUILDER, task, worktree=board.worktree)


def head(path):
    from agent_board.store_repo import head as current

    return current(path)


def test_expired_move_records_committed_head_and_retires_claim(moving):
    board, task, _ = moving
    s = board.store
    claim = start(moving)
    sha = head(board.worktree)
    board.clock.advance(600)
    ended = []
    s._on_claim_end = ended.append
    moved = move(moving, builder=TARGET)
    assert [value.id for value in ended] == [claim.id]
    stale, lost, event = s.read_thread(COORDINATOR, task)[-3:]
    assert [stale.type, lost.type, event.type] == ["state.stale", "claim.lost", "task.move"]
    assert lost.recipients == (BUILDER,) and lost.data["claim_id"] == claim.id
    assert moved == event
    assert (moved.data["head"], moved.data["retired_claim"]) == (sha, claim.id)
    row = s._db.execute("SELECT superseded,lease_until FROM claims WHERE id=?", (int(claim.id[2:]),)).fetchone()
    assert tuple(row) == (1, None)
    h = s.handoff(TARGET, task)
    assert h.state == "ready" and h.claim_id is h.worktree is None
    denied("claim_lost", s.renew, BUILDER, task, claim.id)
    denied("claim_lost", s.review_request, BUILDER, task, claim.id, sha)
    assert s.pickup(TARGET, moved.id).cause == moved.id
    assert move(moving, builder=TARGET) == event


def test_old_builder_cannot_reclaim_after_move(moving):
    board, task, _ = moving
    s = board.store
    proof = s.join("old", "codex", channels=[CHANNEL], team="claude")
    s.task_assign(COORDINATOR, task, builder="old")
    init_committed_git(board.worktree)
    claim = s.claim("old", task, worktree=board.worktree)
    board.clock.advance(600)
    move(moving)
    denied("claim_changed", s.task_reclaim, "old", task, board.worktree, from_claim=claim.id, proof=proof)


@pytest.mark.parametrize("selector", ["named", "ready"])
def test_first_claim_requires_continuation_ancestor(moving, selector):
    board, task, _ = moving
    start(moving)
    s = board.store
    new = add_worktree(board.worktree, board.worktree.parent / "new")
    init_committed_git(board.worktree)
    board.clock.advance(600)
    event = move(moving)
    params = {"task_id": task} if selector == "named" else {"ready_channel": CHANNEL}
    denied("claim_changed", s.claim, TARGET, worktree=new, **params)
    descendant = add_worktree(board.worktree, board.worktree.parent / "descendant")
    # Source can advance after the move. The required ancestor stays fixed.
    init_committed_git(board.worktree)
    init_committed_git(descendant)
    claim = s.claim(TARGET, worktree=descendant, **params)
    h = s.handoff(TARGET, task)
    assert h.claim_id == claim.id and h.state == "building" and h.claim_base == event.data["head"]


def test_first_claim_cannot_reuse_old_checkout(moving):
    board, task, _ = moving
    start(moving)
    board.clock.advance(600)
    move(moving)
    denied("not_allowed", board.store.claim, TARGET, task, worktree=board.worktree)


def test_pending_continuation_survives_a_second_move_and_reassignment(moving):
    board, task, _ = moving
    s = board.store
    start(moving)
    old = add_worktree(board.worktree, board.worktree.parent / "earlier")
    init_committed_git(board.worktree)
    board.clock.advance(600)
    first = move(moving)
    second = move(moving, team="claude", cause=first.id)
    assert second.data["head"] == first.data["head"] and second.data["retired_claim"] is None
    s.task_assign(COORDINATOR, task, builder=BUILDER)
    denied("claim_changed", s.claim, BUILDER, task, worktree=old)


def test_move_preserves_findings_until_first_claim_restores_fixing(moving):
    board, task, _ = moving
    s = board.store
    claim = start(moving)
    sha = head(board.worktree)
    request = s.review_request(BUILDER, task, claim.id, sha)
    verdict = s.verdict(REVIEWER, task, sha, "findings", "Fix it", cause=request.id)
    board.clock.advance(1800)
    event = move(moving, builder=TARGET, reviewer=OBSERVER)
    h = s.handoff(TARGET, task)
    assert h.state == "ready" and h.claim_id is None and h.current_verdict == verdict and h.open_findings == (verdict,)
    new = add_worktree(board.worktree, board.worktree.parent / "new")
    current = s.claim(TARGET, task, worktree=new, cause=event.id)
    assert s.handoff(TARGET, task).state == "fixing"
    denied("invalid_input", s.review_request, TARGET, task, current.id, sha)
    init_committed_git(new)
    assert s.review_request(TARGET, task, current.id, head(new)).state == "in_review"
    denied("stale_verdict", s.verdict, OBSERVER, task, sha, "pass", "old", cause=request.id)


@pytest.mark.parametrize(
    ("state", "phase", "expires"),
    [
        ("ready", None, None),
        ("stale", None, None),
        ("stale", "in_review", None),
        ("stale", "building", 9999),
    ],
)
def test_refuses_inconsistent_claim_phase(moving, state, phase, expires):
    board, task, _ = moving
    start(moving)
    board.store._db.execute("UPDATE tasks SET state=?,resume_state=? WHERE id=?", (state, phase, int(task[1:])))
    board.store._db.execute("UPDATE claims SET lease_until=?", (expires,))
    denied("invalid_transition", move, moving)


def test_stale_without_committed_head_cannot_discard_claim(moving):
    board, task, _ = moving
    old = board.store.claim(BUILDER, task, worktree=board.worktree)
    board.clock.advance(600)
    denied("claim_changed", move, moving)
    assert board.store.handoff(COORDINATOR, task).claim_id == old.id


def test_failure_after_loss_notice_rolls_back_move_and_notifications(moving):
    board, task, _ = moving
    s = board.store
    old = start(moving)
    board.clock.advance(600)
    s.expire_due()
    history = s.read_thread(COORDINATOR, task)
    inbox = s.inbox(BUILDER)
    calls, ends = [], []
    s._on_claim_end = ends.append

    def fail(event):
        calls.append(event)
        if len(calls) == 2:
            raise RuntimeError("event failed")

    s._event_fault = fail
    with pytest.raises(RuntimeError, match="event failed"):
        move(moving)
    s._event_fault = None
    assert not ends
    h = s.handoff(BUILDER, task)
    assert (h.team, h.state, h.claim_id, h.worktree) == ("claude", "stale", old.id, str(board.worktree))
    assert s.read_thread(COORDINATOR, task) == history and s.inbox(BUILDER) == inbox and not s.inbox(TARGET)
    moved = move(moving)
    assert s.pickup(TARGET, moved.id).cause == moved.id and len(ends) == 1


def contend_in_order(first, second, monkeypatch):
    """Hold the first writer until the other connection tries BEGIN IMMEDIATE."""
    a, fn = first
    b, gn = second
    entered, waiting = Event(), Event()
    write = a._write

    @contextmanager
    def held():
        with write() as now:
            entered.set()
            assert waiting.wait(MUST_HAPPEN)
            yield now

    def notify(query):
        if query == "BEGIN IMMEDIATE":
            waiting.set()

    b._db.set_trace_callback(notify)
    try:
        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
            patch.setattr(a, "_write", held)
            first_result = pool.submit(fn)
            assert entered.wait(MUST_HAPPEN)
            second_result = pool.submit(gn)
            first_result.result(timeout=5)
            second_result.result(timeout=5)
    finally:
        b._db.set_trace_callback(None)


@pytest.mark.parametrize("rival_op", ["renew", "review", "post", "move"])
@pytest.mark.parametrize("rival_first", [False, True])
def test_race_orders_at_expiry_on_distinct_connections(moving, rival_op, rival_first, monkeypatch):
    board, task, _ = moving
    old = start(moving)
    s = board.store
    other_cause = s.post(COORDINATOR, task, "context").id
    s.team_create(COORDINATOR, CHANNEL, "third")
    board.clock.advance(600)
    with closing(Store(board.path, clock=board.clock)) as rival:
        snapshot = s.move_snapshot(COORDINATOR, task)
        assert snapshot == rival.move_snapshot(COORDINATOR, task)

        def contend():
            if rival_op == "renew":
                denied("claim_lost", rival.renew, BUILDER, task, old.id)
            elif rival_op == "review":
                denied("claim_lost", rival.review_request, BUILDER, task, old.id, "abcdef0")
            elif rival_op == "post":
                assert rival.post(BUILDER, task, "comment", claim_id=old.id).type == "post"
            else:
                args = {"team": "third", "cause": other_cause, "expected": snapshot}
                if rival_first:
                    rival.task_move(COORDINATOR, task, **args)
                else:
                    denied("claim_changed", rival.task_move, COORDINATOR, task, **args)

        def apply():
            if rival_first and rival_op == "move":
                denied("claim_changed", move, moving, expected=snapshot)
            else:
                move(moving, expected=snapshot)

        order = [(s, apply), (rival, contend)]
        if rival_first:
            order.reverse()
        contend_in_order(*order, monkeypatch)
    history = s.read_thread(COORDINATOR, task)
    assert sum(e.type == "task.move" for e in history) == sum(e.type == "claim.lost" for e in history) == 1
    assert s.handoff(COORDINATOR, task).state == "ready"


@pytest.mark.parametrize("operation", ["renew", "review"])
def test_timely_write_before_expiry_preserves_claim(moving, operation):
    board, task, _ = moving
    old = start(moving)
    board.clock.advance(599)
    with closing(Store(board.path, clock=board.clock)) as rival:
        if operation == "renew":
            rival.renew(BUILDER, task, old.id)
        else:
            rival.review_request(BUILDER, task, old.id, head(board.worktree))
    board.clock.advance(1)
    denied("invalid_transition", move, moving)
    assert board.store.handoff(COORDINATOR, task).claim_id == old.id


def test_claim_rechecks_target_head_after_ancestry_preflight(moving, monkeypatch):
    from agent_board import store_repo

    board, task, _ = moving
    s = board.store
    start(moving)
    board.clock.advance(600)
    move(moving)
    new = add_worktree(board.worktree, board.worktree.parent / "new")
    original = store_repo.check_transfer_ancestry

    def advance(*args):
        assert not s._db.in_transaction
        original(*args)
        init_committed_git(new)

    monkeypatch.setattr(store_repo, "check_transfer_ancestry", advance)
    denied("claim_changed", s.claim, TARGET, task, worktree=new)
    assert s.handoff(TARGET, task).state == "ready"


def test_moved_claim_handoff_uses_existing_query_budget(moving):
    from agent_board import store_threads

    board, task, _ = moving
    moved = move(moving, builder=TARGET)
    s = board.store
    s.claim(TARGET, task, worktree=board.worktree)
    sql = []
    with s._read() as now:
        s._db.set_trace_callback(sql.append)
        try:
            h = store_threads.handoff(s._db, store_threads.Boards(frozenset({CHANNEL})), task, now=now)
        finally:
            s._db.set_trace_callback(None)
    assert h.last_move.id == moved.id
    assert len(sql) <= 9


@pytest.mark.parametrize("verdict_first", [False, True])
def test_verdict_and_in_review_move_preserve_review(moving, verdict_first, monkeypatch):
    board, task, _ = moving
    s = board.store
    claim = start(moving)
    sha = head(board.worktree)
    req = s.review_request(BUILDER, task, claim.id, sha)
    observed = s.move_snapshot(COORDINATOR, task)
    with closing(Store(board.path, clock=board.clock)) as rival:

        def decide():
            rival.verdict(REVIEWER, task, sha, "pass", "Reviewed", cause=req.id)

        def refuse():
            denied("claim_changed" if verdict_first else "invalid_transition", move, moving, expected=observed)

        order = [(s, refuse), (rival, decide)]
        if verdict_first:
            order.reverse()
        contend_in_order(*order, monkeypatch)
    h = s.handoff(COORDINATOR, task)
    assert (h.team, h.state, h.reviewer) == ("claude", "passed_review", REVIEWER)
    assert h.current_verdict.cause == req.id
    assert all(e.type != "task.move" for e in s.read_thread(COORDINATOR, task))


@pytest.mark.parametrize("team,member,coordinator", [("claude", BUILDER, REPLACEMENT), (NEXT, TARGET, SAME_KIND)])
@pytest.mark.parametrize("coordinating", [False, True])
def test_move_writer_requires_channel_lead(moving, team, member, coordinator, coordinating):
    board, task, _ = moving
    s = board.store
    holder, gen = s._db.execute("SELECT coordinator,generation FROM teams WHERE channel=? AND name=?", (CHANNEL, team)).fetchone()
    role = s.team_take(coordinator, CHANNEL, team, replace=True, expect=f"{holder}:{gen}")
    assert role.holder == coordinator and member != coordinator
    expected = s.move_snapshot(COORDINATOR, task)
    before = s.handoff(COORDINATOR, task)
    details = denied("not_allowed", move, moving, actor=coordinator if coordinating else member, expected=expected)
    assert details["reason"] == "not_lead"
    assert s.handoff(COORDINATOR, task) == before
    assert not any(e.type == "task.move" for e in s.read_thread(COORDINATOR, task))


def test_renewal_started_before_expiry_invalidates_waiting_move(moving, monkeypatch):
    board, task, _ = moving
    old = start(moving)
    s = board.store
    board.clock.advance(599)
    snapshot = None
    renewed = None
    with closing(Store(board.path, clock=board.clock)) as rival:

        def renew():
            nonlocal renewed
            renewed = rival.renew(BUILDER, task, old.id)

        def attempt():
            nonlocal snapshot
            # The renew writer already holds the lock and sampled t=deadline-1.
            # At t=deadline+1 a reader still sees the old committed lease.
            board.clock.advance(2)
            snapshot = s.move_snapshot(COORDINATOR, task)
            assert snapshot.state == "stale" and snapshot.claim_id == old.id
            denied("claim_changed", move, moving, expected=snapshot)

        contend_in_order((rival, renew), (s, attempt), monkeypatch)

    assert renewed.lease_until == old.lease_until + 599
    assert s.move_snapshot(COORDINATOR, task).state == "building"
    assert all(e.type not in {"task.move", "claim.lost", "state.stale"} for e in s.read_thread(COORDINATOR, task))
    board.clock.advance(renewed.lease_until + 1 - board.clock.now())
    assert s.move_snapshot(COORDINATOR, task) == snapshot
    moved = move(moving, expected=snapshot)
    assert moved.data["retired_claim"] == old.id and moved.state == "ready"
    denied("claim_lost", s.renew, BUILDER, task, old.id)


@pytest.mark.parametrize("rival_op", ["takeover", "claim.reclaimed"])
@pytest.mark.parametrize("rival_first", [False, True])
def test_move_and_recovery_have_one_winner(recovery, rival_op, rival_first, monkeypatch):
    s, task, old = recovery.store, recovery.task, recovery.claim
    s.team_create(COORDINATOR, RECOVERY_CHANNEL, NEXT)
    cause = recovery.events("task.create")[0].id
    base = head(recovery.checkout)
    recovery.expire(delay=1)
    snapshot = s.move_snapshot(COORDINATOR, task)
    assert (snapshot.state, snapshot.claim_id) == ("stale", old.id)
    results = {}
    with closing(Store(recovery.database, clock=recovery.clock)) as rival:

        def relocate():
            return s.task_move(COORDINATOR, task, team=NEXT, cause=cause, expected=snapshot)

        def replace():
            if rival_op == "takeover":
                return rival.takeover(REPLACEMENT, task, recovery.replacement, from_claim=old.id, base=base, target_head=base, public=True)
            return recovery.reclaim(store=rival)[0]

        contenders = [(s, "task.move", relocate), (rival, rival_op, replace)]
        if rival_first:
            contenders.reverse()
        (a, winner, win), (b, loser, lose) = contenders

        def record():
            results[winner] = win()

        contend_in_order((a, record), (b, lambda: denied("claim_changed", lose)), monkeypatch)

    assert len(recovery.events(winner)) == 1
    assert not recovery.events(loser)
    rows = s._db.execute("SELECT id,superseded,lease_until FROM claims WHERE task_id=? ORDER BY id", (int(task[1:]),)).fetchall()
    assert (f"c-{rows[0]['id']}", rows[0]["superseded"], rows[0]["lease_until"]) == (old.id, 1, None)
    h = recovery.handoff()
    if winner == "task.move":
        assert len(rows) == 1
        assert (h.team, h.state, h.claim_id) == (NEXT, "ready", None)
        assert results[winner].data["retired_claim"] == old.id
    else:
        assert len(rows) == 2 and not rows[1]["superseded"]
        assert h.claim_id == f"c-{rows[1]['id']}" == results[winner].id
        assert (h.team, h.state, h.builder) == ("claude", "building", results[winner].agent)


def test_stale_move_within_the_same_team(moving):
    from agent_board import store_tasks

    board, task, cause = moving
    s = board.store
    claim = start(moving)
    board.clock.advance(600)

    def same_team(**options):
        return store_tasks.move(s, COORDINATOR, task, "claude", options.pop("builder", None), None, cause,
                                s.move_snapshot(COORDINATOR, task), None, **options)

    assert denied("invalid_input", same_team)["why"] == "same_team"
    assert denied("invalid_input", same_team, builder=BUILDER)["why"] == "same_team"
    assert denied("invalid_input", same_team, builder=REPLACEMENT, restart=True)["why"] == "restart_same_builder"
    restarted = same_team(restart=True)
    assert (restarted.data["team"], restarted.data["builder"], restarted.data["retired_claim"]) == ("claude", BUILDER, claim.id)
    assert s.handoff(COORDINATOR, task).state == "ready"
    # The same cause replays the saved move; a new cause on the now ready task is refused.
    assert same_team(restart=True) == restarted
    cause = s.post(COORDINATOR, task, "again").id
    assert denied("invalid_transition", same_team, restart=True)["why"] == "restart_not_stale"
