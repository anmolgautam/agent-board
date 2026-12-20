"""Actionable wake pages for a bound coordinator."""

from agent_board import store_actions
from conftest import BUILDER, REVIEWER
from helpers_server import CHANNEL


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
    leaf = store.join("round-leaf", "opencode", parent=middle)
    assert store_pickup_read.top_parent(store._db, CHANNEL, leaf.name) == parent.name
    assert store_pickup_read.top_parent(store._db, CHANNEL, parent.name) is None
    with store._write():
        store._db.execute("DELETE FROM team_members WHERE agent=? AND channel=?", (middle.name, CHANNEL))
    assert store_pickup_read.top_parent(store._db, CHANNEL, leaf.name) is None


def _binding(board, parent, *, state="verified", expires=1000, generation=1):
    with board.store._write():
        board.store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                        generation,channel,repo_id,expires_at)
               VALUES (?,'codex_queue','fixture-thread',?,?,100,?,?,'fixture-project',?)""",
            (parent.name, state, parent.handle, generation, CHANNEL, expires),
        )


def test_bound_parent_sees_nested_helper_request_and_return(board):
    store = board.store
    task = board.create()
    parent = store.join("parent-session", "codex", channels=[CHANNEL])
    middle = store.join("middle-session", "opencode", parent=parent)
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


def test_count_uses_same_duties_and_both_event_bounds(board):
    store = board.store
    task = board.create()
    first = store.ask(BUILDER, task, REVIEWER, "One?")
    store.post(BUILDER, task, f"@{REVIEWER} quiet")
    second = store.ask(BUILDER, task, REVIEWER, "Two?")
    store.ask(BUILDER, task, REVIEWER, "Three?")
    assert store_actions.wake_duty_count(store._db, REVIEWER, CHANNEL, after=int(first.id[2:]),
                                         through=int(second.id[2:])) == 1
