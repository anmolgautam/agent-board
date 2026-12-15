"""New review and closure writes use exact commit IDs."""

from contextlib import closing
from pathlib import Path
import subprocess

import pytest

from agent_board import store_review
from agent_board.clock import FakeClock
from agent_board.errors import CauseReused, ClaimChanged, InvalidInput, StaleVerdict, why_line
from agent_board.store import Store
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR, REVIEWER, add_worktree


CHANNEL = "build"


def _git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), "-c", "user.name=Board Test",
         "-c", "user.email=board-test@example.invalid", *args], text=True, timeout=5,
    ).strip()


@pytest.fixture(params=["sha1", "sha256"])
def linked(request, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main", f"--object-format={request.param}")
    _git(root, "commit", "-qm", "Base", "--allow-empty", "--no-gpg-sign")
    checkout = add_worktree(root, tmp_path / "builder")
    _git(checkout, "commit", "-qm", "Worktree-only change", "--allow-empty", "--no-gpg-sign")
    commit = _git(checkout, "rev-parse", "HEAD")
    with closing(Store(tmp_path / "board.sqlite", clock=FakeClock(100))) as store:
        repo = Repository.inspect(root)
        for name, kind, team in ((COORDINATOR, "claude", None), (BUILDER, "codex", "claude"), (REVIEWER, "claude", "claude")):
            store.join(name, kind, channels=[CHANNEL], team=team, repository=repo)
        store.lead_take(COORDINATOR, CHANNEL)
        task = store.create_task(COORDINATOR, CHANNEL, "Ship change", builder=BUILDER, reviewer=REVIEWER).task_id
        claim = store.claim(BUILDER, task, worktree=checkout)
        yield store, root, task, claim, commit


def _review(store, task, claim, commit, *, cause=None):
    return store.review_request(BUILDER, task, claim.id, commit, cause=cause)


def _pass(store, task, commit, request):
    return store.verdict(REVIEWER, task, commit, "pass", "Reviewed", cause=request.id)


def _replace_event_commit(store, event, field, value):
    with store._write():
        store._db.execute(
            "UPDATE events SET data=json_set(data, ?, ?) WHERE id=?",
            (f"$.{field}", value, int(event.id[2:])),
        )


@pytest.mark.parametrize("wrong", ["prefix", "revision", "absent", "tree", "tag"])
def test_linked_request_rejects_noncommit_id_without_writing(linked, wrong):
    store, root, task, claim, commit = linked
    supplied = {"prefix": commit[:12], "revision": "HEAD", "absent": "0" * len(commit)}.get(wrong)
    if wrong == "tree":
        supplied = _git(root, "rev-parse", f"{commit}^{{tree}}")
    if wrong == "tag":
        _git(root, "tag", "-a", "-m", "Release", "release", commit)
        supplied = _git(root, "rev-parse", "release")
    before = store.read_thread(BUILDER, task)
    with pytest.raises(InvalidInput) as refusal:
        _review(store, task, claim, supplied)
    expected = "commit_full_id_required" if wrong in {"prefix", "revision"} else "commit_unavailable"
    assert refusal.value.details.get("why") == expected
    assert store.read_thread(BUILDER, task) == before


def test_linked_worktree_commit_is_stored_in_full_lowercase(linked, monkeypatch):
    store, root, task, claim, commit = linked
    assert _git(root, "rev-parse", "HEAD") != commit
    from agent_board import store_repo

    git = store_repo.git

    def check_transaction(*args, **kwargs):
        assert not store._db.in_transaction
        return git(*args, **kwargs)

    monkeypatch.setattr(store_repo, "git", check_transaction)
    if len(commit) == 64:
        # A syntactically full SHA-1 ID must not be treated as a SHA-256 prefix.
        with pytest.raises(InvalidInput) as refusal:
            _review(store, task, claim, commit[:40])
        assert refusal.value.details.get("why") == "commit_unavailable"
    request = _review(store, task, claim, commit.upper())
    passed = _pass(store, task, commit.upper(), request)
    closed = store.mark_done(COORDINATOR, task, merged=commit.upper(), cause=passed.id)
    assert request.data["commit"] == passed.data["commit"] == closed.data["merged_commit"] == commit


@pytest.mark.parametrize("accept", [False, True], ids=["verdict", "accept"])
def test_linked_verdict_and_acceptance_refuse_missing_legacy_object(linked, accept):
    store, _, task, claim, commit = linked
    request = _review(store, task, claim, commit)
    missing = "0" * len(commit)
    _replace_event_commit(store, request, "commit", missing)
    with store._write():
        store._db.execute("UPDATE tasks SET review_commit=?", (missing,))
    store.post(REVIEWER, task, "Review of current request")
    before = store.read_thread(BUILDER, task)
    with pytest.raises(InvalidInput) as refusal:
        if accept:
            store_review.accept(store, COORDINATOR, task, missing, "Accepted after review")
        else:
            _pass(store, task, missing, request)
    assert refusal.value.details.get("why") == "commit_unavailable"
    assert store.handoff(BUILDER, task).state == "in_review"
    assert store.read_thread(BUILDER, task) == before


def test_linked_close_refuses_missing_object_and_verified_close_refuses_prefix(linked):
    store, root, task, claim, commit = linked
    request = _review(store, task, claim, commit)
    passed = _pass(store, task, commit, request)
    _git(root, "update-ref", "refs/heads/main", commit)
    before = store.read_thread(BUILDER, task)
    with pytest.raises(InvalidInput) as refusal:
        store.mark_done(COORDINATOR, task, merged="0" * len(commit), cause=passed.id)
    assert refusal.value.details.get("why") == "commit_unavailable"
    with pytest.raises(InvalidInput) as refusal:
        store.mark_merged(COORDINATOR, task, merge_sha=commit[:12])
    assert refusal.value.details.get("why") == "commit_full_id_required"
    assert store.read_thread(BUILDER, task) == before
    event = store.mark_merged(COORDINATOR, task, merge_sha=commit.upper())
    assert event.data["merged_commit"] == commit
    assert event.data["close_basis"] == "merge_verified"


@pytest.mark.parametrize("length", [40, 64])
def test_unlinked_actions_require_full_ids_without_git(board, monkeypatch, length):
    store = board.store
    task, claim = board.start()
    reviewed, merged = "a" * length, "b" * length

    def unexpected_git(*args, **kwargs):
        pytest.fail("unlinked commit validation called Git")

    monkeypatch.setattr("agent_board.store_repo.git", unexpected_git)
    with pytest.raises(InvalidInput) as refusal:
        _review(store, task, claim, reviewed[:12])
    assert refusal.value.details.get("why") == "commit_full_id_required"
    request = _review(store, task, claim, reviewed.upper())
    with pytest.raises(InvalidInput) as refusal:
        _pass(store, task, reviewed[:12], request)
    assert refusal.value.details.get("why") == "commit_full_id_required"
    passed = _pass(store, task, reviewed, request)
    with pytest.raises(InvalidInput) as refusal:
        store.mark_done(COORDINATOR, task, merged=merged[:12], cause=passed.id)
    assert refusal.value.details.get("why") == "commit_full_id_required"
    assert store.mark_done(COORDINATOR, task, merged=merged.upper(), cause=passed.id).data["merged_commit"] == merged


@pytest.mark.parametrize("reason", ["commit_full_id_required", "commit_unavailable"])
def test_commit_refusals_have_an_operator_fix(reason):
    hint = why_line("invalid_input", reason)
    assert hint is not None
    assert "Fix: " in hint


def test_completed_legacy_actions_replay_without_git(linked, monkeypatch):
    store, _, task, claim, commit = linked
    cause = store.post(BUILDER, task, "Ready")
    request = _review(store, task, claim, commit, cause=cause.id)
    passed = _pass(store, task, commit, request)
    legacy = commit[:12].upper()
    _replace_event_commit(store, request, "commit", legacy)
    _replace_event_commit(store, passed, "commit", legacy)
    # Update the current projection as older writers did, without rewriting any cause link.
    with store._write():
        store._db.execute("UPDATE tasks SET review_commit=?", (legacy,))
        store._db.execute("UPDATE verdicts SET commit_sha=?", (legacy,))
    monkeypatch.setattr("agent_board.store_repo.git", lambda *args, **kwargs: pytest.fail("replay called Git"))
    assert _review(store, task, claim, legacy, cause=cause.id).id == request.id
    assert _pass(store, task, legacy, request).id == passed.id
    with pytest.raises(CauseReused):
        store.verdict(REVIEWER, task, legacy, "findings", "Changed", cause=request.id)


def test_completed_legacy_close_replays_without_git(linked, monkeypatch):
    store, _, task, claim, commit = linked
    request = _review(store, task, claim, commit)
    passed = _pass(store, task, commit, request)
    closed = store.mark_done(COORDINATOR, task, merged=commit, cause=passed.id)
    legacy = commit[:12].upper()
    _replace_event_commit(store, closed, "merged_commit", legacy)
    with store._write():
        store._db.execute("UPDATE tasks SET merged_commit=?", (legacy,))
    monkeypatch.setattr("agent_board.store_repo.git", lambda *args, **kwargs: pytest.fail("replay called Git"))
    assert store.mark_done(COORDINATOR, task, merged=legacy, cause=passed.id).id == closed.id
    assert store.mark_merged(COORDINATOR, task, merge_sha=legacy).id == closed.id
    with pytest.raises(CauseReused):
        store.mark_done(COORDINATOR, task, merged="0" * len(commit), cause=passed.id)


def test_request_does_not_supersede_a_newer_request_during_git_check(linked, monkeypatch):
    store, root, task, claim, commit = linked
    _review(store, task, claim, _git(root, "rev-parse", "HEAD"))
    checkout = Path(claim.worktree)
    _git(checkout, "commit", "-qm", "Newer request", "--allow-empty", "--no-gpg-sign")
    newer = _git(checkout, "rev-parse", "HEAD")
    from agent_board import store_repo

    git = store_repo.git
    changed = False

    def supersede(*args, **kwargs):
        nonlocal changed
        result = git(*args, **kwargs)
        if not changed:
            changed = True
            _review(store, task, claim, newer)
        return result

    monkeypatch.setattr(store_repo, "git", supersede)
    with pytest.raises(ClaimChanged):
        _review(store, task, claim, commit)
    assert store.handoff(BUILDER, task).review_commit == newer


@pytest.mark.parametrize("accept", [False, True], ids=["verdict", "accept"])
def test_review_write_fences_same_sha_returned_by_a_new_request(linked, monkeypatch, accept):
    store, root, task, claim, commit = linked
    old_request = _review(store, task, claim, commit)
    store.post(REVIEWER, task, "Review on the first request")
    base = _git(root, "rev-parse", "HEAD")
    checkout = Path(claim.worktree)
    from agent_board import store_repo

    git = store_repo.git
    changed = False

    def supersede(*args, **kwargs):
        nonlocal changed
        result = git(*args, **kwargs)
        if not changed:
            changed = True
            assert not store._db.in_transaction
            _review(store, task, claim, base)
            with monkeypatch.context() as nested:
                nested.setattr(store_repo, "git", git)
                _review(store, task, claim, _git(checkout, "rev-parse", "HEAD"))
            store.post(REVIEWER, task, "Review on the new request")
        return result

    monkeypatch.setattr(store_repo, "git", supersede)
    with pytest.raises(StaleVerdict):
        if accept:
            store_review.accept(store, COORDINATOR, task, commit, "Accept first review")
        else:
            _pass(store, task, commit, old_request)
    assert not [e for e in store.read_thread(BUILDER, task) if e.type in {"verdict", "review.accept"}]
