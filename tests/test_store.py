from dataclasses import replace
import hashlib
import sqlite3

import pytest

from agent_board.errors import (
    AlreadyExists, NameTaken, NoSession, BoardError, ClaimLost, InvalidInput, InvalidTransition, NotAllowed,
    NotFound, StalePass, StaleVerdict, TooLarge,
)
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REPLACEMENT, REVIEWER


FIRST_COMMIT = "a1b2c30" + "0" * 33
SECOND_COMMIT = "d4e5f60" + "0" * 33
THIRD_COMMIT = "f" * 40
MERGED_COMMIT = "de" * 20


def _events(store, task):
    return store.read_thread(OWNER, task, limit=50)


def _types(store, task):
    return [event.type for event in _events(store, task)]


def _inbox_ids(store, actor):
    return [event.id for event in store.inbox(actor)]


def _review(store, task, claim, commit, cause=None):
    return store.review_request(BUILDER, task, claim.id, commit, cause=cause)


def _verdict(store, task, request, result="findings", body="P1 leaves half a note"):
    return store.verdict(
        REVIEWER, task, request.data["commit"], result, body, cause=request.id,
    )


def test_wal_identity_and_role_guards(board):
    store = board.store
    session = store.join("new-agent", "claude", channels=["#ctx-fix"])
    agent = store.authenticate(session)
    assert (agent.name, agent.kind, agent.channels) == (
        "new-agent", "claude", ("#ctx-fix",),
    )
    with sqlite3.connect(board.path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        digest, = db.execute("SELECT secret_hash FROM sessions WHERE name = 'new-agent'").fetchone()
    assert digest == hashlib.sha256(bytes.fromhex(session.secret)).hexdigest()
    assert session.secret not in repr(agent)
    with pytest.raises(NoSession):
        store.authenticate(replace(session, secret="0" * 64))
    with pytest.raises(NoSession):
        store.join("helper", "claude", parent=replace(session, secret="0" * 64))
    assert store.create_task(COORDINATOR, "#ctx-fix", "brief", builder=BUILDER, reviewer=REVIEWER).author == COORDINATOR
    with pytest.raises(NotAllowed):
        store.create_task(COORDINATOR, "#ctx-fix", "same kind", builder=BUILDER, reviewer=REPLACEMENT)
    with pytest.raises(NameTaken):
        store.join("new-agent", "claude")
    with pytest.raises(AlreadyExists):
        store.bootstrap_owner("claude")
    task = board.create()
    with pytest.raises(NotAllowed):
        store.claim(REPLACEMENT, task, worktree=board.replacement)


def test_claim_next_ready_is_scoped_to_channel_and_assignment(board):
    store = board.store
    first, second = board.create(), board.create()
    store.join("other-lead", "claude", channels=["#other"])
    store.coordinator_take("other-lead", "#other")
    store.join("other-builder", "codex", channels=["#other"], team="claude")
    other = store.create_task(
        "other-lead", "#other", "Other", builder="other-builder", reviewer="other-lead",
    ).task_id
    with pytest.raises(NotFound):
        store.claim(REPLACEMENT, worktree=board.replacement, ready_channel="#ctx-fix")
    assert store.claim(BUILDER, worktree=board.worktree, ready_channel="#ctx-fix").task_id == first
    assert store.claim(BUILDER, worktree=board.replacement, ready_channel="#ctx-fix").task_id == second
    with pytest.raises(NotFound):
        store.claim(BUILDER, worktree=board.worktree, ready_channel="#ctx-fix")
    board.clock.advance(600)
    assert store.claim("other-builder", worktree=board.replacement.parent / "third", ready_channel="#other").task_id == other


def test_claim_and_takeover_replay_return_original_claim_snapshot(board):
    store = board.store
    task = board.create()
    created, = _events(store, task)
    claim = store.claim(BUILDER, task, worktree=board.worktree, cause=created.id)
    board.clock.advance(20)
    assert store.renew(BUILDER, task, claim.id) != claim
    assert store.claim(BUILDER, task, worktree=board.worktree, cause=created.id) == claim
    board.clock.advance(600)
    stale = _events(store, task)[-1]
    replacement = store.takeover(REPLACEMENT, task, board.replacement, cause=stale.id, from_claim=claim.id)
    assert store.takeover(REPLACEMENT, task, board.replacement, cause=stale.id, from_claim=claim.id) == replacement
    assert _types(store, task) == ["task.create", "claim", "state.stale", "claim.lost", "takeover"]
    assert _events(store, task)[-1].cause == stale.id


def test_expired_claim_refuses_writes_without_losing_stale_event(board):
    store = board.store
    task, claim = board.start()
    cause = store.post(BUILDER, task, "@coordinator question")
    board.clock.advance(600)
    with pytest.raises(ClaimLost) as error:
        _review(store, task, claim, FIRST_COMMIT)
    assert error.value.code == "claim_lost"
    assert store.handoff(OWNER, task).state == "stale"
    assert _types(store, task) == ["task.create", "claim", "post", "state.stale"]
    with pytest.raises(ClaimLost):
        store.renew(BUILDER, task, claim.id)
    for claim_id in (None, claim.id):
        with pytest.raises(InvalidTransition) as invalid:
            store.decision_ask(COORDINATOR, task, "?", "A", ["A", "B"], cause=cause.id, claim_id=claim_id)
        assert invalid.value.details == {"state": "stale", "action": "decision_ask"}
    assert _types(store, task)[-1] == "state.stale"
    assert store.post(BUILDER, task, "A handoff comment", claim_id=claim.id).state == "stale"
    assert store.handoff(OWNER, task).state == "stale"


def test_claim_bound_renewal_and_read_triggered_expiry(board):
    store = board.store
    task, claim = board.start()
    assert claim.lease_until == 700
    board.clock.advance(500)
    with pytest.raises(ClaimLost):
        store.renew(BUILDER, task, "c-wrong")
    with pytest.raises(ClaimLost):
        store.renew(REPLACEMENT, task, claim.id)
    renewed = store.renew(BUILDER, task, claim.id)
    assert renewed.lease_until == 1200
    board.clock.advance(500)
    store.post(BUILDER, task, "working", claim_id=claim.id)
    board.clock.advance(100)
    assert store.handoff(OWNER, task).state == "building"
    board.clock.advance(500)
    assert store.read_thread(OWNER, task)[-1].type == "state.stale"
    assert "state.stale" in [event.type for event in store.inbox(BUILDER)]


def test_lease_pauses_and_restarts_after_late_answers_and_findings(board):
    store = board.store
    task, claim = board.start()
    asked = board.question(task, claim)
    board.clock.advance(1000)
    assert store.handoff(OWNER, task).state == "blocked_owner"
    assert store.claim_check(BUILDER, task, claim.id).lease_until is None
    assert store.handoff(OWNER, task).open_decisions[0].id == asked.data["decision_id"]
    answer = store.decision_answer(COORDINATOR, asked.data["decision_id"], "overall")
    assert answer.state == "building"
    board.clock.advance(599)
    assert store.handoff(OWNER, task).state == "building"
    request = _review(store, task, claim, FIRST_COMMIT, answer.id)
    board.clock.advance(1000)
    assert store.handoff(OWNER, task).state == "in_review"
    assert store.renew(BUILDER, task, claim.id).lease_until is None
    finding = _verdict(store, task, request)
    assert finding.state == "fixing"
    assert store.handoff(OWNER, task).open_findings == (finding,)
    asked_again = board.question(task, claim)
    board.clock.advance(700)
    assert store.handoff(OWNER, task).state == "blocked_owner"
    assert store.decision_answer(COORDINATOR, asked_again.data["decision_id"], "overall").state == "fixing"
    board.clock.advance(599)
    assert store.handoff(OWNER, task).state == "fixing"
    board.clock.advance(1)
    assert store.handoff(OWNER, task).state == "stale"


def test_takeover_requires_a_new_agent_and_canonical_worktree(board):
    store = board.store
    task, old = board.start()
    finding = _verdict(store, task, _review(store, task, old, FIRST_COMMIT))
    alias = board.path.parent / "symlink"
    alias.symlink_to(board.worktree, target_is_directory=True)
    board.clock.advance(1800)
    with pytest.raises(NotAllowed):
        store.takeover(BUILDER, task, board.replacement, from_claim=old.id)
    for path in (board.worktree, alias, board.replacement / ".." / board.worktree.name):
        with pytest.raises(NotAllowed):
            store.takeover(REPLACEMENT, task, path, from_claim=old.id)
    case_alias = board.worktree.with_name(board.worktree.name.upper())
    if case_alias.exists() and case_alias.samefile(board.worktree):
        with pytest.raises(NotAllowed):
            store.takeover(REPLACEMENT, task, case_alias, from_claim=old.id)
    before = _events(store, task)
    new = store.takeover(REPLACEMENT, task, board.replacement, from_claim=old.id)
    assert new.agent == REPLACEMENT and new.worktree == str(board.replacement)
    assert new.id != old.id and new.lease_until == board.clock.now() + 600
    assert store.handoff(OWNER, task).state == "fixing"
    assert store.handoff(OWNER, task).open_findings == (finding,)
    assert store.claim_check(REPLACEMENT, task, new.id).id == new.id
    with pytest.raises(ClaimLost) as lost:
        store.claim_check(BUILDER, task, old.id)
    assert lost.value.details == {"agent": REPLACEMENT, "worktree": str(board.replacement)}
    with pytest.raises(ClaimLost):
        _review(store, task, old, SECOND_COMMIT)
    with pytest.raises(ClaimLost):
        store.decision_ask(COORDINATOR, task, "?", "A", ["A", "B"], cause=finding.id, claim_id=old.id)
    after = _events(store, task)
    assert after[:-2] == before
    assert [event.type for event in after[-2:]] == ["claim.lost", "takeover"]
    assert store.post(BUILDER, task, "still able to comment", claim_id=old.id).state == "fixing"


def test_atomic_event_fault_rolls_back_state_event_inbox_and_result(board):
    task, claim = board.start()
    cause = board.store.post(OWNER, task, "review when ready")
    before = _events(board.store, task)
    inbox = {name: _inbox_ids(board.store, name) for name in (COORDINATOR, REVIEWER, OWNER)}

    def fail(event_id):
        assert event_id.startswith("e-")
        raise RuntimeError("injected between event and inbox")

    store = Store(board.path, clock=board.clock)
    store._event_fault = fail
    try:
        with pytest.raises(RuntimeError, match="between event and inbox"):
            _review(store, task, claim, FIRST_COMMIT, cause.id)
    finally:
        store.close()
    assert _events(board.store, task) == before
    assert board.store.handoff(OWNER, task).state == "building"
    assert {name: _inbox_ids(board.store, name) for name in inbox} == inbox
    result = _review(board.store, task, claim, FIRST_COMMIT, cause.id)
    assert result.state == "in_review"
    assert _review(board.store, task, claim, FIRST_COMMIT, cause.id) == result


def test_reply_before_inbox_read_and_coordinator_only_answer(board):
    store = board.store
    task, claim = board.start()
    asked = board.question(task, claim)
    decision_id = asked.data["decision_id"]
    with pytest.raises(NotAllowed):
        store.decision_answer(BUILDER, decision_id, "overall")
    with pytest.raises(NotAllowed):
        store.decision_answer(OWNER, decision_id, "neither")
    answer = store.decision_answer(COORDINATOR, decision_id, "overall")
    assert store.decision_answer(COORDINATOR, decision_id, "overall") == answer
    with pytest.raises(InvalidTransition):
        store.decision_answer(COORDINATOR, decision_id, "per tool")
    assert answer.id in _inbox_ids(store, BUILDER)
    assert _types(store, task).count("decision.answer") == 1
    assert not store.handoff(OWNER, task).open_decisions


def test_crash_before_ack_replays_delivery_and_caused_actions(board):
    from agent_board.store import Store

    store = board.store
    task, claim = board.start()
    finding = _verdict(store, task, _review(store, task, claim, FIRST_COMMIT))
    reader = Store(board.path, clock=board.clock)
    try:
        assert finding.id in _inbox_ids(reader, BUILDER)
        posted = reader.post(BUILDER, task, "fixed", cause=finding.id, claim_id=claim.id)
        requested = _review(reader, task, claim, SECOND_COMMIT, finding.id)
    finally:
        reader.close()
    assert finding.id in _inbox_ids(store, BUILDER)
    assert store.post(BUILDER, task, "fixed", cause=finding.id, claim_id=claim.id) == posted
    assert _review(store, task, claim, SECOND_COMMIT, finding.id) == requested
    assert store.ack(BUILDER, [finding.id]) == 1
    assert store.ack(BUILDER, [finding.id]) == 0
    assert finding.id not in _inbox_ids(store, BUILDER)
    assert _types(store, task) == ["task.create", "claim", "review.request", "verdict", "post", "review.request"]


def test_ack_is_atomic_scoped_and_does_not_append_events(board):
    store = board.store
    task, _ = board.start()
    created, claimed = _events(store, task)
    assert store.ack(BUILDER, [created.id, claimed.id, created.id]) == 1
    assert _inbox_ids(store, BUILDER) == []
    assert _inbox_ids(store, REVIEWER) == [created.id, claimed.id]
    assert store.ack(BUILDER, [created.id, created.id]) == 0
    assert _events(store, task) == [created, claimed]


def test_routing_mentions_posters_roles_and_system_events(board):
    store = board.store
    task, claim = board.start()
    create, claimed = _events(store, task)
    assert set(create.recipients) == {BUILDER, REVIEWER}
    assert set(claimed.recipients) == {COORDINATOR, REVIEWER}
    posted = store.post(OBSERVER, task, "@owner @owner @observer @missing")
    assert set(posted.recipients) == {BUILDER, REVIEWER, COORDINATOR, OWNER}
    asked = store.decision_ask(COORDINATOR, task, "@owner pick", "A", ["A", "B"], cause=posted.id)
    assert set(asked.recipients) == {OWNER, BUILDER, REVIEWER, OBSERVER}
    answered = store.decision_answer(COORDINATOR, asked.data["decision_id"], "A")
    assert set(answered.recipients) == {BUILDER, REVIEWER, OBSERVER}
    requested = _review(store, task, claim, FIRST_COMMIT, answered.id)
    assert set(requested.recipients) == {REVIEWER, COORDINATOR, OBSERVER}
    found = _verdict(store, task, requested, body="mention @owner")
    assert set(found.recipients) == {BUILDER, COORDINATOR, OWNER, OBSERVER}
    assert found.id in _inbox_ids(store, BUILDER)
    board.clock.advance(1800)
    stale = store.read_thread(OWNER, task)[-1]
    assert stale.type == "state.stale"
    assert set(stale.recipients) == {BUILDER, REVIEWER, COORDINATOR, OBSERVER}
    replacement = store.takeover(REPLACEMENT, task, board.replacement, from_claim=claim.id)
    lost, takeover = _events(store, task)[-2:]
    assert lost.type == "claim.lost"
    assert set(lost.recipients) == {BUILDER, REVIEWER, COORDINATOR, OBSERVER}
    assert takeover.type == "takeover"
    assert set(takeover.recipients) == {REVIEWER, COORDINATOR, OBSERVER}
    request = store.review_request(REPLACEMENT, task, replacement.id, SECOND_COMMIT)
    passed = _verdict(store, task, request, "pass")
    assert set(passed.recipients) == {REPLACEMENT, COORDINATOR, OBSERVER}
    with pytest.raises(NotAllowed):
        store.mark_done(OWNER, task, merged=MERGED_COMMIT, cause=passed.id)
    done = store.mark_done(COORDINATOR, task, merged=MERGED_COMMIT, cause=passed.id)
    assert set(done.recipients) == {REPLACEMENT, REVIEWER, OBSERVER}
    assert len({event.id for event in _events(store, task)}) == len(_events(store, task))


def test_verdict_binds_sha_and_current_event_in_a_b_a(board):
    store = board.store
    task, claim = board.start()
    first_a = _review(store, task, claim, FIRST_COMMIT)
    with pytest.raises(StaleVerdict):
        store.verdict(REVIEWER, task, FIRST_COMMIT, "pass", "missing cause")
    with pytest.raises(StaleVerdict):
        store.verdict(REVIEWER, task, FIRST_COMMIT, "pass", "bogus cause", cause="e-bogus")
    with pytest.raises(InvalidInput):
        _review(store, task, claim, FIRST_COMMIT)
    b = _review(store, task, claim, SECOND_COMMIT)
    with pytest.raises(StaleVerdict):
        _verdict(store, task, first_a)
    second_a = _review(store, task, claim, FIRST_COMMIT)
    with pytest.raises(StaleVerdict):
        _verdict(store, task, first_a)
    with pytest.raises(StaleVerdict):
        store.verdict(REVIEWER, task, SECOND_COMMIT, "pass", "wrong SHA", cause=second_a.id)
    with pytest.raises(StaleVerdict):
        _verdict(store, task, b)
    with pytest.raises(NotAllowed):
        store.verdict(OWNER, task, FIRST_COMMIT, "pass", "wrong reviewer", cause=second_a.id)
    passed = _verdict(store, task, second_a, "pass")
    assert _verdict(store, task, second_a, "pass") == passed
    assert store.handoff(OWNER, task).current_verdict == passed
    latest = _review(store, task, claim, THIRD_COMMIT)
    assert _verdict(store, task, second_a, "pass") == passed
    with pytest.raises(StaleVerdict):
        store.verdict(REVIEWER, task, SECOND_COMMIT, "pass", "wrong SHA", cause=second_a.id)
    summary = store.handoff(OWNER, task)
    assert (summary.state, summary.review_commit, summary.review_request_id, summary.current_verdict) == (
        "in_review", THIRD_COMMIT, latest.id, None,
    )
    assert summary.next_to_act == REVIEWER
    assert store.read_thread(OWNER, task)[-2:] == [passed, latest]


def test_decision_retry_returns_original_after_answer(board):
    store = board.store
    task, _ = board.start()
    cause = store.post(BUILDER, task, "@coordinator question")
    asked = store.decision_ask(COORDINATOR, task, "Choose", "A", ["A", "B"], cause=cause.id)
    store.decision_answer(COORDINATOR, asked.data["decision_id"], "A")
    assert store.decision_ask(COORDINATOR, task, "Choose", "A", ["A", "B"], cause=cause.id) == asked
    assert _types(store, task).count("decision.ask") == 1
    board.clock.advance(600)
    assert store.decision_ask(COORDINATOR, task, "Choose", "A", ["A", "B"], cause=cause.id) == asked
    assert _types(store, task)[-1] == "state.stale"


def test_decision_ask_refuses_missing_cause(board):
    task, _ = board.start()
    with pytest.raises(InvalidInput):
        board.store.decision_ask(COORDINATOR, task, "Choose", "A", ["A", "B"], cause=None)
    assert _types(board.store, task) == ["task.create", "claim"]


def test_ack_after_action_when_answer_delivery_is_replayed(board):
    store = board.store
    task, claim = board.start()
    decision = board.question(task, claim)
    answer = store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    assert answer.id in _inbox_ids(store, BUILDER)
    assert answer.id in _inbox_ids(store, BUILDER)
    request = _review(store, task, claim, FIRST_COMMIT, answer.id)
    assert request.id in _inbox_ids(store, REVIEWER)
    assert store.ack(BUILDER, [answer.id]) == 1
    assert answer.id not in _inbox_ids(store, BUILDER)
    assert _types(store, task).count("review.request") == 1


def test_bounds_byte_limits_inbox_and_thread_pages(board):
    store = board.store
    task = board.create()
    store.post(OWNER, task, "é" * 8192)
    with pytest.raises(TooLarge):
        store.post(OWNER, task, "é" * 8192 + "x")
    for index in range(55):
        store.post(OWNER, task, str(index))
    latest = store.read_thread(OWNER, task, limit=500)
    earliest = store.read_thread(OWNER, task, before=latest[0].id)
    all_events = earliest + latest
    assert len(latest) == 50 and len(earliest) == 7
    assert store.read_thread(OWNER, task) == latest[-20:]
    numbers = [int(event.id.removeprefix("e-")) for event in all_events]
    assert numbers == sorted(set(numbers))
    assert store.inbox(BUILDER, limit=500) == all_events[:50]
    assert store.ack(BUILDER, [event.id for event in all_events[:50]]) == 50
    assert store.inbox(BUILDER) == all_events[50:]
    assert store.handoff(BUILDER, task).unread_count == 7


def test_duplicate_action_scoped_by_actor_cause_and_action(board):
    store = board.store
    task, claim = board.start()
    cause = store.post(COORDINATOR, task, "please review")
    first = store.post(BUILDER, task, "started", cause=cause.id)
    second = store.post(OWNER, task, "watching", cause=cause.id)
    request = _review(store, task, claim, FIRST_COMMIT, cause.id)
    assert len({first.id, second.id, request.id}) == 3
    assert store.post(BUILDER, task, "started", cause=cause.id) == first
    with pytest.raises(NotFound):
        store.post(BUILDER, task, "unknown cause", cause="e-9999")
    other_task = board.create()
    with pytest.raises(InvalidInput):
        store.post(BUILDER, other_task, "wrong task", cause=cause.id)


def test_same_claim_cannot_close_task_or_claim_stale_task(board):
    store = board.store
    task, claim = board.start()
    with pytest.raises(NotAllowed):
        store.mark_done(BUILDER, task, merged=FIRST_COMMIT, cause="e-1")
    with pytest.raises(StalePass):
        store.mark_done(COORDINATOR, task, merged=FIRST_COMMIT, cause="e-1")
    board.clock.advance(600)
    with pytest.raises(InvalidTransition):
        store.claim(BUILDER, task, worktree=board.worktree)
    replacement = store.takeover(REPLACEMENT, task, board.replacement, from_claim=claim.id)
    assert replacement.lease_until == board.clock.now() + 600
    assert store.handoff(OWNER, task).state == "building"
    assert replacement.id != claim.id


def test_sample_log_end_to_end(board):
    store = board.store
    create = store.create_task(
        COORDINATOR, "#ctx-fix", "Clear old tool results", builder=BUILDER,
        reviewer=REVIEWER, owned_files=["context/clear.py", "tests/unit/context/test_clear.py"],
    )
    task = create.task_id
    expected = []

    def check(event, event_type, author, state, recipients):
        assert (event.type, event.author, event.state, set(event.recipients)) == (
            event_type, author, state, set(recipients),
        )
        assert len(event.recipients) == len(recipients)
        for name in (COORDINATOR, OWNER, BUILDER, REVIEWER, OBSERVER, REPLACEMENT):
            assert (event.id in _inbox_ids(store, name)) == (name in recipients)
        assert store.handoff(BUILDER, task).state == state
        expected.append(event)

    check(create, "task.create", COORDINATOR, "ready", [BUILDER, REVIEWER])
    claim = store.claim(BUILDER, task, worktree=board.worktree)
    assert claim.lease_until == board.clock.now() + 600
    check(_events(store, task)[-1], "claim", BUILDER, "building", [COORDINATOR, REVIEWER])
    assert store.ack(BUILDER, [create.id]) == 1
    check(store.post(BUILDER, task, "Red test written, fails as expected."), "post", BUILDER,
          "building", [COORDINATOR, REVIEWER])
    question = store.post(BUILDER, task, "@coordinator keep last 3 results: per tool or overall?")
    check(question, "post", BUILDER, "building", [COORDINATOR, REVIEWER])
    asked = store.decision_ask(
        COORDINATOR, task, "per tool or overall?", "overall", ["per tool", "overall"], cause=question.id,
    )
    check(asked, "decision.ask", COORDINATOR, "blocked_owner", [BUILDER, REVIEWER])
    assert store.claim_check(BUILDER, task, claim.id).lease_until is None
    assert store.ack(BUILDER, [asked.id]) == 1
    answer = store.decision_answer(COORDINATOR, asked.data["decision_id"], "overall")
    check(answer, "decision.answer", COORDINATOR, "building", [BUILDER, REVIEWER])
    assert store.claim_check(BUILDER, task, claim.id).lease_until == board.clock.now() + 600
    first_request = _review(store, task, claim, FIRST_COMMIT, answer.id)
    check(first_request, "review.request", BUILDER, "in_review", [COORDINATOR, REVIEWER])
    assert store.claim_check(BUILDER, task, claim.id).lease_until is None
    assert store.ack(BUILDER, [answer.id]) == 1
    finding = _verdict(store, task, first_request, body="P1 clear.py:88 cancel mid-clear leaves half a note")
    check(finding, "verdict", REVIEWER, "fixing", [COORDINATOR, BUILDER])
    assert finding.data["commit"] == FIRST_COMMIT
    assert store.claim_check(BUILDER, task, claim.id).lease_until == board.clock.now() + 600
    assert finding.id in _inbox_ids(store, BUILDER)
    request = _review(store, task, claim, SECOND_COMMIT, finding.id)
    check(request, "review.request", BUILDER, "in_review", [COORDINATOR, REVIEWER])
    assert store.handoff(BUILDER, task).current_verdict is None
    assert not store.handoff(BUILDER, task).open_findings
    assert _review(store, task, claim, SECOND_COMMIT, finding.id) == request
    assert store.ack(BUILDER, [finding.id]) == 1
    passed = _verdict(store, task, request, "pass", "")
    check(passed, "verdict", REVIEWER, "passed_review", [COORDINATOR, BUILDER])
    check(store.post(COORDINATOR, task, f"Passed review at {SECOND_COMMIT[:7]}. Merge gate (CI, diff) is mine; @owner PR #NNN when ready."),
          "post", COORDINATOR, "passed_review", [OWNER, BUILDER, REVIEWER])
    check(store.mark_done(COORDINATOR, task, merged=MERGED_COMMIT, cause=passed.id),
          "task.done", COORDINATOR, "done", [BUILDER, REVIEWER])
    assert _events(store, task) == expected
    assert [event.cause for event in expected] == [
        None, None, None, None, question.id, asked.id, answer.id, first_request.id,
        finding.id, request.id, None, passed.id,
    ]
    assert create.data["owned_files"] == ["context/clear.py", "tests/unit/context/test_clear.py"]


def test_inbox_expires_claim_without_another_task_access(board):
    store = board.store
    task, _ = board.start()
    assert store.ack(COORDINATOR, _inbox_ids(store, COORDINATOR)) == 1
    board.clock.advance(600)

    stale, = store.inbox(COORDINATOR)
    assert (stale.task_id, stale.type, stale.state) == (task, "state.stale", "stale")
    assert store.ack(COORDINATOR, [stale.id]) == 1
    assert store.inbox(COORDINATOR) == []


def test_expire_due_sweeps_bounded_batches_and_skips_paused_claims(board):
    store = board.store
    due = [board.start()[0] for _ in range(101)]
    fixing, fixing_claim = board.start()
    _verdict(store, fixing, _review(store, fixing, fixing_claim, FIRST_COMMIT))
    store.renew(BUILDER, fixing, fixing_claim.id)
    blocked, blocked_claim = board.start()
    board.question(blocked, blocked_claim)
    reviewing, review_claim = board.start()
    _review(store, reviewing, review_claim, FIRST_COMMIT)
    board.clock.advance(1)
    later, _ = board.start()
    board.clock.advance(599)

    assert store.expire_due(limit=1) == 1
    with sqlite3.connect(board.path) as db:
        assert db.execute("SELECT id FROM tasks WHERE state = 'stale'").fetchall() == [
            (int(due[0][1:]),),
        ]
    assert store.expire_due() == 50
    assert store.expire_due(limit=500) == 50
    assert store.expire_due() == 1
    assert store.expire_due() == 0
    assert store.handoff(OWNER, fixing).state == "stale"
    assert store.handoff(OWNER, blocked).state == "blocked_owner"
    assert store.handoff(OWNER, reviewing).state == "in_review"
    assert store.handoff(OWNER, later).state == "building"


def test_expire_due_uses_partial_lease_index_in_one_write_transaction(board):
    store = board.store
    board.start()
    board.start()
    board.clock.advance(600)
    with sqlite3.connect(board.path) as db:
        lease_indexes = {
            row[1]
            for row in db.execute("PRAGMA index_list('claims')")
            if row[4] and [column[2] for column in db.execute(f"PRAGMA index_info('{row[1]}')")]
            == ["lease_until"]
        }
        assert lease_indexes
        traced = []
        store._db.set_trace_callback(traced.append)
        try:
            assert store.expire_due() == 2
        finally:
            store._db.set_trace_callback(None)
        lookup, = [sql for sql in traced if "JOIN tasks" in sql and "lease_until <=" in sql]
        plan = db.execute("EXPLAIN QUERY PLAN " + lookup).fetchall()
    assert any(index in step[3] for step in plan for index in lease_indexes)
    assert traced.count("BEGIN IMMEDIATE") == traced.count("COMMIT") == 1


def test_busy_write_is_typed_and_can_retry(board):
    reader = Store(board.path, clock=board.clock, busy_timeout=0)
    try:
        with sqlite3.connect(board.path) as lock:
            next_thread = lock.execute("SELECT max(id)+1 FROM threads").fetchone()[0]
            lock.execute("BEGIN IMMEDIATE")
            with pytest.raises(BoardError) as error:
                reader.create_task(COORDINATOR, "#ctx-fix", "Busy", builder=BUILDER, reviewer=REVIEWER)
            assert error.value.code == "busy"
        created = reader.create_task(COORDINATOR, "#ctx-fix", "Retry", builder=BUILDER, reviewer=REVIEWER)
        assert created.task_id == f"T{next_thread}"
    finally:
        reader.close()


def test_busy_store_initialization_is_typed(board):
    with sqlite3.connect(board.path) as lock:
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(BoardError) as error:
            Store(board.path, clock=board.clock, busy_timeout=0)
        assert error.value.code == "busy"


def test_decision_retry_with_explicit_claim_replays_after_expiry_and_takeover(board):
    store = board.store
    task, claim = board.start()
    cause = store.post(BUILDER, task, "@coordinator pick")
    asked = store.decision_ask(
        COORDINATOR, task, "Choose", "A", ["A", "B"], cause=cause.id, claim_id=claim.id,
    )
    answer = store.decision_answer(COORDINATOR, asked.data["decision_id"], "A")
    board.clock.advance(600)
    for take_over in (False, True):
        if take_over:
            store.takeover(REPLACEMENT, task, board.replacement, from_claim=claim.id)
        assert store.decision_ask(
            COORDINATOR, task, "Choose", "A", ["A", "B"], cause=cause.id, claim_id=claim.id,
        ) == asked
        error_type = ClaimLost if take_over else InvalidTransition
        with pytest.raises(error_type):
            store.decision_ask(
                COORDINATOR, task, "New", "A", ["A", "B"], cause=answer.id, claim_id=claim.id,
            )
    assert _types(store, task).count("decision.ask") == 1


def test_review_request_rejects_six_digit_sha(board):
    task, claim = board.start()
    with pytest.raises(InvalidInput):
        _review(board.store, task, claim, "abcdef")
    assert _types(board.store, task) == ["task.create", "claim"]


def test_review_request_normalizes_sha_and_rejects_case_only_supersession(board):
    store = board.store
    task, claim = board.start()
    review = _review(store, task, claim, FIRST_COMMIT.upper())
    assert review.data["commit"] == FIRST_COMMIT
    assert store.handoff(OWNER, task).review_commit == FIRST_COMMIT
    with pytest.raises(InvalidInput):
        _review(store, task, claim, FIRST_COMMIT)
    assert _types(store, task).count("review.request") == 1


def test_verdict_normalizes_sha_for_new_verdicts_and_retries(board):
    store = board.store
    task, claim = board.start()
    review = _review(store, task, claim, "a" * 64)
    passed = store.verdict(REVIEWER, task, "A" * 64, "pass", "", cause=review.id)
    assert passed.data["commit"] == "a" * 64
    assert store.verdict(REVIEWER, task, "a" * 64, "pass", "", cause=review.id) == passed
    assert _types(store, task).count("verdict") == 1


def test_verdict_matches_preexisting_uppercase_review_sha(board):
    store = board.store
    task, claim = board.start()
    review = _review(store, task, claim, FIRST_COMMIT)
    with sqlite3.connect(board.path) as db:
        # The previous store could persist an uppercase value for a request.
        db.execute("UPDATE tasks SET review_commit = upper(review_commit)")
    passed = store.verdict(REVIEWER, task, FIRST_COMMIT, "pass", "", cause=review.id)
    assert passed.data["commit"] == FIRST_COMMIT


def test_claim_lost_event_names_replacement_explicitly(board):
    store = board.store
    task, old = board.start()
    board.clock.advance(600)
    store.takeover(REPLACEMENT, task, board.replacement, from_claim=old.id)
    lost = _events(store, task)[-2]
    assert lost.type == "claim.lost"
    assert lost.data == {
        "claim_id": old.id,
        "replacement_agent": REPLACEMENT,
        "replacement_worktree": str(board.replacement),
    }


def test_takeover_persists_real_path_from_symlink_and_parent_segment(board):
    store = board.store
    task, old = board.start()
    alias = board.path.parent / "worktree-alias"
    alias.symlink_to(board.replacement, target_is_directory=True)
    nested = board.replacement / "nested"
    nested.mkdir()
    board.clock.advance(600)
    claim = store.takeover(REPLACEMENT, task, alias / "nested" / "..", from_claim=old.id)
    assert claim.worktree == str(board.replacement)
    reader = Store(board.path, clock=board.clock)
    try:
        assert reader.handoff(OWNER, task).worktree == str(board.replacement)
        assert reader.claim_check(REPLACEMENT, task, claim.id).worktree == str(board.replacement)
        assert _events(reader, task)[-1].data["worktree"] == str(board.replacement)
        with pytest.raises(ClaimLost) as lost:
            reader.claim_check(BUILDER, task, old.id)
        assert lost.value.details["worktree"] == str(board.replacement)
    finally:
        reader.close()


def test_mention_lookup_uses_indexable_name_queries_and_honors_variable_limit(board):
    store = board.store
    task = board.create()
    traced = []
    limit = store._db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 10)
    store._db.set_trace_callback(traced.append)
    try:
        text = " ".join(f"@missing-{index}" for index in range(12))
        event = store.post(COORDINATOR, task, f"{text} @{OBSERVER} @{OBSERVER}")
    finally:
        store._db.set_trace_callback(None)
        store._db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, limit)
    assert event.recipients == tuple(sorted((BUILDER, REVIEWER, OBSERVER)))
    lookups = [sql for sql in traced if sql.startswith("SELECT name FROM agents")]
    assert len(lookups) == 2 and all("WHERE name IN (" in sql for sql in lookups)


def test_findings_grace_expires_at_thirty_minutes_and_replay_does_not_extend_it(board):
    store = board.store
    task, claim = board.start()
    request = _review(store, task, claim, FIRST_COMMIT)
    board.clock.advance(1000)
    finding = _verdict(store, task, request)
    board.clock.advance(660)
    assert store.handoff(OWNER, task).state == "fixing"
    assert _verdict(store, task, request) == finding
    board.clock.advance(1139)
    assert store.handoff(OWNER, task).state == "fixing"
    board.clock.advance(1)
    assert store.handoff(OWNER, task).state == "stale"
    assert _types(store, task).count("state.stale") == 1


@pytest.mark.parametrize("activity", ["renew", "post", "handoff"])
def test_builder_activity_during_findings_grace_restores_ten_minute_lease(board, activity):
    store = board.store
    task, claim = board.start()
    _verdict(store, task, _review(store, task, claim, FIRST_COMMIT))
    board.clock.advance(660)
    if activity == "renew":
        assert store.renew(BUILDER, task, claim.id).lease_until == board.clock.now() + 600
    elif activity == "post":
        store.post(BUILDER, task, "Fixing", claim_id=claim.id)
    else:
        store.handoff(BUILDER, task, claim_id=claim.id)
    board.clock.advance(599)
    assert store.handoff(OWNER, task).state == "fixing"
    board.clock.advance(1)
    assert store.handoff(OWNER, task).state == "stale"


def test_pass_keeps_lease_paused_beyond_findings_grace(board):
    store = board.store
    task, claim = board.start()
    _verdict(store, task, _review(store, task, claim, FIRST_COMMIT), result="pass")
    board.clock.advance(1801)
    assert store.handoff(OWNER, task).state == "passed_review"
    assert store.claim_status(BUILDER, task, claim.id).lease_until is None
