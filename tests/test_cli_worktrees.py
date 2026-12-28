"""Check caller-side worktree creation and replay with temporary repositories."""

from argparse import Namespace
import subprocess

import pytest

from agent_board import cli_tasks, cli_worktrees
from agent_board.client import InvalidResponse, Unreachable
from agent_board.errors import AlreadyClaimed, BranchRequired, Busy, ClaimChanged, NotAllowed, WorktreeInUse


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


class _Session:
    def __init__(self, handoff):
        self.handoff = handoff
        self.client = self
        self.calls = []

    def identity(self):
        return {"name": "builder"}

    def task_request(self, method, task, action, **fields):
        return self.request(method, f"/tasks/{task}/{action}", **fields)

    def request(self, method, route, **fields):
        self.calls.append((method, route, fields))
        if route.endswith("/handoff"):
            return self.handoff
        if route.endswith("/claim/check"):
            return {"id": fields["claim_id"], "task_id": "T2", "agent": "builder",
                    "worktree": self.handoff["worktree"]}
        self.handoff["worktree"] = fields["worktree"]
        return {"id": "c-2", "task_id": "T2", "agent": "builder", "worktree": fields["worktree"]}


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-b", "working")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "--allow-empty", "-m", "root")
    return root.resolve()


def _target(root):
    return root / ".board/worktrees/T2-builder"


def _handoff(root, **values):
    return {"task_id": "T2", "state": "ready", "repo": str(root), "git_dir": str(root / ".git"),
            "branch": "working"} | values


def _args(**values):
    fields = {"command": "task", "task": "T2", "cause": "e-1", "new_worktree": True}
    return Namespace(**(fields | values))


def test_generated_claim_creates_from_working_branch(repository):
    session = _Session(_handoff(repository))
    claim = cli_worktrees.acquire(_args(), session)

    target = _target(repository)
    assert claim["worktree"] == str(target)
    assert _git(target, "branch", "--show-current") == "board/T2-builder"
    assert _git(target, "rev-parse", "HEAD") == _git(repository, "rev-parse", "working")


def _name(root, suffix=""):
    return root / f".board/worktrees/T2-builder{suffix}"


def test_unrelated_existing_path_is_retained_and_next_suffix_is_used(repository):
    target = _target(repository)
    target.mkdir(parents=True)
    marker = target / "keep"
    marker.touch()
    session = _Session(_handoff(repository))

    claim = cli_worktrees.acquire(_args(), session)

    second = _name(repository, "-2")
    assert claim["worktree"] == str(second)
    assert _git(second, "branch", "--show-current") == "board/T2-builder-2"
    assert marker.is_file()


def test_existing_branch_with_free_path_takes_next_suffix(repository):
    _git(repository, "branch", "board/T2-builder", "working")
    claim = cli_worktrees.acquire(_args(), _Session(_handoff(repository)))

    assert claim["worktree"] == str(_name(repository, "-2"))
    assert _git(_name(repository, "-2"), "branch", "--show-current") == "board/T2-builder-2"


def test_retired_worktree_path_is_skipped_even_when_removed(repository):
    retired = _target(repository)
    session = _Session(_handoff(repository, worktree=str(retired), claim_id="c-1", builder="other"))

    claim = cli_worktrees.acquire(_args(), session)

    assert claim["worktree"] == str(_name(repository, "-2"))


def test_replay_finds_own_suffixed_checkout(repository):
    _target(repository).mkdir(parents=True)
    second = _name(repository, "-2")
    _git(repository, "worktree", "add", "-b", "board/T2-builder-2", str(second), "working")
    session = _Session(_handoff(repository, builder="builder", worktree=str(second),
                                claim_id="c-2", claim_cause="e-1", claim_generated=True))

    claim = cli_worktrees.acquire(_args(), session)

    assert claim["id"] == "c-2"
    assert [route for _, route, _ in session.calls] == ["/tasks/T2/handoff", "/tasks/T2/claim/check"]


def test_ninth_suffix_is_last_then_refuses(repository):
    for k in range(1, 9):
        _name(repository, "" if k == 1 else f"-{k}").mkdir(parents=True)

    claim = cli_worktrees.acquire(_args(), _Session(_handoff(repository)))
    assert claim["worktree"] == str(_name(repository, "-9"))

    with pytest.raises(WorktreeInUse):
        cli_worktrees.acquire(_args(), _Session(_handoff(repository)))


def test_recover_existing_only_with_current_matching_claim(repository):
    target = _target(repository)
    _git(repository, "worktree", "add", "-b", "board/T2-builder", str(target), "working")
    session = _Session(_handoff(repository, builder="builder", worktree=str(target),
                                claim_id="c-2", claim_cause="e-1", claim_generated=True))
    claim = cli_worktrees.acquire(_args(), session)

    assert claim["id"] == "c-2"
    assert [route for _, route, _ in session.calls] == ["/tasks/T2/handoff", "/tasks/T2/claim/check"]


def test_manual_takeover_requires_new_checkout_at_old_head(repository):
    old = repository.parent / "old"
    new = repository.parent / "new"
    _git(repository, "worktree", "add", "--detach", str(old), "working")
    _git(repository, "worktree", "add", "--detach", str(new), "working")
    _git(old, "-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "--allow-empty", "-m", "previous builder")
    values = _handoff(repository, worktree=str(old), claim_id="c-1")
    values["state"] = "stale"
    session = _Session(values)
    args = _args(command="takeover", new_worktree=False, worktree=str(new), from_claim="c-1")

    with pytest.raises(ClaimChanged):
        cli_worktrees.acquire(args, session)

    _git(new, "checkout", "--detach", _git(old, "rev-parse", "HEAD"))
    cli_worktrees.acquire(args, session)

    assert session.calls[-1][2]["base"] == _git(old, "rev-parse", "HEAD")


def test_released_head_and_cause_override_working_branch(repository):
    old = _git(repository, "rev-parse", "HEAD")
    _git(repository, "-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "--allow-empty", "-m", "new work")
    session = _Session(_handoff(repository, release_base=old, release_event="e-2"))

    with pytest.raises(ClaimChanged):
        cli_worktrees.acquire(_args(), session)

    cli_worktrees.acquire(_args(cause="e-2"), session)

    assert _git(_target(repository), "rev-parse", "HEAD") == old


def test_generated_takeover_binds_head_and_claim(repository):
    old = repository.parent / "old"
    _git(repository, "worktree", "add", "--detach", str(old), "working")
    _git(old, "-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "--allow-empty", "-m", "stale work")
    session = _Session(_handoff(repository, state="stale", claim_id="c-1", worktree=str(old)))

    cli_worktrees.acquire(_args(command="takeover"), session)

    base = _git(old, "rev-parse", "HEAD")
    assert _git(_target(repository), "rev-parse", "HEAD") == base
    assert session.calls[1][2] == {
        "base": base, "from_claim": "c-1", "generated": True,
        "cause": "e-1", "worktree": str(_target(repository)),
    }


@pytest.mark.parametrize("failure", [Unreachable(), Busy(), NotAllowed(), InvalidResponse()], ids=lambda error: error.code)
def test_a_granted_claim_is_returned_when_its_check_fails(repository, failure):
    class Disconnected(_Session):
        def request(self, method, route, **fields):
            if route.endswith("/claim/check"):
                raise failure
            return super().request(method, route, **fields)

    claim = cli_worktrees.acquire(_args(), Disconnected(_handoff(repository)))

    assert (claim["id"], claim["worktree"]) == ("c-2", str(_target(repository)))


def test_failed_server_mutation_leaves_created_checkout_for_cleanup(repository):
    class LosingSession(_Session):
        def request(self, method, route, **fields):
            if route == "/claim":
                raise AlreadyClaimed()
            return super().request(method, route, **fields)

    with pytest.raises(AlreadyClaimed) as error:
        cli_worktrees.acquire(_args(), LosingSession(_handoff(repository)))

    target = _target(repository)
    assert error.value.details["checkout"] == str(target)
    assert _git(target, "branch", "--show-current") == "board/T2-builder"


def test_cleanup_hints_only_delete_recorded_generated_branch(repository):
    target = _target(repository)
    _git(repository, "worktree", "add", "-b", "board/T2-builder", str(target), "working")
    handoff = _handoff(repository, worktree=str(target), builder="builder")

    manual = cli_worktrees.cleanup_hint(handoff)
    generated = cli_worktrees.cleanup_hint(handoff | {"claim_generated": True})

    assert manual == f"git -C {repository} worktree remove {target}"
    assert generated == f"{manual}\ngit -C {repository} branch -d board/T2-builder"


def test_cleanup_hint_accepts_suffixed_generated_names(repository):
    target = _name(repository, "-3")
    _git(repository, "worktree", "add", "-b", "board/T2-builder-3", str(target), "working")
    handoff = _handoff(repository, worktree=str(target), builder="builder", claim_generated=True)

    hint = cli_worktrees.cleanup_hint(handoff)

    assert hint.endswith(f"git -C {repository} branch -d board/T2-builder-3")

    wrong = _name(repository, "-4")
    _git(repository, "worktree", "add", "-b", "board/T2-builder-3x", str(wrong), "working")
    assert "branch -d" not in cli_worktrees.cleanup_hint(handoff | {"worktree": str(wrong)})


def test_symlinked_parent_refuses_before_creating_anything(repository, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repository / ".board").symlink_to(elsewhere)

    with pytest.raises(WorktreeInUse) as refused:
        cli_worktrees.acquire(_args(), _Session(_handoff(repository)))

    assert "checkout" in refused.value.details
    assert list(elsewhere.iterdir()) == []


def test_exhausted_suffixes_name_a_taken_checkout_not_the_retired_one(repository):
    retired = _target(repository)
    for k in range(2, 10):
        _name(repository, f"-{k}").mkdir(parents=True)
    session = _Session(_handoff(repository, worktree=str(retired), claim_id="c-1", builder="other"))

    with pytest.raises(WorktreeInUse) as refused:
        cli_worktrees.acquire(_args(), session)

    assert refused.value.details["checkout"] == str(_name(repository, "-9"))


def test_a_channel_without_a_working_branch_names_no_checkout(repository):
    with pytest.raises(BranchRequired) as refused:
        cli_worktrees.acquire(_args(), _Session(_handoff(repository, branch=None, channel="demo")))

    assert "checkout" not in refused.value.details
    assert not _target(repository).exists()
    hint = cli_tasks.claim_error_hint(refused.value)
    assert hint == ("This channel has no working branch yet. "
                    "The owner runs board init --channel demo --branch B in their own terminal.")


@pytest.mark.parametrize("action", ["merged", "done"])
def test_closing_a_task_prints_how_to_remove_its_worktree(repository, action):
    target = _target(repository)
    _git(repository, "worktree", "add", "-b", "board/T2-builder", str(target), "working")

    class Closing(_Session):
        def request(self, method, route, **fields):
            if route.endswith("/handoff"):
                return self.handoff
            return {"id": "e-5", "type": "task.done", "author": "lead", "task_id": "T2", "data": {"merged_commit": "a" * 40}}

    shown = []
    output = Namespace(show=lambda event, text: shown.append((event, text)))
    args = Namespace(task="T2", action=action, merge_sha="a" * 40, merged="a" * 40, cause="e-4")

    cli_tasks.merge(Closing(_handoff(repository, worktree=str(target), builder="builder")), args, output)

    ((event, text),) = shown
    remove = f"git -C {repository} worktree remove {target}"
    assert event["cleanup"] == remove
    assert text.endswith(f"\n{remove}")
