"""Owner sign-off uses a decision on one task and one exact commit."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from threading import Event

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError, InvalidTransition, NotAllowed, WrongBranch
from agent_board.store import Store
from agent_board.store_repo import Repository
from agent_board.store_threads import AllBoards
from agent_board.web_api.tasks import read_task_detail
from conftest import BUILDER, COORDINATOR, add_worktree, init_committed_git, init_git
from test_task_merged import _commit, _git
from test_server_presence import presence_board as presence_board
from waits import MUST_HAPPEN


CHANNEL = "build"
SHA = "ab" * 20


@pytest.fixture
def one_tool(tmp_path):
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        for name in (COORDINATOR, BUILDER):
            store.join(name, "codex", channels=[CHANNEL])
        store.lead_take(COORDINATOR, CHANNEL)
        yield store


def _task(store):
    return store.create_task(COORDINATOR, CHANNEL, "Ship the change", builder=BUILDER).task_id


def _claimed(store, checkout):
    task = _task(store)
    store.claim(BUILDER, task, worktree=checkout)
    return task


def _local_claim(store, tmp_path):
    checkout = tmp_path / "builder"
    init_git(checkout)
    return _claimed(store, checkout)


def _decision(store, task, *, commit=SHA, answer="yes", question=None):
    event = store.post(BUILDER, task, "Ready for an owner decision")
    ask = store.decision_ask(
        COORDINATOR, task, question or f"Sign off on commit {commit}?", "yes", ["yes", "no"], cause=event.id,
    )
    return ask, store.decision_answer(COORDINATOR, ask.data["decision_id"], answer)


def test_relayed_yes_closes_exact_commit_without_a_verdict(one_tool, tmp_path):
    store = one_tool
    task = _task(store)
    checkout = tmp_path / "builder"
    init_git(checkout)
    store.claim(BUILDER, task, worktree=checkout)
    ask, answer = _decision(store, task, commit=SHA.upper(), answer=" Yes ")
    assert ask.data["signoff_commit"] == SHA
    # The lead who records the owner's answer may be replaced before close.
    store.join("next-lead", "codex", channels=[CHANNEL])
    observed = store.lead_take(COORDINATOR, CHANNEL)
    store.lead_take("next-lead", CHANNEL, replace=True, expect=f"{COORDINATOR}:{observed.generation}")
    closed = store.mark_done("next-lead", task, merged=SHA, cause=answer.id)
    assert (closed.type, closed.state, closed.cause) == ("task.done", "done", answer.id)
    assert closed.author == "next-lead"
    assert closed.data["merged_commit"] == SHA
    card = store.handoff(BUILDER, task)
    detail = read_task_detail(store._db, AllBoards(), task, now=100)
    assert closed.data["close_basis"] == card.close_basis == detail.close_basis == "owner_signoff"
    assert card.signoff_recorded_by == detail.signoff_recorded_by == COORDINATOR
    assert card.current_verdict is card.review_request_id is detail.current_verdict is None
    store.join("independent", "claude", channels=[CHANNEL])
    assert store.mark_done("next-lead", task, merged=SHA, cause=answer.id) == closed
    assert not [e for e in store.read_thread(COORDINATOR, task) if e.type == "verdict"]


@pytest.mark.parametrize(("case", "reason"), [
    ("no", "signoff_not_yes"), ("conditional", "signoff_not_yes"), ("other_task", "cause_other_task"),
    ("wrong_commit", "signoff_commit_mismatch"), ("prefix", "commit_full_id_required"),
    ("unrelated_question", "signoff_commit_mismatch"), ("non_owner", "signoff_not_owner"),
])
def test_declines_invalid_signoff_without_changing_task(one_tool, case, reason):
    store = one_tool
    task = _task(store)
    question = f"Revert commit {SHA}?" if case == "unrelated_question" else None
    _, answer = _decision(store, _task(store) if case == "other_task" else task,
                          question=question, answer={"no": "no", "conditional": "yes if fixed"}.get(case, "yes"))
    if case == "non_owner":
        # The relay command can only produce an owner source. Exercise an old or malformed event.
        with store._write():
            store._db.execute("UPDATE events SET data=json_set(data, '$.source', ?) WHERE id=?", (BUILDER, int(answer.id[2:])))
    merged = {"wrong_commit": "cd" * 20, "prefix": SHA[:12]}.get(case, SHA)
    before = store.read_thread(COORDINATOR, task)
    with pytest.raises(BoardError) as refused:
        store.mark_done(COORDINATOR, task, merged=merged, cause=answer.id)
    assert refused.value.details.get("why") == reason
    assert store.read_thread(COORDINATOR, task) == before
    assert store.handoff(COORDINATOR, task).state == "ready"


def test_available_independent_reviewer_keeps_review_required(one_tool, tmp_path):
    task = _local_claim(one_tool, tmp_path)
    _, answer = _decision(one_tool, task)
    one_tool.join("independent", "claude", channels=[CHANNEL])
    with pytest.raises(NotAllowed) as refused:
        one_tool.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert refused.value.details == {"why": "independent_reviewer_available", "reviewer": "independent"}


def test_newer_signoff_decision_supersedes_earlier_yes(one_tool):
    task = _task(one_tool)
    _, answer = _decision(one_tool, task)
    _decision(one_tool, task, answer="no")
    with pytest.raises(BoardError) as refused:
        one_tool.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert refused.value.details.get("why") == "signoff_superseded"


def test_signoff_cannot_close_an_already_closed_task(one_tool):
    task = _task(one_tool)
    _, answer = _decision(one_tool, task)
    one_tool.close_unmerged(COORDINATOR, task, "Change withdrawn")
    with pytest.raises(InvalidTransition):
        one_tool.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert one_tool.handoff(COORDINATOR, task).close_basis == "closed_unmerged"


def test_signoff_checks_integration_branch_in_attached_repository(tmp_path):
    root = tmp_path / "repo"
    init_committed_git(root)
    _git(root, "branch", "-M", "main")
    commit = _commit(root, "candidate", _git(root, "rev-parse", "HEAD"))
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        for name in (COORDINATOR, BUILDER):
            store.join(name, "codex", channels=[CHANNEL], repository=Repository.inspect(root))
        store.lead_take(COORDINATOR, CHANNEL)
        task = _claimed(store, add_worktree(root, tmp_path / "builder"))
        _, missing = _decision(store, task)
        with pytest.raises(BoardError) as refused:
            store.mark_done(COORDINATOR, task, merged=SHA, cause=missing.id)
        assert refused.value.details.get("why") == "signoff_commit_unavailable"
        _, answer = _decision(store, task, commit=commit)
        with pytest.raises(WrongBranch):
            store.mark_done(COORDINATOR, task, merged=commit, cause=answer.id)
        _git(root, "update-ref", "refs/heads/main", commit)
        assert store.mark_done(COORDINATOR, task, merged=commit, cause=answer.id).data["close_basis"] == "owner_signoff"


def test_agents_own_yes_cannot_stand_in_for_owner(one_tool):
    store = one_tool
    task = _task(store)
    ask = store.ask(COORDINATOR, task, BUILDER, f"Sign off on commit {SHA}?")
    answer = store.answer(BUILDER, ask.data["question_id"], "yes")
    with pytest.raises(NotAllowed) as refused:
        store.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert refused.value.details.get("why") == "signoff_not_owner"


def test_sha1_length_prefix_cannot_sign_a_sha256_commit(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--object-format=sha256", "-b", "main")
    _git(root, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
         "commit", "--allow-empty", "--no-gpg-sign", "-m", "Change")
    actual = _git(root, "rev-parse", "HEAD")
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        for name in (COORDINATOR, BUILDER):
            store.join(name, "codex", channels=[CHANNEL], repository=Repository.inspect(root))
        store.lead_take(COORDINATOR, CHANNEL)
        task = _claimed(store, add_worktree(root, tmp_path / "builder"))
        _, answer = _decision(store, task, commit=actual[:40])
        with pytest.raises(BoardError) as refused:
            store.mark_done(COORDINATOR, task, merged=actual[:40], cause=answer.id)
        assert refused.value.details.get("why") == "signoff_commit_unavailable"
        _, answer = _decision(store, task, commit=actual)
        assert store.mark_done(COORDINATOR, task, merged=actual, cause=answer.id).data["merged_commit"] == actual


def test_mismatched_decision_reference_cannot_authorize_a_close(one_tool):
    store = one_tool
    task = _task(store)
    _, answer = _decision(store, task)
    with store._write():
        store._db.execute("UPDATE events SET data=json_set(data,'$.decision_id','D-999') WHERE id=?", (int(answer.id[2:]),))
    with pytest.raises(NotAllowed) as refused:
        store.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert refused.value.details.get("why") == "signoff_not_owner"


def test_never_claimed_task_refuses_owner_signoff(one_tool):
    task = _task(one_tool)
    _, answer = _decision(one_tool, task)
    with pytest.raises(InvalidTransition) as refused:
        one_tool.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id)
    assert refused.value.details == {"why": "signoff_never_claimed"}
    assert one_tool.handoff(BUILDER, task).state == "ready"


@pytest.mark.parametrize("presence", ["quiet", "waiting", "seen", "archived"])
def test_reviewer_presence_matches_who(one_tool, tmp_path, presence):
    from agent_board.api import dispatch
    from agent_board.board_policy import BoardPolicyContext, resolve_board_policy
    from agent_board.presence import SeenObservation, WaitTicket
    from agent_board.store_presence import PresenceActivity

    store = one_tool
    name = "independent"
    parent = store.join("desk", "codex", channels=[CHANNEL]) if presence == "archived" else None
    reviewer = store.join(name, "claude", channels=[CHANNEL], parent=parent)
    policy = resolve_board_policy(BoardPolicyContext())
    store._clock.advance(max(policy.quiet_after_seconds, policy.helper_archive_after_seconds) + 1)
    now = store._clock.now()
    seen = {name: SeenObservation(name, reviewer.handle, now, None, 1)} if presence == "seen" else {}
    waits = {name: WaitTicket(reviewer.handle, now)} if presence in {"waiting", "archived"} else {}
    activity = PresenceActivity(seen, waits, {}, now)
    task = _local_claim(store, tmp_path)
    _, answer = _decision(store, task)
    listed = {agent.name: agent.status for agent in store.who(COORDINATOR, CHANNEL, activity=activity).agents}
    assert listed.get(name) == {"quiet": "quiet", "waiting": "waiting", "seen": "active", "archived": None}[presence]
    def close():
        return dispatch(store, store._agent(COORDINATOR), "POST", f"/tasks/{task}/done",
                        {"merged": SHA, "cause": answer.id}, presence=lambda: activity)

    if presence in {"waiting", "seen"}:
        with pytest.raises(NotAllowed) as refused:
            close()
        assert refused.value.details == {"why": "independent_reviewer_available", "reviewer": name}
    else:
        assert close()["state"] == "done"


def test_newer_decision_during_git_verification_fences_signoff(tmp_path, monkeypatch):
    from agent_board import store_pr

    root = tmp_path / "repo"
    init_committed_git(root)
    _git(root, "branch", "-M", "main")
    commit = _git(root, "rev-parse", "HEAD")
    path = tmp_path / "board.sqlite"
    with closing(Store(path, clock=FakeClock(100))) as store, closing(Store(path, clock=FakeClock(100))) as other:
        for name in (COORDINATOR, BUILDER):
            store.join(name, "codex", channels=[CHANNEL], repository=Repository.inspect(root))
        store.lead_take(COORDINATOR, CHANNEL)
        task = _claimed(store, add_worktree(root, tmp_path / "builder"))
        _, answer = _decision(store, task, commit=commit)
        verify = store_pr._verify_integrated

        def supersede(*args):
            resolved = verify(*args)
            _decision(other, task, commit=commit, answer="no")
            return resolved

        monkeypatch.setattr(store_pr, "_verify_integrated", supersede)
        with pytest.raises(InvalidTransition) as refused:
            store.mark_done(COORDINATOR, task, merged=commit, cause=answer.id)
        assert refused.value.details == {"why": "signoff_superseded"}
        assert store.handoff(COORDINATOR, task).state == "building"


def test_quiet_member_does_not_block_done_without_in_memory_activity(one_tool, tmp_path):
    from agent_board.board_policy import BoardPolicyContext, resolve_board_policy

    store = one_tool
    store.join("occasional", "claude", channels=[CHANNEL])
    store._clock.advance(resolve_board_policy(BoardPolicyContext()).quiet_after_seconds + 1)
    task = _local_claim(store, tmp_path)
    _, answer = _decision(store, task)
    assert store.mark_done(COORDINATOR, task, merged=SHA, cause=answer.id).state == "done"


@pytest.mark.parametrize("source", ["wait", "seen", "caller"])
def test_unix_done_checks_live_presence(presence_board, tmp_path, monkeypatch, source):
    from agent_board.board_policy import BoardPolicyContext, resolve_board_policy
    from agent_board.client import Client

    board, store, clock, _ = presence_board
    lead_kind = "claude" if source == "caller" else "codex"
    lead = store.join(COORDINATOR, lead_kind, channels=[CHANNEL])
    store.join(BUILDER, "codex", channels=[CHANNEL], team=lead_kind)
    store.lead_take(COORDINATOR, CHANNEL)
    reviewer = lead if source == "caller" else store.join("independent", "claude", channels=[CHANNEL])
    client = Client(board.unix.server_address, reviewer)
    with ExitStack() as cleanup:
        if source == "wait":
            parked = Event()
            wait = board._changed.wait

            def signal_parked(timeout):
                parked.set()
                return wait(timeout)

            monkeypatch.setattr(board._changed, "wait", signal_parked)
            pool = cleanup.enter_context(ThreadPoolExecutor(max_workers=1))
            pending = pool.submit(client.request, "GET", "/wait?timeout=15&type=pr.opened")
            cleanup.callback(board.retire_window, reviewer)
            assert parked.wait(MUST_HAPPEN) and not pending.done()
        clock.advance(resolve_board_policy(BoardPolicyContext()).quiet_after_seconds + 1)
        if source == "seen":
            client.request("GET", f"/who?channel={CHANNEL}")
        task = _local_claim(store, tmp_path)
        _, answer = _decision(store, task)
        # No candidate qualifies from the durable snapshot alone.
        assert all(agent.status == "quiet" for agent in store.who(COORDINATOR, CHANNEL).agents)
        with pytest.raises(NotAllowed) as refused:
            Client(board.unix.server_address, lead).request("POST", f"/tasks/{task}/done", cause=answer.id, merged=SHA)
        assert refused.value.details == {"why": "independent_reviewer_available", "reviewer": reviewer.name}
        assert store.handoff(BUILDER, task).state == "building"
