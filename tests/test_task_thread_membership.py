"""Expected membership policy for task threads in a temporary Store."""

import pytest

from agent_board.errors import NotAllowed, NotFound
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import CHANNEL


@pytest.mark.parametrize("operation", ["read", "snapshot", "post", "ask", "answer"])
def test_nonmember_cannot_access_a_task_thread(board, operation):
    store = board.store
    task = board.create()
    outsider = "outside-agent"
    store.join(outsider, "codex", channels=["elsewhere"])

    if operation == "answer":
        question = store.ask(COORDINATOR, task, f"@{REVIEWER}", "Review question")
        # Represent a historical assignment whose membership was removed.
        with store._write():
            store._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, REVIEWER))
        with pytest.raises(NotAllowed):
            store.answer(REVIEWER, question.data["question_id"], "Former reviewer answer")
        return

    with pytest.raises(NotAllowed):
        match operation:
            case "read":
                store.read_thread(outsider, task)
            case "snapshot":
                store.read_thread(outsider, task, snapshot=True)
            case "post":
                store.post(outsider, task, "Outside comment")
            case "ask":
                store.ask(outsider, task, f"@{REVIEWER}", "Outside question")


def test_current_builder_and_reviewer_can_read_and_contribute(board):
    store = board.store
    task = board.create()

    posted = store.post(BUILDER, task, "Ready to start")
    asked = store.ask(REVIEWER, task, f"@{BUILDER}", "Which approach?")
    answered = store.answer(BUILDER, asked.data["question_id"], "Use the existing API")

    for member in (BUILDER, REVIEWER):
        assert store.read_thread(member, task)[-3:] == [posted, asked, answered]


def test_owner_keeps_existing_task_thread_access(board):
    store = board.store
    task = board.create()
    posted = store.post(OWNER, task, "Existing Store owner access")

    assert store.read_thread(OWNER, task)[-1] == posted
    assert store.read_thread(OWNER, task, snapshot=True)[-1] == posted


def test_unknown_task_keeps_not_found(board):
    with pytest.raises(NotFound):
        board.store.read_thread(BUILDER, "T99999")


def test_task_mentions_only_deliver_to_current_members_and_owner(board):
    store = board.store
    outsider = "outside-agent"
    store.join(outsider, "codex", channels=["elsewhere"])
    task = board.create()

    event = store.post(COORDINATOR, task, f"@{outsider} @{REVIEWER} @{OWNER} Synthetic update")

    assert store.inbox(outsider) == []
    assert event in store.inbox(REVIEWER)
    assert event in store.inbox(OWNER)


def test_former_poster_stops_receiving_but_keeps_prior_deliveries(board):
    store = board.store
    former = "former-member"
    store.join(former, "codex", channels=[CHANNEL], team="claude")
    task = board.create()
    store.post(former, task, "I am following this task")
    prior = store.post(COORDINATOR, task, "Sent while the recipient was a member")
    assert store.inbox(former) == [prior]

    with store._write():
        store._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, former))

    store.post(COORDINATOR, task, "Current members only")

    assert store.inbox(former) == [prior]


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("snapshot", [False, True])
def test_handoff_requires_task_membership(board, bound, snapshot):
    store = board.store
    task = board.create()
    outsider = "outside-agent"
    store.join(outsider, "codex", channels=["elsewhere"])
    if bound:
        with store._write():
            store._db.execute("UPDATE channels SET git_dir=?, repo=? WHERE channel=?",
                              (str(board.worktree / ".git"), str(board.worktree), CHANNEL))

    with pytest.raises(NotAllowed):
        store.handoff(outsider, task, snapshot=snapshot)

    for actor in (BUILDER, REVIEWER, OWNER):
        assert store.handoff(actor, task, snapshot=snapshot).task_id == task


def test_claim_and_followup_operations_require_membership(board):
    store = board.store
    task = board.create()
    outsider = "outside-agent"
    store.join(outsider, "codex", channels=["elsewhere"])

    with pytest.raises(NotAllowed):
        store.claim(outsider, task, worktree=board.replacement)

    claim = store.claim(BUILDER, task, worktree=board.worktree)
    with pytest.raises(NotAllowed):
        store.claim_status(outsider, task, claim.id)
    with pytest.raises(NotAllowed):
        store.renew(outsider, task, claim.id)

    board.clock.advance(601)
    with pytest.raises(NotAllowed):
        store.takeover(outsider, task, board.replacement, from_claim=claim.id)


def test_decision_relay_requires_current_membership_in_addition_to_the_lead_role(board):
    store = board.store
    task, claim = board.start()
    question = board.question(task, claim)
    with store._write():
        store._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, COORDINATOR))

    with pytest.raises(NotAllowed):
        store.decision_answer(COORDINATOR, question.data["decision_id"], "Here is the owner's choice")
