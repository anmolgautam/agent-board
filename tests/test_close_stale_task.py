"""Closing a task whose work was merged while its builder's claim went stale, against a real Git repository."""

from contextlib import closing

import pytest

from agent_board import api, cli_errors
from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import FINDINGS_GRACE_SECONDS, LEASE_SECONDS, Store
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR, REVIEWER, add_worktree, init_committed_git, init_git
from test_task_merged import _commit, _git, _merge_into_main

CHANNEL = "build"
LATE = max(LEASE_SECONDS, FINDINGS_GRACE_SECONDS) + 1


class Bench:
    """One claimed task on an attached repository, with a reviewer from another tool in the channel."""

    def __init__(self, store, root, checkout):
        self.store, self.root = store, root
        self.base = _git(root, "rev-parse", "HEAD")
        self.head = _commit(root, "reviewed", self.base)
        self.task = store.create_task(COORDINATOR, CHANNEL, "Ship a change", builder=BUILDER, reviewer=REVIEWER,
                                      owned_files=["src/x.py"]).task_id
        self.claim = store.claim(BUILDER, self.task, worktree=checkout)

    def review(self, commit, result="pass"):
        request = self.store.review_request(BUILDER, self.task, self.claim.id, commit)
        return self.store.verdict(REVIEWER, self.task, commit, result, "Read it", cause=request.id)

    def withdrawn(self, commit):
        request = self.store.review_request(BUILDER, self.task, self.claim.id, commit)
        api.dispatch(self.store, self.store._agent(BUILDER), "POST", f"/tasks/{self.task}/review/withdraw",
                     {"cause": request.id, "reason": "Taken back"})

    def go_stale(self):
        self.store._clock.advance(LATE)
        self.store.expire_due()
        assert self.state() == "stale"

    def state(self):
        return self.store.handoff(COORDINATOR, self.task).state

    def ask(self, commit):
        cause = self.store.post(COORDINATOR, self.task, "It is merged already").id
        return self.store.decision_ask(COORDINATOR, self.task, f"Sign off on commit {commit}?", "yes", ["yes", "no"], cause=cause)

    def signed(self, commit, answer="yes"):
        return self.store.decision_answer(COORDINATOR, self.ask(commit).data["decision_id"], answer)

    def done(self, commit, cause):
        return self.store.mark_done(COORDINATOR, self.task, merged=commit, cause=cause)

    def squash(self):
        squashed = _commit(self.root, "squash", self.base)
        _git(self.root, "update-ref", "refs/heads/main", squashed)
        return squashed


@pytest.fixture
def bench(tmp_path):
    root = tmp_path / "repo"
    init_committed_git(root)
    _git(root, "branch", "-M", "main")
    repository = Repository.inspect(root)
    checkout = add_worktree(root, tmp_path / "builder")
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        store.join(COORDINATOR, "claude", channels=[CHANNEL], repository=repository)
        store.join(BUILDER, "codex", channels=[CHANNEL], team="claude", repository=repository)
        store.join(REVIEWER, "claude", channels=[CHANNEL], team="claude", repository=repository)
        store.lead_take(COORDINATOR, CHANNEL)
        yield Bench(store, root, checkout)


def _refused(call, *args, **values):
    with pytest.raises(BoardError) as refused:
        call(*args, **values)
    return refused.value


def _why(call, *args, **values):
    return _refused(call, *args, **values).details.get("why")


def test_the_owners_sign_off_closes_a_merged_stale_task(bench):
    store = bench.store
    merged = _merge_into_main(bench.root, bench.head)
    bench.go_stale()
    ask = bench.ask(merged)
    assert ask.state == bench.state() == "stale"
    answer = store.decision_answer(COORDINATOR, ask.data["decision_id"], "yes")
    assert answer.state == bench.state() == "stale"
    closed = bench.done(merged, answer.id)
    assert (closed.type, closed.state, closed.data["close_basis"], closed.data["merged_commit"]) == (
        "task.done", "done", "owner_signoff", merged)
    assert bench.done(merged, answer.id) == closed
    for name in (COORDINATOR, BUILDER, REVIEWER):
        assert store.pending_actions(name) == []
    assert not store._db.execute("SELECT 1 FROM pickups WHERE closed_at IS NULL").fetchone()
    assert store.create_task(COORDINATOR, CHANNEL, "Use the freed file", owned_files=["src/x.py"]).task_id != bench.task


def test_a_sign_off_given_before_the_claim_ran_out_still_closes_the_merged_task(bench):
    merged = _merge_into_main(bench.root, bench.head)
    answer = bench.signed(merged)
    bench.store.join("independent", "claude", channels=[CHANNEL], repository=Repository.inspect(bench.root))
    assert _why(bench.done, merged, answer.id) == "independent_reviewer_available"
    bench.store._clock.advance(LATE)  # Nothing has recorded the lapse yet.
    bench.store.join("another", "claude", channels=[CHANNEL], repository=Repository.inspect(bench.root))
    assert bench.done(merged, answer.id).data["close_basis"] == "owner_signoff"


def test_a_sign_off_does_not_close_a_stale_task_before_the_merge(bench):
    bench.go_stale()
    answer = bench.signed(bench.head)
    assert _refused(bench.done, bench.head, answer.id).code == "wrong_branch"
    assert bench.state() == "stale"


@pytest.mark.parametrize("answer", ["no", "yes, if the tests pass"])
def test_only_a_plain_yes_closes_a_stale_task(bench, answer):
    merged = _merge_into_main(bench.root, bench.head)
    bench.go_stale()
    assert _why(bench.done, merged, bench.signed(merged, answer).id) == "signoff_not_yes"


def test_other_owner_questions_still_need_a_live_claim(bench):
    bench.go_stale()
    cause = bench.store.post(COORDINATOR, bench.task, "What now").id
    refused = _refused(bench.store.decision_ask, COORDINATOR, bench.task, "Drop it?", "yes", ["yes", "no"], cause=cause)
    assert refused.code == "invalid_transition"


def test_an_answer_after_a_recovery_leaves_the_recovered_claim_alone(bench):
    bench.go_stale()
    ask = bench.ask(bench.head)
    bench.store._db.execute("UPDATE tasks SET state='building', resume_state=NULL WHERE id=?", (int(bench.task[1:]),))
    bench.store._db.execute("UPDATE claims SET lease_until=? WHERE superseded=0", (bench.store._clock.now() + 500,))
    before = bench.store.claim_status(BUILDER, bench.task, bench.claim.id).lease_until
    assert bench.store.decision_answer(COORDINATOR, ask.data["decision_id"], "yes").state == "building"
    assert bench.store.claim_status(BUILDER, bench.task, bench.claim.id).lease_until == before


def test_an_independent_reviewer_still_blocks_a_stale_sign_off_without_a_repository(tmp_path):
    checkout = tmp_path / "builder"
    init_git(checkout)
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        for name in (COORDINATOR, BUILDER):
            store.join(name, "codex", channels=[CHANNEL])
        store.lead_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Ship", builder=BUILDER).task_id
        store.claim(BUILDER, task, worktree=checkout)
        store._clock.advance(LATE)
        store.join("independent", "claude", channels=[CHANNEL])
        cause = store.post(COORDINATOR, task, "Merged").id
        ask = store.decision_ask(COORDINATOR, task, f"Sign off on commit {'ab' * 20}?", "yes", ["yes", "no"], cause=cause)
        answer = store.decision_answer(COORDINATOR, ask.data["decision_id"], "yes")
        assert _why(store.mark_done, COORDINATOR, task, merged="ab" * 20, cause=answer.id) == "independent_reviewer_available"


def test_a_pass_that_covers_the_merge_closes_a_stale_task(bench):
    passed = bench.review(bench.head)
    bench.withdrawn(_commit(bench.root, "later", bench.head))
    merged = _merge_into_main(bench.root, bench.head)
    bench.go_stale()
    closed = bench.done(merged, passed.id)
    assert (closed.state, closed.cause, closed.data["close_basis"]) == ("done", passed.id, "merge_verified")
    assert bench.done(merged, passed.id) == closed
    assert bench.store.pending_actions(BUILDER) == bench.store.pending_actions(COORDINATOR) == []


@pytest.mark.parametrize("case", ["findings_since", "unreviewed_in_merge", "squash", "never_reviewed"])
def test_a_pass_that_does_not_cover_the_merge_needs_the_owner(bench, case):
    if case == "never_reviewed":
        passed = bench.store.post(BUILDER, bench.task, "Merged it")
    else:
        passed = bench.review(bench.head)
    later = _commit(bench.root, "later", bench.head)
    if case == "findings_since":
        bench.review(later, "findings")
    elif case != "never_reviewed":
        bench.withdrawn(later)
    merged = bench.squash() if case == "squash" else _merge_into_main(
        bench.root, later if case == "unreviewed_in_merge" else bench.head)
    bench.go_stale()
    refused = _refused(bench.done, merged, passed.id)
    assert (refused.code, refused.details["why"]) == ("invalid_transition", "stale_needs_signoff")
    line = cli_errors.fix_line(refused, None)
    assert "Sign off on commit SHA?" in line and "board task done T --merged SHA --cause e-N" in line
    assert bench.state() == "stale"
    assert bench.done(merged, bench.signed(merged).id).data["close_basis"] == "owner_signoff"


def test_merged_on_a_stale_task_names_the_command_that_closes_it(bench):
    merged = _merge_into_main(bench.root, bench.head)
    bench.go_stale()
    refused = _refused(bench.store.mark_merged, COORDINATOR, bench.task, merge_sha=merged)
    assert (refused.code, refused.details["why"]) == ("invalid_transition", "stale_merged")
    assert "board task done T --merged SHA --cause e-N" in cli_errors.fix_line(refused, None)


def test_merged_on_a_squash_says_so_and_done_then_closes_it(bench):
    passed = bench.review(bench.head)
    squashed = bench.squash()
    refused = _refused(bench.store.mark_merged, COORDINATOR, bench.task, merge_sha=squashed)
    assert (refused.code, refused.details["why"]) == ("invalid_input", "reviewed_not_in_merge")
    line = cli_errors.fix_line(refused, None)
    assert "squash" in line and "board task done T --merged SHA --cause e-N" in line
    assert bench.done(squashed, passed.id).state == "done"
