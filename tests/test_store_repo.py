"""Repository binding, checkout identity and stale transfer contracts."""

from contextlib import closing
from pathlib import Path
import subprocess

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import Store


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True, timeout=5).strip()


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "pilot")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-qm", "base")
    return root


def info(path):
    from agent_board.store_repo import Repository
    return Repository.inspect(path)


def refused(code, callback, *args, **kwargs):
    with pytest.raises(BoardError) as error:
        callback(*args, **kwargs)
    assert error.value.code == code


def test_join_binds_first_repo_and_up_freezes_branch(tmp_path, repository):
    other = repository / "inner"
    other.mkdir()
    git(other, "init", "-q", "-b", "pilot")
    with closing(Store(tmp_path / "db")) as store:
        first = store.join("worker", "codex", channels=["board"], repository=info(repository))
        refused("wrong_repo", store.join, "foreign", "codex", parent=first, repository=info(other))
        refused("wrong_repo", store.up, "chief", "claude", "board", info(other))
        lead = store.up("chief", "claude", "board", info(repository))
        assert (lead.lead, lead.branch, lead.room_id) == ("chief", "pilot", "R1")
        linked = tmp_path / "linked"
        git(repository, "worktree", "add", "-q", "--detach", str(linked))
        member = store.up("member", "cursor", "board", info(linked))
        assert member.lead == "chief" and member.branch == "pilot"
        refused("wrong_branch", store.up, "unused", "cursor", "board", info(linked), branch="elsewhere")
        refused("not_allowed", store.authorize_down, "member")
        store.authorize_down("chief")


def test_unbound_existing_channel_requires_lead_and_branch(tmp_path, repository):
    git(repository, "branch", "-m", "main")
    with closing(Store(tmp_path / "db")) as store:
        chief = store.join("captain", "claude")
        store.lead_take("captain", "general")
        refused("wrong_repo", store.join, "early", "codex", repository=info(repository))
        refused("branch_required", store.up, None, None, "general", info(repository), proof=chief)
        refused("not_allowed", store.up, "other", "codex", "general", info(repository), branch="pilot")
        bound = store.up(None, None, "general", info(repository), branch="pilot", proof=chief)
        assert bound.branch == "pilot" and bound.lead == chief.name
        assert store.join("early", "codex", repository=info(repository)).name == "early"


def test_claim_and_takeover_verify_checkout_and_old_head(tmp_path, repository):
    new = tmp_path / "new"
    git(repository, "worktree", "add", "--detach", str(new))
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    git(foreign, "init", "-q")
    clock = FakeClock(100)
    with closing(Store(tmp_path / "db", clock=clock)) as store:
        store.up("chief", "claude", "general", info(repository))
        store.join("worker", "codex", repository=info(repository))
        store.join("next", "codex", repository=info(repository))
        event = store.create_task("chief", "general", "Work", team="codex")
        task = event.task_id
        refused("wrong_repo", store.claim, "worker", task, worktree=foreign)
        old = store.claim("worker", task, worktree=repository, cause=event.id)
        clock.advance(601)
        sha = git(repository, "rev-parse", "HEAD")
        git(repository, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-qm", "progress")
        refused("claim_changed", store.takeover, "next", task, new, from_claim=old.id, base=sha)
        sha = git(repository, "rev-parse", "HEAD")
        refused("claim_changed", store.takeover, "next", task, new, from_claim=old.id, base=sha)
        git(new, "checkout", "-q", "--detach", sha)
        claim = store.takeover("next", task, new, from_claim=old.id, base=sha)
        assert claim.agent == "next"
        assert store.read_thread("worker", task)[-1].data["base"] == sha


def test_generated_provenance_requires_matching_checkout_and_preserves_cause(tmp_path, repository):
    with closing(Store(tmp_path / "db")) as store:
        store.up("chief", "claude", "general", info(repository))
        store.join("worker", "codex", repository=info(repository))
        event = store.create_task("chief", "general", "Work", team="codex")
        task = event.task_id
        alias = tmp_path / "manual"
        branch = f"board/{task}-worker"
        git(repository, "worktree", "add", "-q", "-b", branch, str(alias))
        refused("worktree_mismatch", store.claim, "worker", task, worktree=alias, cause=event.id, generated=True)
        dest = repository / ".board/worktrees" / f"{task}-worker"
        dest.parent.mkdir(parents=True)
        git(repository, "worktree", "move", str(alias), str(dest))
        claim = store.claim("worker", task, worktree=dest, cause=event.id, generated=True)
        card = store.handoff("chief", task)
        assert card.claim_generated and card.claim_id == claim.id and card.claim_cause == event.id
        refused("cause_reused", store.claim, "worker", task, worktree=dest, cause=event.id)


def test_handoff_withholds_bound_repo_from_unrelated_channel(tmp_path, repository):
    with closing(Store(tmp_path / "db")) as store:
        store.up("chief", "claude", "general", info(repository))
        store.join("foreign", "codex", channels=["other"])
        event = store.create_task("chief", "general", "Work")
        assert store.handoff("chief", event.task_id).repo == str(repository)
        try:
            foreign = store.handoff("foreign", event.task_id)
        except BoardError as error:
            assert error.code == "not_allowed"
        else:
            assert foreign.repo is None and foreign.git_dir is None


def test_stale_checkout_swapped_for_other_repo_refuses_transfer(tmp_path, repository):
    clock = FakeClock(100)
    stale = tmp_path / "old"
    new = tmp_path / "new"
    for path in [stale, new]:
        git(repository, "worktree", "add", "-q", "--detach", str(path))
    with closing(Store(tmp_path / "db", clock=clock)) as store:
        store.up("chief", "claude", "general", info(repository))
        for name in ["first", "second"]:
            store.join(name, "codex", repository=info(repository))
        task = store.create_task("chief", "general", "Work", team="codex").task_id
        old = store.claim("first", task, worktree=stale)
        base = git(stale, "rev-parse", "HEAD")
        clock.advance(601)
        git(repository, "worktree", "move", str(stale), str(tmp_path / "moved"))
        # Model a stale path now belonging to an unrelated repository with the same commit.
        git(repository, "clone", "--quiet", "--no-local", str(repository), str(stale))
        refused("claim_changed", store.takeover, "second", task, new, from_claim=old.id, base=base)
