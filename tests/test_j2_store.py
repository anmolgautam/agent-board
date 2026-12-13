from contextlib import closing

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import LEASE_SECONDS, Store


REVIEW_COMMIT = "a" * 40


@pytest.fixture
def collab(tmp_path):
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        for name, kind, channels in (
            ("captain", "claude", ["general"]), ("successor", "claude", ["general"]),
            ("worker", "codex", ["general"]), ("reviewer", "claude", ["general"]),
            ("other", "codex", ["docs"]), ("backup", "codex", ["general"]),
        ):
            store.join(name, kind, channels=channels, team="claude" if channels == ["general"] and name != "captain" else None)
        yield store


def refused(code, operation, *args, **kwargs):
    with pytest.raises(BoardError) as error:
        operation(*args, **kwargs)
    assert error.value.code == code


def create(store, **assignments):
    store.coordinator_take("captain", "general")
    return store.create_task("captain", "general", "Build", **assignments)


def building(store, path, **assignments):
    task = create(store, **assignments)
    claim = store.claim("worker", task.task_id, worktree=path, cause=task.id)
    return task, claim


def decision(store, task, cause, actor="captain"):
    return store.decision_ask(actor, task, "What scope?", "One file", ["One file", "Two files"], cause=cause)


def test_coordinator_take_and_replace(collab):
    assert collab.coordinator_take("captain", "general") == "captain"
    refused("lead_taken", collab.coordinator_take, "successor", "general")
    assert collab.coordinator_take("successor", "general", replace=True, expect="captain:1") == "successor"
    assert collab.coordinator("general") == "successor"


@pytest.mark.parametrize("name", ["coordinator", "COORDINATOR", "CoOrDiNaToR"])
def test_coordinator_name_reserved(collab, name):
    refused("not_allowed", collab.join, name, "codex")


def test_coordinator_alias_routes_to_successor(collab):
    task = create(collab, builder="worker", reviewer="reviewer").task_id
    collab.coordinator_take("successor", "general", replace=True, expect="captain:1")
    lead = collab.post("worker", task, "@LeAd look at this")
    assert "successor" in lead.recipients
    assert lead.data["mentions"] == ["successor"]
    result = collab.post("worker", task, "@CoOrDiNaToR look at this")
    assert "captain" in result.recipients and result.data["mentions"] == ["captain"]
    assert "coordinator" not in result.recipients
    assert collab.handoff("worker", task).coordinator == "successor"


@pytest.mark.parametrize("former", [False, True], ids=["non-holder", "replaced"])
@pytest.mark.parametrize("operation", ["create", "assign", "ask", "answer", "done"])
def test_coordinator_only_actions(collab, tmp_path, former, operation):
    task, _ = building(collab, tmp_path)
    if operation == "answer":
        ask = decision(collab, task.task_id, task.id)
    if former:
        collab.coordinator_take("successor", "general", replace=True, expect="captain:1")
    if former:
        collab.team_take("successor", "general", "claude", replace=True, expect="captain:1")
    actor = "captain" if former else "reviewer"
    match operation:
        case "create":
            refused("not_allowed", collab.create_task, actor, "general", "Build")
        case "assign":
            refused("not_allowed", collab.task_assign, actor, task.task_id, reviewer="reviewer")
        case "ask":
            refused("not_allowed", decision, collab, task.task_id, task.id, actor)
        case "answer":
            refused("not_allowed", collab.decision_answer, actor, ask.data["decision_id"], "Any words")
        case "done":
            refused("not_allowed", collab.mark_done, actor, task.task_id, merged="badcafe", cause=task.id)


def test_unassigned_fanout_next_filter_and_bound(collab):
    first = create(collab)
    assert set(first.recipients) == {"backup", "reviewer", "successor", "worker"}
    assert collab.handoff("worker", first.task_id).worktree is None
    assert collab.handoff("worker", first.task_id).builder is None
    collab.create_task("captain", "general", "Assigned elsewhere", builder="backup")
    collab.create_task("captain", "general", "Reviews only", reviewer="worker")
    unassigned = [collab.create_task("captain", "general", f"Ready {i}").task_id for i in range(22)]
    ready = collab.task_next("worker", channel="general")
    assert [item.id for item in ready] == [first.task_id, *unassigned[:19]]
    assert collab.task_next("worker") == ready
    assert collab.task_next("other") == []
    assert collab.handoff("worker", first.task_id).state == "ready"


def test_assign_kinds_and_review_without_reviewer(collab, tmp_path):
    task = create(collab).task_id
    refused("not_allowed", collab.task_assign, "captain", task, builder="worker", reviewer="backup")
    collab.task_assign("captain", task, builder="worker")
    assert collab.handoff("worker", task).worktree is None
    claim = collab.claim("worker", task, worktree=tmp_path)
    refused("no_reviewer", collab.review_request, "worker", task, claim.id, REVIEW_COMMIT)
    refused("not_allowed", collab.task_assign, "captain", task, reviewer="backup")
    collab.task_assign("captain", task, reviewer="reviewer")
    assert collab.review_request("worker", task, claim.id, REVIEW_COMMIT).recipients == ("captain", "reviewer")


def test_null_recipients_and_takeover_before_reviewer(collab, tmp_path):
    task, old = building(collab, tmp_path / "old")
    assert collab.post("worker", task.task_id, "hi").recipients == ("captain",)
    collab._clock.advance(LEASE_SECONDS)
    new = collab.takeover("backup", task.task_id, tmp_path / "new", from_claim=old.id)
    assert collab.handoff("backup", task.task_id).reviewer is None
    assert new.agent == "backup" and new.id != old.id


@pytest.mark.parametrize("paused", [False, True], ids=["live", "paused"])
def test_worktree_is_exclusive_for_claim_and_takeover(collab, tmp_path, paused):
    stale, old = building(collab, tmp_path / "stale")
    collab._clock.advance(LEASE_SECONDS)
    collab.expire_due()
    root = tmp_path / "held"
    root.mkdir()
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    task, claim = building(collab, root, reviewer="reviewer")
    if paused:
        collab.review_request("worker", task.task_id, claim.id, REVIEW_COMMIT)
        collab._clock.advance(2 * LEASE_SECONDS)
    second = create(collab)
    refused("worktree_in_use", collab.claim, "backup", second.task_id, worktree=link)
    refused("worktree_in_use", collab.takeover, "backup", stale.task_id, link, from_claim=old.id)
    assert collab.handoff("backup", second.task_id).worktree is None


def test_claim_replay_returns_original_result(collab, tmp_path, git_root):
    task, claim = building(collab, git_root)
    alias = tmp_path / "alias"
    alias.symlink_to(git_root, target_is_directory=True)
    assert collab.claim("worker", task.task_id, worktree=alias, cause=task.id) == claim
    assert [event.type for event in collab.read_thread("worker", task.task_id)] == ["task.create", "claim"]


@pytest.mark.parametrize("origin", ["building", "fixing", "in_review"])
def test_relay_free_text_delivered_once_and_restores_state(collab, tmp_path, origin):
    task, claim = building(collab, tmp_path, reviewer="reviewer")
    cause = task.id
    request = None
    if origin != "building":
        request = collab.review_request("worker", task.task_id, claim.id, REVIEW_COMMIT)
        cause = request.id
        if origin == "fixing":
            cause = collab.verdict("reviewer", task.task_id, REVIEW_COMMIT, "findings", "Fix", cause=cause).id
        else:
            question = collab.ask("reviewer", task.task_id, "@coordinator", "Which scope?", cause=cause)
            assert question.state == "in_review"
            assert collab.handoff("reviewer", task.task_id).review_request_id == request.id
            cause = question.id
    asked = decision(collab, task.task_id, cause)
    assert asked.state == "blocked_owner"
    collab._clock.advance(2 * LEASE_SECONDS)
    did = asked.data["decision_id"]
    refused("too_large", collab.decision_answer, "captain", did, "é" * 2049)
    answer = collab.decision_answer("captain", did, "Owner picked a third option")
    assert answer == collab.decision_answer("captain", did, "Owner picked a third option")
    assert answer.author == "captain" and answer.data["source"] == "owner" and answer.state == origin
    assert [entry.id for entry in collab.inbox("worker")].count(answer.id) == 1
    if origin == "in_review":
        assert collab.handoff("worker", task.task_id).review_request_id == request.id
        assert collab.claim_check("worker", task.task_id, claim.id).lease_until is None
    else:
        collab._clock.advance(LEASE_SECONDS - 1)
        assert collab.handoff("worker", task.task_id).state == origin
        collab._clock.advance(1)
        assert collab.handoff("worker", task.task_id).state == "stale"


def test_question_routing_permissions_replay_and_handoff(collab):
    task = create(collab)
    ask = collab.ask("worker", task.task_id, "@reviewer", "Which scope?", cause=task.id)
    assert ask.recipients == ("reviewer",) and ask.state == "ready"
    assert collab.ask("worker", task.task_id, "@reviewer", "Which scope?", cause=task.id) == ask
    qid = ask.data["question_id"]
    assert [q.id for q in collab.handoff("worker", task.task_id).open_questions] == [qid]
    refused("not_allowed", collab.answer, "backup", qid, "No")
    for i, actor in enumerate(("reviewer", "worker", "captain")):
        if i:
            ask = collab.ask("worker", task.task_id, "@reviewer", f"Question {i}")
            qid = ask.data["question_id"]
        reply = collab.answer(actor, qid, "Yes", cause=ask.id)
        assert reply.recipients == (("worker",) if actor != "worker" else ("reviewer",))
        assert collab.answer(actor, qid, "Yes", cause=ask.id) == reply
    assert collab.handoff("worker", task.task_id).open_questions == ()


def test_question_byte_and_open_count_bounds(collab):
    task = create(collab).task_id
    refused("too_large", collab.ask, "worker", task, "@reviewer", "é" * 2049)
    first = collab.ask("worker", task, "@reviewer", "é" * 2048)
    for _ in range(19):
        collab.ask("worker", task, "@reviewer", "Another one")
    refused("too_many_questions", collab.ask, "worker", task, "@reviewer", "One too many")
    refused("too_large", collab.answer, "reviewer", first.data["question_id"], "é" * 2049)
    collab.answer("reviewer", first.data["question_id"], "é" * 2048)
    collab.ask("worker", task, "@reviewer", "One replacement")
    assert len(collab.handoff("worker", task).open_questions) == 20


def test_done_tied_to_current_pass(collab, tmp_path):
    task, claim = building(collab, tmp_path, reviewer="reviewer")

    def passed(sha):
        request = collab.review_request("worker", task.task_id, claim.id, sha)
        return collab.verdict("reviewer", task.task_id, sha, "pass", "OK", cause=request.id)

    latest_commit, merged_commit = "b" * 40, "c" * 40
    first = passed(REVIEW_COMMIT)
    latest = passed(latest_commit)
    refused("stale_pass", collab.mark_done, "captain", task.task_id, merged=merged_commit, cause=first.id)
    result = collab.mark_done("captain", task.task_id, merged=merged_commit, cause=latest.id)
    assert collab.mark_done("captain", task.task_id, merged=merged_commit, cause=latest.id) == result
    handoff = collab.handoff("worker", task.task_id)
    assert (handoff.state, handoff.review_commit, handoff.merged_commit) == ("done", latest_commit, merged_commit)
    refused("claim_lost", collab.claim_check, "worker", task.task_id, claim.id)


def test_handover_delivery_does_not_change_saved_result(collab, tmp_path):
    task, _ = building(collab, tmp_path)
    question = collab.ask("worker", task.task_id, "@lead", "Question", cause=task.id)
    asked = decision(collab, task.task_id, question.id)
    collab.coordinator_take("successor", "general", replace=True, expect="captain:1")
    assert {question.id, asked.id} <= {entry.id for entry in collab.inbox("successor")}
    assert collab.ask("worker", task.task_id, "@lead", "Question", cause=task.id) == question
    assert collab.read_thread("worker", task.task_id)[-1] == asked


def test_j1_schema_is_refused_without_rewriting_it(tmp_path):
    import sqlite3

    path = tmp_path / "j1.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            PRAGMA user_version = 1;
            CREATE TABLE marker (value TEXT NOT NULL);
            INSERT INTO marker VALUES ('from J1');
        """)
    refused("schema_old", Store, path)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT value FROM marker").fetchone() == ("from J1",)
