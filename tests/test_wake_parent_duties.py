"""Actionable wake pages for a bound coordinator."""

import pytest

from agent_board import store_actions, store_pickup_read, store_review
from agent_board.board_policy import BoardPolicy
from agent_board.errors import NotAllowed
from agent_board.store_wake_controls import binding_generation
from conftest import BUILDER, REVIEWER
from helpers_server import CHANNEL

_OWN_CHAT = "ses_firstchat00000Aab12"


def test_wake_page_skips_mentions_without_starving_questions(board):
    store = board.store
    task = board.create()
    mention = store.post(BUILDER, task, f"@{REVIEWER} informational")
    first = store.ask(BUILDER, task, REVIEWER, "First?")
    second = store.ask(BUILDER, task, REVIEWER, "Second?")
    first_id, second_id = (int(event.id[2:]) for event in (first, second))
    assert store_actions.wake_duty_ids(store._db, REVIEWER, CHANNEL, after=0, limit=1) == [first_id]
    assert store_actions.wake_duty_ids(store._db, REVIEWER, CHANNEL, after=first_id, limit=1) == [second_id]
    assert store_actions.wake_duty_ids(store._db, REVIEWER, "absent", after=0, limit=5) == []
    assert store._db.execute("SELECT acked_at FROM inbox WHERE agent=? AND event_id=?",
                             (REVIEWER, int(mention.id[2:]))).fetchone()[0] is None


def test_pending_snapshot_does_not_expire_an_overdue_claim(board):
    store = board.store
    task, _ = board.start()
    ask = store.ask(BUILDER, task, REVIEWER, "Still pending?")
    before = store._db.execute("SELECT count(*) FROM events").fetchone()[0]
    board.clock.advance(600)

    assert [event.id for event in store_actions.pending_snapshot(store, REVIEWER)] == [ask.id]
    assert store._db.execute("SELECT count(*) FROM events").fetchone()[0] == before
    assert store._db.execute("SELECT state FROM tasks WHERE id=?", (int(task[1:]),)).fetchone()[0] == "building"

    store_actions.pending_actions(store, REVIEWER)
    assert store._db.execute("SELECT count(*) FROM events").fetchone()[0] > before
    assert store._db.execute("SELECT state FROM tasks WHERE id=?", (int(task[1:]),)).fetchone()[0] == "stale"


def test_verdict_reaches_builder_and_lead_until_each_acknowledges(board):
    from conftest import COORDINATOR

    store = board.store
    task, claim = board.start()
    sha = "c" * 40
    request = store.review_request(BUILDER, task, claim.id, sha)
    verdict = store.verdict(REVIEWER, task, sha, "pass", "Ready", cause=request.id)
    number = int(verdict.id[2:])

    def duties(actor):
        return store_actions.wake_duty_ids(store._db, actor, CHANNEL, after=number - 1, limit=10)

    assert duties(BUILDER) == duties(COORDINATOR) == [number]
    store.ack(COORDINATOR, [verdict.id])
    assert duties(COORDINATOR) == []
    assert duties(BUILDER) == [number]


def test_outermost_parent_requires_unbroken_membership(board):
    from agent_board import store_pickup_read

    store = board.store
    parent = store.join("round-parent", "codex", channels=[CHANNEL])
    middle = store.join("round-middle", "codex", parent=parent)
    leaf = store.join("round-leaf", "opencode", parent=middle, opencode_chat="ses_otherchat00000Bcd34")
    assert store_pickup_read.top_parent(store._db, CHANNEL, leaf.name) == parent.name
    assert store_pickup_read.top_parent(store._db, CHANNEL, parent.name) is None
    with store._write():
        store._db.execute("DELETE FROM team_members WHERE agent=? AND channel=?", (middle.name, CHANNEL))
    assert store_pickup_read.top_parent(store._db, CHANNEL, leaf.name) is None


def _binding(board, parent, *, state="verified", expires=1000, generation=1):
    with board.store._write():
        board.store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                        generation,generation_floor,channel,repo_id,expires_at)
               VALUES (?,'codex_queue','fixture-thread',?,?,100,?,?,?,?,?)""",
            (parent.name, state, parent.handle, generation, generation, CHANNEL if generation else None,
             "1" * 32 if generation else None, expires if generation else None),
        )


def test_bound_parent_sees_nested_helper_request_and_return(board):
    store = board.store
    task = board.create()
    parent = store.join("parent-session", "codex", channels=[CHANNEL])
    middle = store.join("middle-session", "opencode", parent=parent, opencode_chat=_OWN_CHAT)
    helper = store.join("leaf-session", "codex", parent=middle)
    _binding(board, parent)
    ask = store.ask(BUILDER, task, helper.name, "Please check?")
    other = store.ask(helper.name, task, BUILDER, "Need your input?")
    answer = store.answer(BUILDER, other.data["question_id"], "Approved fixture.")
    assert store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=0, limit=50) == [
        int(ask.id[2:]), int(answer.id[2:]),
    ]
    assert store_actions.wake_duty_ids(store._db, middle.name, CHANNEL, after=0, limit=50) == []
    store.ack(parent.name, [ask.id])
    assert int(ask.id[2:]) in store_actions.wake_duty_ids(store._db, helper.name, CHANNEL, after=0, limit=50)
    assert _number(ask) in _duties(board, parent.name)
    store.pickup(helper.name, ask.id)
    assert _number(ask) in _duties(board, parent.name)
    store.answer(helper.name, ask.data["question_id"], "Handled.")
    assert _number(ask) not in _duties(board, parent.name)
    store.ack(helper.name, [answer.id])
    assert _number(answer) not in _duties(board, parent.name)


def test_migrated_inactive_parent_never_falls_back_to_legacy(board):
    store = board.store
    task = board.create()
    parent = store.join("inactive-parent", "codex", channels=[CHANNEL])
    helper = store.join("legacy-helper", "claude", parent=parent)
    _binding(board, parent, expires=100)
    store.ask(BUILDER, task, helper.name, "Expired?")
    with store._write():
        store._db.execute("UPDATE wake_targets SET expires_at=1000,state='off' WHERE agent=?", (parent.name,))
    store.ask(BUILDER, task, helper.name, "Revoked?")
    assert store._db.execute("SELECT count(*) FROM parent_copies WHERE parent=?", (parent.name,)).fetchone()[0] == 0


def test_helper_builder_verdict_routed_to_parent_once(board):
    from conftest import COORDINATOR

    store = board.store
    parent = store.join("verdict-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("verdict-helper", "codex", parent=parent)
    _binding(board, parent)
    task = store.create_task(COORDINATOR, CHANNEL, "Test the verdict", builder=helper.name, reviewer=REVIEWER).task_id
    claim = store.claim(helper.name, task, worktree=board.worktree)
    sha = "c" * 40
    request = store.review_request(helper.name, task, claim.id, sha)
    verdict = store.verdict(REVIEWER, task, sha, "pass", "Ready", cause=request.id)
    number = int(verdict.id[2:])
    for actor in (COORDINATOR, parent.name, helper.name):
        assert store_actions.wake_duty_ids(store._db, actor, CHANNEL, after=number-1, limit=10) == [number]


def test_reassigned_reviewer_wakes_after_its_mark_and_picks_up_original_request(board):
    from conftest import COORDINATOR

    store = board.store
    task, claim = board.start()
    sha = "c" * 40
    original = store.review_request(BUILDER, task, claim.id, sha)
    replacement = store.join("new-reviewer", "opencode", channels=[CHANNEL], team="claude", opencode_chat=_OWN_CHAT)
    ask = store.ask(BUILDER, task, replacement.name, "Earlier question?")
    answered = store.answer(replacement.name, ask.data["question_id"], "Already handled.")
    assert _number(original) < _number(answered)
    moved = store.task_assign(COORDINATOR, task, reviewer=replacement.name, cause=original.id)
    assert moved.cause == original.id
    assert store_actions.wake_duty_ids(store._db, replacement.name, CHANNEL, after=_number(answered), limit=50) == [_number(moved)]
    assert store_actions.wake_duty_count(store._db, replacement.name, CHANNEL, after=_number(answered),
                                        through=_number(moved)) == 1
    assert _number(original) not in _duties(board, replacement.name)
    assert _number(moved) not in _duties(board, REVIEWER)
    with pytest.raises(NotAllowed):
        store.pickup(REVIEWER, original.id, commit=sha)
    assert store.pickup(replacement.name, original.id, commit=sha).cause == original.id
    assert store.task_assign(COORDINATOR, task, reviewer=replacement.name, cause=original.id) == moved
    assert store_actions.wake_duty_ids(store._db, replacement.name, CHANNEL, after=_number(moved), limit=50) == []


def test_helper_review_retarget_uses_handoff_and_ignores_pool_change_without_new_primary(board):
    from conftest import COORDINATOR

    store = board.store
    task, claim = board.start()
    sha = "c" * 40
    original = store.review_request(BUILDER, task, claim.id, sha)
    parent = store.join("review-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("review-helper", "opencode", parent=parent, opencode_chat=_OWN_CHAT)
    _binding(board, parent)
    moved = store_review.set_pool(store, COORDINATOR, task, [helper.name])
    unchanged_primary = store_review.set_pool(store, COORDINATOR, task, [helper.name, REVIEWER])
    assert moved.cause is None
    assert store.handoff(helper.name, task).review_request_id == original.id
    assert store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=_number(original), limit=50) == [_number(moved)]
    assert store_actions.wake_duty_ids(store._db, helper.name, CHANNEL, after=_number(original), limit=50) == [_number(moved)]
    assert store_actions.wake_duty_latest(store._db, parent.name, CHANNEL, after=_number(moved)) is None
    assert _number(unchanged_primary) not in _duties(board, parent.name)
    assert store_actions.wake_parent_duties(store._db, parent.name, CHANNEL, [_number(moved)]) == {
        _number(moved): {"helper_duties": [{"agent": helper.name, "helper_unavailable": False}], "helper_duties_more": 0},
    }
    with pytest.raises(NotAllowed):
        store.pickup(parent.name, original.id, commit=sha)
    assert store.pickup(helper.name, original.id, commit=sha).cause == original.id
    store.verdict(helper.name, task, sha, "pass", "Ready.", cause=original.id)
    assert _number(moved) not in _duties(board, parent.name)


def test_team_takeover_needs_me_drain_includes_inherited_question(board):
    store = board.store
    old = store.join("old-coordinator", "codex", channels=[CHANNEL])
    new = store.join("new-coordinator", "codex", channels=[CHANNEL], team="codex")
    task = board.create()
    inherited = store.ask(BUILDER, task, "team:codex", "Team question?")
    assert inherited.id in {entry.event.id for entry in store.wait_page(old.name, needs_me=True)}
    slot = store.team_take(old.name, CHANNEL, "codex")
    store.team_take(new.name, CHANNEL, "codex", replace=True, expect=f"{slot.holder}:{slot.generation}")
    assert inherited.id in {entry.event.id for entry in store.wait_page(new.name, needs_me=True)}
    assert inherited.id not in {entry.event.id for entry in store.wait_page(old.name, needs_me=True)}


def test_count_uses_same_duties_and_both_event_bounds(board):
    store = board.store
    task = board.create()
    first = store.ask(BUILDER, task, REVIEWER, "One?")
    store.post(BUILDER, task, f"@{REVIEWER} quiet")
    second = store.ask(BUILDER, task, REVIEWER, "Two?")
    store.ask(BUILDER, task, REVIEWER, "Three?")
    assert store_actions.wake_duty_count(store._db, REVIEWER, CHANNEL, after=int(first.id[2:]),
                                         through=int(second.id[2:])) == 1


def test_latest_returns_open_helper_duty_beyond_two_pages_in_one_query(board):
    store = board.store
    parent, helper = _parent_helper(board)
    for _ in range(6):
        task = board.create()
        for n in range(17):
            store.ask(BUILDER, task, parent.name, f"Earlier question {n}?")
    task = board.create()
    latest = store.ask(BUILDER, task, helper.name, "Latest open helper question?")
    discharged = store.ask(BUILDER, task, helper.name, "Already handled?")
    store.answer(helper.name, discharged.data["question_id"], "Handled.")
    first = store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=0, limit=50)
    second = store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=first[-1], limit=50)
    assert len(first) == len(second) == 50 and second[-1] < _number(latest)
    statements = []
    store._db.set_trace_callback(statements.append)
    try:
        assert store_actions.wake_duty_latest(store._db, parent.name, CHANNEL, after=0) == _number(latest)
    finally:
        store._db.set_trace_callback(None)
    assert len(statements) == 1
    assert store_actions.wake_duty_latest(store._db, parent.name, CHANNEL, after=_number(latest)) is None


def _number(event):
    return int(event.id[2:])


def _duties(board, actor):
    return store_actions.wake_duty_ids(board.store._db, actor, CHANNEL, after=0, limit=50)


def _parent_helper(board, **binding):
    store = board.store
    parent = store.join("route-parent", "codex", channels=[CHANNEL], team="claude")
    helper = store.join("route-helper", "claude", parent=parent)
    _binding(board, parent, **binding)
    return parent, helper


def test_cancelled_task_verdict_stops_waking_the_lead(board):
    from conftest import COORDINATOR

    store = board.store
    task, claim = board.start()
    sha = "c" * 40
    request = store.review_request(BUILDER, task, claim.id, sha)
    verdict = store.verdict(REVIEWER, task, sha, "pass", "Ready", cause=request.id)
    assert _number(verdict) in _duties(board, COORDINATOR)
    store.task_cancel(COORDINATOR, task, "Superseded.", cause=verdict.id)
    assert _number(verdict) not in _duties(board, COORDINATOR)


def test_reassigned_helper_duty_is_not_carried_by_the_parent(board):
    from conftest import COORDINATOR

    store = board.store
    parent, helper = _parent_helper(board)
    reviewer = store.join("route-reviewer", "opencode", channels=[CHANNEL], team="claude", opencode_chat=_OWN_CHAT)
    task = store.create_task(COORDINATOR, CHANNEL, "Router", builder=helper.name, reviewer=reviewer.name)
    assert _number(task) in _duties(board, parent.name)
    store.task_assign(COORDINATOR, task.task_id, builder=BUILDER, cause=task.id)
    assert _number(task) not in _duties(board, parent.name)


def test_ready_parent_recovers_an_open_duty_created_while_expired(board):
    store = board.store
    parent, helper = _parent_helper(board, expires=100)
    ask = store.ask(BUILDER, board.create(), helper.name, "Please check?")
    assert not store._db.execute("SELECT 1 FROM parent_copies WHERE parent=?", (parent.name,)).fetchone()
    with store._write():
        store._db.execute("UPDATE wake_targets SET expires_at=1000 WHERE agent=?", (parent.name,))
    assert _number(ask) in _duties(board, parent.name)
    assert store_actions.wake_duty_count(store._db, parent.name, CHANNEL, after=_number(ask) - 1, through=_number(ask)) == 1


def test_unverified_page_can_skip_parent_duties_without_hiding_direct_work(board):
    store = board.store
    parent, helper = _parent_helper(board)
    task = board.create()
    routed = store.ask(BUILDER, task, helper.name, "Helper question?")
    direct = store.ask(BUILDER, task, parent.name, "Direct question?")
    after = _number(routed) - 1
    assert store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=after, limit=50) == [
        _number(routed), _number(direct),
    ]
    assert store_actions.wake_duty_ids(store._db, parent.name, CHANNEL, after=after, limit=50,
                                       include_parent_duties=False) == [_number(direct)]


def test_parent_metadata_identifies_open_duty_without_a_live_helper_session(board):
    store = board.store
    parent, helper = _parent_helper(board)
    task = board.create()
    ask = store.ask(BUILDER, task, helper.name, "Please check?")
    direct = store.ask(BUILDER, task, parent.name, "Direct question?")

    def metadata():
        return store_actions.wake_parent_duties(store._db, parent.name, CHANNEL, [_number(ask), _number(direct)])

    assert metadata() == {_number(ask): {"helper_duties": [{"agent": helper.name, "helper_unavailable": False}],
                                        "helper_duties_more": 0}}
    with store._write():
        store._db.execute("UPDATE sessions SET ended_at=100,end_reason='replaced' WHERE name=?", (helper.name,))
    assert metadata() == {_number(ask): {"helper_duties": [{"agent": helper.name, "helper_unavailable": True}],
                                        "helper_duties_more": 0}}


def test_parent_metadata_bounds_each_event_and_prioritizes_unavailable_helpers(board):
    from conftest import COORDINATOR

    store = board.store
    parent, _ = _parent_helper(board)
    source = store.create_task(COORDINATOR, CHANNEL, "Source event", builder=BUILDER, reviewer=REVIEWER)
    helpers = [store.join(f"slot-helper-{n:02d}", "claude", parent=parent) for n in reversed(range(10))]
    with store._write():
        store._db.executemany(
            """INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at,slot)
               VALUES (?,?,'assignment','fixture',?,100,?)""",
            [(_number(source), int(source.task_id[1:]), helper.name, slot) for slot, helper in enumerate(helpers, 1)],
        )
        store._db.execute("UPDATE sessions SET ended_at=100,end_reason='replaced' WHERE name=?", (helpers[0].name,))
    labels = store_actions.wake_parent_duties(store._db, parent.name, CHANNEL, [_number(source)])[_number(source)]
    assert labels["helper_duties_more"] == 2
    assert labels["helper_duties"] == [
        {"agent": "slot-helper-09", "helper_unavailable": True},
        *[{"agent": f"slot-helper-{n:02d}", "helper_unavailable": False} for n in range(7)],
    ]
    assert store_actions.wake_duty_count(store._db, parent.name, CHANNEL, after=_number(source) - 1,
                                         through=_number(source)) == 1


@pytest.mark.parametrize(("state", "generation", "expires", "channel", "ended", "expected"), [
    (None, 0, 1000, CHANNEL, False, 0),
    ("verified", 0, 1000, CHANNEL, False, 0),
    ("verified", 1, 1000, CHANNEL, False, 1),
    ("verified", 1, 1000, "other-channel", False, None),
    ("verified", 1, 1000, CHANNEL, True, None),
    ("verified", 1, 100, CHANNEL, False, None),
    ("off", 1, 1000, CHANNEL, False, None),
    ("stale", 1, 1000, CHANNEL, False, None),
    ("pending", 1, 1000, CHANNEL, False, None),
])
def test_binding_generation_checks_current_channel_and_live_session(board, state, generation, expires, channel, ended, expected):
    store = board.store
    root = store.join("state-parent", "codex", channels=[CHANNEL])
    if state is not None:
        _binding(board, root, state=state, expires=expires, generation=generation)
    if ended:
        with store._write():
            store._db.execute("UPDATE sessions SET ended_at=100,end_reason='replaced' WHERE name=?", (root.name,))
    assert binding_generation(store._db, root.name, channel, 100) == expected


def test_replaced_binding_never_falls_back_to_legacy_generation(board):
    store = board.store
    root, helper = _parent_helper(board)
    with store._write():
        store._db.execute("UPDATE wake_targets SET thread_uuid='replacement-thread' WHERE agent=?", (root.name,))
    assert binding_generation(store._db, root.name, CHANNEL, 100) is None
    ask = store.ask(BUILDER, board.create(), helper.name, "Wait for reverification.")
    assert not store._db.execute("SELECT 1 FROM parent_copies WHERE parent=? AND event_id=?",
                                 (root.name, _number(ask))).fetchone()


def test_legacy_verified_binding_still_gets_legacy_pickup_but_no_new_answer_copy(board):
    store = board.store
    parent, helper = _parent_helper(board, generation=0)
    task = board.create()
    ask = store.ask(BUILDER, task, helper.name, "Legacy pickup?")
    inquiry = store.ask(helper.name, task, BUILDER, "Legacy answer?")
    answer = store.answer(BUILDER, inquiry.data["question_id"], "Answered.")
    ids = [row[0] for row in store._db.execute("SELECT event_id FROM parent_copies WHERE parent=?", (parent.name,))]
    assert ids == [_number(ask)] and _number(answer) not in _duties(board, parent.name)


def test_helpers_must_stay_in_the_parent_team_for_a_wake_copy(board):
    store = board.store
    parent, helper = _parent_helper(board)
    store.join("other-team", "codex", channels=[CHANNEL])
    ask = store.ask(BUILDER, board.create(), helper.name, "Please check?")
    with store._write():
        store._db.execute("UPDATE team_members SET team='codex' WHERE agent=?", (helper.name,))
    assert store_pickup_read.top_parent(store._db, CHANNEL, helper.name) is None
    assert _number(ask) not in _duties(board, parent.name)


def test_bound_parent_only_projects_its_own_helpers_within_a_shared_team(board):
    store = board.store
    parent, _ = _parent_helper(board)
    other_parent = store.join("other-parent", "codex", channels=[CHANNEL], team="claude")
    other_helper = store.join("other-helper", "claude", parent=other_parent)
    ask = store.ask(BUILDER, board.create(), other_helper.name, "Only the other parent can route this.")
    assert _number(ask) not in _duties(board, parent.name)


def test_bound_parent_is_not_woken_by_its_own_ask(board):
    store = board.store
    parent, helper = _parent_helper(board)
    ask = store.ask(parent.name, board.create(), helper.name, "Please check?")
    assert _number(ask) not in _duties(board, parent.name)
    assert not store._db.execute("SELECT 1 FROM parent_copies WHERE parent=? AND event_id=?",
                                 (parent.name, _number(ask))).fetchone()


def test_migrated_copy_refuses_legacy_pickup_nudge(board):
    store = board.store
    parent, helper = _parent_helper(board)
    task = int(board.create()[1:])
    with store._write():
        nudge = store._write_event(task, "pickup.nudge", None, "ready", 100, {"target": helper.name}, {helper.name})
        assert store_pickup_read.copy_to_parent(store._db, CHANNEL, _number(nudge), helper.name, BoardPolicy()) is None
    assert _number(nudge) not in _duties(board, parent.name)


def test_helper_can_opt_out_of_migrated_parent_copy(board):
    store = board.store
    parent, helper = _parent_helper(board)
    with store._write():
        store._db.execute("INSERT INTO wake_targets(agent,method,state,set_at) VALUES (?,'none','off',100)", (helper.name,))
    ask = store.ask(BUILDER, board.create(), helper.name, "Please check?")
    assert _number(ask) not in _duties(board, parent.name)
    assert not store._db.execute("SELECT 1 FROM parent_copies WHERE parent=? AND event_id=?",
                                 (parent.name, _number(ask))).fetchone()
