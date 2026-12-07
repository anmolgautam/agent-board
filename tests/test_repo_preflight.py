"""Verify checkout preflight leaves the board writer available."""

from contextlib import closing

import pytest

from agent_board import store_repo
from agent_board.clock import FakeClock
from agent_board.errors import ClaimChanged, SessionReplaced
from agent_board.store import Store
from test_store_repo import git, info


def test_branch_validation_runs_outside_sqlite_writer(tmp_path, git_root, monkeypatch):
    git(git_root, "branch", "-m", "pilot")
    repository = info(git_root)
    original = store_repo.git
    observed = []

    with closing(Store(tmp_path / "db")) as store:
        def traced(path, *args, **kwargs):
            if args[0] == "check-ref-format":
                observed.append(store._db.in_transaction)
            return original(path, *args, **kwargs)

        monkeypatch.setattr(store_repo, "git", traced)
        store.up("chief", "claude", "general", repository)

    assert observed == [False]


def test_checkout_inspection_runs_outside_sqlite_writer(tmp_path, git_root, monkeypatch):
    git(git_root, "branch", "-m", "pilot")
    repository = info(git_root)
    original = store_repo.git
    observed = []

    with closing(Store(tmp_path / "db")) as store:
        store.up("chief", "claude", "general", repository)
        store.join("worker", "codex", repository=repository)
        task = store.create_task("chief", "general", "Work", team="codex").task_id

        def traced(path, *args, **kwargs):
            if "--is-inside-work-tree" not in args:
                observed.append(store._db.in_transaction)
            return original(path, *args, **kwargs)

        monkeypatch.setattr(store_repo, "git", traced)
        store.claim("worker", task, worktree=git_root)

    assert observed and not any(observed)


def test_takeover_checks_actual_heads_after_preflight(tmp_path, git_root, monkeypatch):
    git(git_root, "branch", "-m", "pilot")
    git(git_root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-qm", "base")
    destination = tmp_path / "replacement"
    git(git_root, "worktree", "add", "-q", "--detach", str(destination))
    repository = info(git_root)
    base = git(git_root, "rev-parse", "HEAD")
    clock = FakeClock(100)
    with closing(Store(tmp_path / "db", clock=clock)) as store:
        store.up("chief", "claude", "general", repository)
        store.join("worker", "codex", repository=repository)
        store.join("next", "codex", repository=repository)
        task = store.create_task("chief", "general", "Work", team="codex").task_id
        original = store.claim("worker", task, worktree=git_root)
        clock.advance(601)
        preflight = store_repo.checkout_preflight
        command = store_repo.git
        fences = []

        def move_source(*args, **kwargs):
            checked = preflight(*args, **kwargs)
            assert not store._db.in_transaction
            git(git_root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                "commit", "--allow-empty", "-qm", "stale work")
            return checked

        def trace_fence(path, *args, **kwargs):
            if "--is-inside-work-tree" in args:
                fences.append((store._db.in_transaction, kwargs.get("deadline")))
            return command(path, *args, **kwargs)

        monkeypatch.setattr(store_repo, "checkout_preflight", move_source)
        monkeypatch.setattr(store_repo, "git", trace_fence)
        with pytest.raises(ClaimChanged):
            store.takeover("next", task, destination, from_claim=original.id, base=base)

        assert store.handoff("chief", task).claim_id == original.id
        assert len(fences) == 2
        assert all(held and deadline is not None for held, deadline in fences)
        assert fences[0][1] == fences[1][1]


def test_claim_reauthenticates_after_unlocked_preflight(tmp_path, git_root, monkeypatch):
    git(git_root, "branch", "-m", "pilot")
    repository = info(git_root)
    with closing(Store(tmp_path / "db")) as store:
        store.up("chief", "claude", "general", repository)
        old = store.join("worker", "codex", repository=repository)
        task = store.create_task("chief", "general", "Work", team="codex").task_id
        preflight = store_repo.checkout_preflight

        def resume_after_preflight(*args, **kwargs):
            checked = preflight(*args, **kwargs)
            store.resume(old, "codex")
            return checked

        monkeypatch.setattr(store_repo, "checkout_preflight", resume_after_preflight)
        with pytest.raises(SessionReplaced):
            store.claim("worker", task, worktree=git_root, public=True, proof=old)

        assert store.handoff("chief", task).state == "ready"
