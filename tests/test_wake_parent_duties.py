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
