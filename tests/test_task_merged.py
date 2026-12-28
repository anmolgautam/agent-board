"""Verified task closure against a real, disposable Git checkout."""

from contextlib import closing
import json
import multiprocessing
import subprocess
import sys
from time import monotonic

import pytest

from agent_board import cli
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, BranchRequired, FilesOverlap, InvalidInput, NotAllowed, WrongBranch, WrongRepo
from agent_board.store import Store
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR, REVIEWER, add_worktree, init_committed_git
from helpers_server import CHANNEL, http_board
from waits import MUST_HAPPEN


OWNED = "context/clear.py"
GUEST = "guest-reviewer"


def _git(repo, *args, input=None):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, input=input, timeout=10).strip()


def _commit(repo, message, *parents):
    return _git(
        repo, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
        "commit-tree", _git(repo, "rev-parse", "HEAD^{tree}"), *[part for parent in parents for part in ("-p", parent)],
        "-m", message,
    )


def _merge_into_main(repo, head):
    _git(repo, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
         "merge", "--no-ff", "--no-gpg-sign", "--no-edit", head)
    return _git(repo, "rev-parse", "refs/heads/main")


def _pass(store, task, claim, head):
    request = store.review_request(BUILDER, task, claim.id, head)
    return store.verdict(REVIEWER, task, head, "pass", "Reviewed", cause=request.id)


@pytest.fixture
def reviewed_repo(tmp_path):
    root = tmp_path / "repo"
    init_committed_git(root)
    _git(root, "branch", "-M", "main")
    repo = Repository.inspect(root)
    path = tmp_path / "board.sqlite"
    checkout = add_worktree(root, tmp_path / "builder")
    base = _git(root, "rev-parse", "HEAD")
    head = _commit(root, "reviewed", base)
    with closing(Store(path, clock=FakeClock(100))) as store:
        store.join(COORDINATOR, "claude", channels=[CHANNEL], repository=repo)
        store.join(BUILDER, "codex", channels=[CHANNEL], team="claude", repository=repo)
        store.join(REVIEWER, "claude", channels=[CHANNEL], team="claude", repository=repo)
        store.join(GUEST, "claude", channels=[CHANNEL], repository=repo)
        store.lead_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Ship a change", builder=BUILDER, reviewer=REVIEWER, owned_files=[OWNED]).task_id
        claim = store.claim(BUILDER, task, worktree=checkout)
        passed = _pass(store, task, claim, head)
        yield store, path, root, base, head, task, claim, passed


def _reserve(store):
    return store.create_task(COORDINATOR, CHANNEL, "Use the freed file", owned_files=[OWNED])


def test_merge_commit_closes_task_and_releases_files_immediately(reviewed_repo, monkeypatch, tmp_path):
    store, _, repo, _, head, task, _, passed = reviewed_repo
    merged = _merge_into_main(repo, head)
    with pytest.raises(FilesOverlap):
        _reserve(store)

    monkeypatch.chdir(tmp_path)
    event = store.mark_merged(COORDINATOR, task, merge_sha=merged.upper())
    assert (event.type, event.state, event.author, event.cause) == ("task.done", "done", COORDINATOR, passed.id)
    assert event.data["merged_commit"] == merged
    assert event in store.inbox(BUILDER)
    assert store.handoff(BUILDER, task).state == "done"
    assert store.mark_merged(COORDINATOR, task, merge_sha=merged) == event
    assert store.mark_done(COORDINATOR, task, merged=merged, cause=passed.id) == event
    assert _reserve(store).task_id != task


@pytest.mark.parametrize("candidate", ["reviewed_head", "feature_descendant"])
def test_merge_requires_commit_reachable_from_integration_branch(reviewed_repo, candidate):
    store, _, repo, _, head, task, _, _ = reviewed_repo
    supplied = _commit(repo, "feature descendant", head) if candidate == "feature_descendant" else head
    _git(repo, "update-ref", "refs/heads/topic", supplied)

    with pytest.raises(WrongBranch, match="reachable from the integration branch"):
        store.mark_merged(COORDINATOR, task, merge_sha=supplied)
    assert store.handoff(BUILDER, task).state == "passed_review"
    with pytest.raises(FilesOverlap):
        _reserve(store)


@pytest.mark.parametrize("lookalike_ref", [False, True], ids=["missing", "lookalike"])
def test_merge_refuses_when_no_integration_branch_resolves(reviewed_repo, lookalike_ref):
    store, _, repo, _, head, task, _, _ = reviewed_repo
    merged = _merge_into_main(repo, head)
    _git(repo, "branch", "-M", "topic")
    if lookalike_ref:
        _git(repo, "update-ref", "refs/heads/refs/heads/main", merged)

    with pytest.raises(BranchRequired, match="Cannot resolve an integration branch"):
        store.mark_merged(COORDINATOR, task, merge_sha=merged)
    assert store.handoff(BUILDER, task).state == "passed_review"


def test_origin_head_takes_precedence_over_local_main(reviewed_repo):
    store, _, repo, base, head, task, _, _ = reviewed_repo
    merged = _merge_into_main(repo, head)
    _git(repo, "update-ref", "refs/remotes/origin/trunk", base)
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")

    with pytest.raises(WrongBranch, match="reachable from the integration branch"):
        store.mark_merged(COORDINATOR, task, merge_sha=merged)

    _git(repo, "update-ref", "refs/remotes/origin/trunk", merged)
    _git(repo, "branch", "-M", "topic")
    assert store.mark_merged(COORDINATOR, task, merge_sha=merged).state == "done"


@pytest.mark.parametrize("fallback", ["main", "master"])
def test_merge_falls_back_to_local_integration_branch(reviewed_repo, fallback):
    store, _, repo, _, head, task, _, _ = reviewed_repo
    merged = _merge_into_main(repo, head)
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/missing")
    if fallback == "master":
        _git(repo, "branch", "-M", "master")

    assert store.mark_merged(COORDINATOR, task, merge_sha=merged).state == "done"


@pytest.mark.parametrize("manual_first", [True, False], ids=["manual-first", "verified-first"])
def test_manual_and_verified_merge_repeat_across_spellings(reviewed_repo, manual_first):
    store, _, repo, _, head, task, _, passed = reviewed_repo
    merged = _merge_into_main(repo, head)
    uppercase = merged.upper()
    if manual_first:
        first = store.mark_done(COORDINATOR, task, merged=uppercase, cause=passed.id)
        replay = store.mark_merged(COORDINATOR, task, merge_sha=merged)
    else:
        first = store.mark_merged(COORDINATOR, task, merge_sha=merged)
        replay = store.mark_done(COORDINATOR, task, merged=uppercase, cause=passed.id)

    assert replay == first
    basis = "lead_recorded" if manual_first else "merge_verified"
    assert first.data["close_basis"] == store.handoff(BUILDER, task).close_basis == basis
    assert first.data["merged_commit"] == merged
    assert [event for event in store.read_thread(BUILDER, task) if event.type == "task.done"] == [first]


@pytest.mark.parametrize("source", ["sibling", "other_repo", "replace_ref", "hex_ref", "tree", "tag"])
def test_merge_fails_without_local_commit_ancestry(reviewed_repo, tmp_path, source):
    store, _, repo, base, head, task, _, _ = reviewed_repo
    sibling = _commit(repo, "sibling", base)
    supplied = sibling
    if source == "other_repo":
        other = tmp_path / "other"
        init_committed_git(other)
        _git(other, "fetch", str(repo), head)
        supplied = _commit(other, "other merge", head)
    elif source == "replace_ref":
        _git(repo, "replace", sibling, _commit(repo, "replacement", head))
    elif source == "hex_ref":
        supplied = "deadbeef" + "0" * 32
        _git(repo, "update-ref", f"refs/heads/{supplied}", head)
    elif source == "tree":
        supplied = _git(repo, "rev-parse", "HEAD^{tree}")
    elif source == "tag":
        _git(repo, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
             "tag", "-a", "-m", "review tag", "review-tag", head)
        supplied = _git(repo, "rev-parse", "review-tag")

    with pytest.raises(InvalidInput) as refusal:
        store.mark_merged(COORDINATOR, task, merge_sha=supplied)
    if source in {"sibling", "replace_ref"}:
        assert str(refusal.value) == "Cannot verify merge ancestry in the attached repository"
    else:
        assert refusal.value.details.get("why") == "commit_unavailable"
    assert supplied not in str(refusal.value)
    assert store.handoff(BUILDER, task).state == "passed_review"
    with pytest.raises(FilesOverlap):
        _reserve(store)


def test_verified_merge_requires_a_bound_repo_but_legacy_done_still_works(board):
    task, claim = board.start()
    reviewed, merged = "ab" * 20, "cd" * 20
    passed = _pass(board.store, task, claim, reviewed)
    with pytest.raises(WrongRepo):
        board.store.mark_merged(COORDINATOR, task, merge_sha=merged)
    assert board.store.mark_done(COORDINATOR, task, merged=merged, cause=passed.id).state == "done"


def test_only_host_lead_may_record_merge(reviewed_repo, monkeypatch):
    store, _, repo, _, head, task, _, passed = reviewed_repo

    def unexpected_git(*args, **kwargs):
        pytest.fail("a refused merge must not run Git")

    with monkeypatch.context() as patch:
        patch.setattr("agent_board.store_repo.git", unexpected_git)
        for actor in (GUEST, BUILDER, REVIEWER):
            with pytest.raises(NotAllowed):
                store.mark_merged(actor, task, merge_sha=head)
            with pytest.raises(NotAllowed):
                store.mark_done(actor, task, merged=head, cause=passed.id)

    merged = _merge_into_main(repo, head)
    assert store.mark_merged(COORDINATOR, task, merge_sha=merged).state == "done"


def test_task_merged_cli_uses_bound_repo(http_board, monkeypatch, capsys, tmp_path):
    task, claim = http_board.start()
    _git(http_board.repo, "branch", "-M", "topic")
    head = _git(http_board.repo, "rev-parse", "HEAD")
    merged = _commit(http_board.repo, "merge", head)
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"commit": head, "claim_id": claim})
    passed = http_board.ok("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER,
                           body={"commit": head, "cause": request["id"], "result": "pass", "text": "Reviewed"})

    monkeypatch.chdir(tmp_path)
    selector = http_board.tokens[COORDINATOR].partition(".")[0]
    command = ["board", "--as", selector, "task", "merged", task, "--merge-sha"]
    monkeypatch.setattr(sys, "argv", [*command, "private-marker"])
    assert cli.main() == 3
    output = capsys.readouterr()
    assert "invalid_input" in output.err and "private-marker" not in output.err

    monkeypatch.setattr(sys, "argv", [*command, merged, "--json"])
    assert cli.main() == 3
    output = capsys.readouterr()
    assert "branch_required" in output.err and "integration branch" in output.err

    _git(http_board.repo, "update-ref", "refs/heads/main", merged)
    assert cli.main() == 0
    event = json.loads(capsys.readouterr().out)
    assert event["type"] == "task.done" and event["state"] == "done"
    assert event["cause"] == passed["id"] and event["data"]["merged_commit"] == merged


def _competing_merge(path, task, sha, barrier, results):
    with closing(Store(path, clock=FakeClock(100))) as store:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            event = store.mark_merged(COORDINATOR, task, merge_sha=sha)
        except BoardError as error:
            results.put(error.code)
        else:
            results.put(event.data["merged_commit"])


def test_only_one_distinct_merge_wins_across_processes(reviewed_repo):
    store, path, repo, _, head, task, _, _ = reviewed_repo
    candidates = [_commit(repo, f"candidate {i}", head) for i in range(8)]
    _git(repo, "update-ref", "refs/heads/main", _commit(repo, "integrate all candidates", *candidates))
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(len(candidates))
    results = context.Queue()
    processes = [context.Process(target=_competing_merge, args=(path, task, sha, barrier, results)) for sha in candidates]
    try:
        for process in processes:
            process.start()
        deadline = monotonic() + 20
        for process in processes:
            process.join(timeout=max(0, deadline - monotonic()))
            assert process.exitcode == 0
        outcomes = [results.get(timeout=MUST_HAPPEN) for _ in processes]
        winner, = [value for value in outcomes if value in candidates]
        assert outcomes.count("cause_reused") == len(candidates) - 1
        recorded, = [event for event in store.read_thread(BUILDER, task) if event.type == "task.done"]
        assert recorded.data["merged_commit"] == winner
        assert _reserve(store).task_id != task
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()


def test_merge_preflight_honors_expired_deadline(reviewed_repo):
    store, _, _, _, head, task, _, _ = reviewed_repo
    with pytest.raises(InvalidInput) as refusal:
        store.mark_merged(COORDINATOR, task, merge_sha=head, deadline=monotonic() - 1)
    assert refusal.value.details.get("why") == "commit_unavailable"
    assert store.handoff(BUILDER, task).state == "passed_review"


def test_merge_proof_walks_ten_times_a_hundred_commit_history(reviewed_repo):
    store, _, repo, _, head, task, _, _ = reviewed_repo
    stream = "".join(
        f"commit refs/heads/load\ncommitter Board Test <board-test@example.invalid> {i + 100} +0000\n"
        "data 5\nload\n\n"
        + (f"from {head}\n" if i == 0 else "")
        + "\n"
        for i in range(1000)
    )
    _git(repo, "fast-import", "--quiet", input=stream)
    merged = _git(repo, "rev-parse", "refs/heads/load")
    _git(repo, "update-ref", "refs/heads/main", merged)
    assert _git(repo, "rev-list", "--count", f"{head}..{merged}") == "1000"
    assert store.mark_merged(COORDINATOR, task, merge_sha=merged, deadline=monotonic() + 10).state == "done"


def _paused_merge(path, task, sha, barrier, results):
    from unittest.mock import patch

    from agent_board import store_repo

    git = store_repo.git

    def pause(*args, **kwargs):
        result = git(*args, **kwargs)
        if "merge-base" in args and args[-2] == sha:
            barrier.wait(timeout=MUST_HAPPEN)
            barrier.wait(timeout=MUST_HAPPEN)
        return result

    with closing(Store(path, clock=FakeClock(100))) as store, patch.object(store_repo, "git", side_effect=pause):
        try:
            event = store.mark_merged(COORDINATOR, task, merge_sha=sha)
        except BoardError as error:
            results.put(error.code)
        else:
            results.put(event.id)


def test_new_pass_between_git_and_write_fences_merge(reviewed_repo):
    store, path, repo, base, head, task, claim, _ = reviewed_repo
    merged = _commit(repo, "merge previous pass", head)
    _git(repo, "update-ref", "refs/heads/main", merged)
    new_head = _commit(repo, "new pass", base)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    results = context.Queue()
    process = context.Process(target=_paused_merge, args=(path, task, merged, barrier, results))
    try:
        process.start()
        barrier.wait(timeout=MUST_HAPPEN)
        _pass(store, task, claim, new_head)
        barrier.wait(timeout=MUST_HAPPEN)
        assert results.get(timeout=MUST_HAPPEN) == "stale_pass"
        process.join(timeout=5)
        assert process.exitcode == 0
        assert store.handoff(BUILDER, task).state == "passed_review"
        with pytest.raises(FilesOverlap):
            _reserve(store)
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
        results.close()


def test_merged_close_is_refused_after_a_close_without_merge(tmp_path):
    root = tmp_path / "repo"
    init_committed_git(root)
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        store.join(COORDINATOR, "claude", channels=[CHANNEL], repository=Repository.inspect(root))
        store.lead_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Nothing to ship").task_id
        event = store.close_unmerged(COORDINATOR, task, "Already on the integration branch")
        assert event.data["merged_commit"] is None
        with pytest.raises(BoardError):
            store.mark_merged(COORDINATOR, task, merge_sha=_git(root, "rev-parse", "HEAD"))
        assert store.handoff(COORDINATOR, task).merged_commit is None
