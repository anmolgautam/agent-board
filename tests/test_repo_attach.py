"""`board repo attach`: the channel lead binds its channel to the current repository."""

from contextlib import closing
import json
import os
from pathlib import Path

import pytest

from agent_board import auth
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, init_committed_git
from helpers_server import CHANNEL, http_board
from test_join_cli import invoke
from test_store_repo import info


def selector(board, agent):
    return board.tokens[agent].split(".", 1)[0]


def attach(board, agent, *args, cwd=None, as_json=True):
    return invoke(*(["--json"] if as_json else []), "repo", "attach", *args,
                  identity=selector(board, agent), cwd=cwd or board.repo)


def binding(board):
    with closing(Store(board.database, clock=board.clock)) as store:
        row = store._db.execute("SELECT repo,git_dir,branch,lead FROM channels WHERE channel=?", (CHANNEL,)).fetchone()
        return tuple(row)


@pytest.fixture
def logins(monkeypatch):
    calls = []
    real = auth.RequestAuth.open
    monkeypatch.setattr(auth.RequestAuth, "open", lambda self, *args, **kw: calls.append(True) or real(self, *args, **kw))
    return calls


def sessions():
    return sorted(os.listdir(Path(os.environ["BOARD_STATE"]) / "sessions"))


def test_lead_attaches_its_channel_without_minting_anything(http_board, logins):
    before = sessions()
    reply = attach(http_board, COORDINATOR, "--branch", "working")
    assert reply.returncode == 0, reply.stderr
    result = json.loads(reply.stdout)
    assert (result["channel"], result["branch"], result["lead"]) == (CHANNEL, "working", COORDINATOR)
    assert {"secret", "login_url", "login_hint"}.isdisjoint(result)
    assert "key=" not in reply.stdout + reply.stderr
    assert binding(http_board)[2:] == ("working", COORDINATOR)
    assert sessions() == before and logins == []
    assert ".board/" in (http_board.repo / ".git/info/exclude").read_text().splitlines()

    text = attach(http_board, COORDINATOR, "--branch", "working", as_json=False)
    assert text.returncode == 0, text.stderr
    assert text.stdout.strip() == f"Channel {CHANNEL} attached on branch working"


def test_non_lead_cannot_attach_before_or_after_the_lead(http_board):
    early = attach(http_board, BUILDER, "--branch", "working")
    assert early.returncode == 3 and early.stderr.startswith("not_allowed")
    assert binding(http_board)[2] is None
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    late = attach(http_board, BUILDER, "--branch", "working")
    assert late.returncode == 3 and late.stderr.startswith("not_allowed")


@pytest.mark.parametrize("branch", ["main", "master", "HEAD"])
def test_attach_refuses_a_trunk_branch(http_board, branch):
    refused = attach(http_board, COORDINATOR, "--branch", branch)
    assert refused.returncode == 3 and refused.stderr.startswith("branch_required")
    assert binding(http_board)[2] is None


def test_reattaching_the_same_repo_is_a_no_op(http_board):
    first = attach(http_board, COORDINATOR, "--branch", "working")
    bound = binding(http_board)
    again = attach(http_board, COORDINATOR, "--branch", "working")
    assert first.returncode == again.returncode == 0, again.stderr
    assert json.loads(again.stdout) == json.loads(first.stdout)
    assert binding(http_board) == bound


def test_attaching_a_different_repo_is_refused(http_board, tmp_path):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    other = tmp_path / "other-repo"
    init_committed_git(other)
    refused = attach(http_board, COORDINATOR, "--branch", "working", cwd=other)
    assert refused.returncode == 3 and refused.stderr.startswith("wrong_repo")
    assert binding(http_board)[0] == str(http_board.repo.resolve())


def test_attach_needs_a_window(http_board, monkeypatch):
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT"):
        monkeypatch.delenv(name, raising=False)
    reply = invoke("repo", "attach", "--branch", "working", cwd=http_board.repo)
    assert reply.returncode == 3 and reply.stderr.startswith("no_window")


def test_first_attach_needs_an_explicit_branch_even_on_a_feature_checkout(http_board):
    from test_store_repo import git

    git(http_board.repo, "checkout", "-q", "-b", "feature")
    refused = attach(http_board, COORDINATOR)
    assert refused.returncode == 3 and refused.stderr.startswith("branch_required")
    assert binding(http_board)[2] is None


def test_reattach_without_a_branch_keeps_the_bound_one(http_board):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    again = attach(http_board, COORDINATOR)
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["branch"] == "working"
    other = attach(http_board, COORDINATOR, "--branch", "other")
    assert other.returncode == 3 and other.stderr.startswith("wrong_branch")
    assert binding(http_board)[2] == "working"


def test_lead_can_attach_from_a_linked_worktree_of_the_same_repo(http_board):
    linked = http_board.replacement
    reply = attach(http_board, COORDINATOR, "--branch", "working", cwd=linked)
    assert reply.returncode == 0, reply.stderr
    assert binding(http_board)[1] == str((http_board.repo / ".git").resolve())
    assert attach(http_board, COORDINATOR, cwd=http_board.repo).returncode == 0


def test_attach_with_a_null_branch_does_not_infer_one_from_the_checkout(http_board):
    from test_store_repo import git
    from test_up_owner import unix_post

    git(http_board.repo, "checkout", "-q", "-b", "feature")
    checkout = info(http_board.repo)
    status, reply = unix_post("/up", {"attach": True, "branch": None, "repo": checkout.root,
                                      "git_dir": checkout.git_dir, "current_branch": checkout.branch},
                              {"Authorization": "Bearer " + http_board.tokens[COORDINATOR]})
    assert (status, reply) == (400, {"error": "branch_required"})


def test_attach_over_the_socket_needs_a_credential(http_board):
    from test_up_owner import unix_post

    checkout = info(http_board.repo)
    status, reply = unix_post("/up", {"attach": True, "branch": "working", "repo": checkout.root,
                                      "git_dir": checkout.git_dir})
    assert (status, reply) == (401, {"error": "unauthorized"})
    assert binding(http_board)[2] is None


def test_wrong_repo_hint_points_the_lead_to_repo_attach(http_board, tmp_path):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    other = tmp_path / "elsewhere"
    init_committed_git(other)
    refused = attach(http_board, COORDINATOR, "--branch", "working", cwd=other)
    assert refused.stderr.startswith("wrong_repo") and "board repo attach" in refused.stderr
