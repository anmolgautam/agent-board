"""`board repo attach`: the channel lead binds its channel to the current repository."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_board import auth
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, init_committed_git
from helpers_server import CHANNEL, http_board
from test_join_cli import invoke
from test_store_repo import info


def selector(board, agent):
    return board.tokens[agent].split(".", 1)[0]


_OWNER_TERMINAL = (
    "import sys; from agent_board import cli, cli_lifecycle; "
    "cli_lifecycle.owner_terminal = lambda: True; sys.argv = ['board', *sys.argv[1:]]; sys.exit(cli.main())"
)


def attach(board, agent, *args, cwd=None, as_json=True):
    """Run `repo attach` as the owner: an interactive terminal naming the lead with --as."""
    env = {key: value for key, value in os.environ.items() if key != "BOARD_AS"}
    command = [sys.executable, "-c", _OWNER_TERMINAL, "--as", selector(board, agent),
               *(["--json"] if as_json else []), "repo", "attach", *args]
    return subprocess.run(command, cwd=cwd or board.repo, env=env, capture_output=True, text=True, timeout=10)


_REFUSALS = {
    "not_allowed": "not_allowed Check your board identity and role.",
    "branch_required": "branch_required: A working branch is required. Fix: pass --branch B (not main).",
    "wrong_branch": "wrong_branch Use the channel's bound working branch.",
}


def other_folder(board, chat):
    home = board.repo.resolve()
    return (f"wrong_repo: This chat is in {chat.resolve()}. Channel '{CHANNEL}' uses {home}. "
            "From a checkout of that repository, run the same command again.")


def assert_json_refusal(reply, code, message=None):
    """With --json, stderr is one object whose message is exactly the line text mode prints."""
    assert reply.returncode == 3 and reply.stdout == ""
    assert json.loads(reply.stderr) == {"error": code, "reason": None, "message": message or _REFUSALS[code]}


def agent_attach(board, agent, *args):
    """Run `repo attach` from an agent window: BOARD_AS set, no terminal."""
    return invoke("repo", "attach", *args, identity=selector(board, agent), cwd=board.repo)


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
    assert_json_refusal(early, "not_allowed")
    assert binding(http_board)[2] is None
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    late = attach(http_board, BUILDER, "--branch", "working")
    assert_json_refusal(late, "not_allowed")


@pytest.mark.parametrize("branch", ["main", "master", "HEAD"])
def test_attach_refuses_a_trunk_branch(http_board, branch):
    refused = attach(http_board, COORDINATOR, "--branch", branch)
    assert_json_refusal(refused, "branch_required")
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
    assert_json_refusal(refused, "wrong_repo", other_folder(http_board, other))
    assert binding(http_board)[0] == str(http_board.repo.resolve())


def test_attach_needs_a_window(http_board):
    command = [sys.executable, "-c", _OWNER_TERMINAL, "repo", "attach", "--branch", "working"]
    env = {key: value for key, value in os.environ.items() if key != "BOARD_AS"}
    reply = subprocess.run(command, cwd=http_board.repo, env=env, capture_output=True, text=True, timeout=10)
    assert reply.returncode == 3 and reply.stderr.startswith("no_window")


@pytest.mark.parametrize("agent", [COORDINATOR, BUILDER])
def test_an_agent_window_cannot_attach_even_as_the_lead(http_board, agent):
    reply = agent_attach(http_board, agent, "--branch", "working")
    assert reply.returncode == 3 and reply.stderr.startswith("owner_terminal_only")
    assert "board --as LEAD@HANDLE repo attach (add --branch BRANCH the first time)" in reply.stderr
    assert "board open" not in reply.stderr and "board up" not in reply.stderr
    assert binding(http_board)[2] is None


def test_attach_without_a_terminal_is_refused_before_any_window_lookup(http_board):
    env = {key: value for key, value in os.environ.items() if key != "BOARD_AS"}
    reply = subprocess.run([sys.executable, "-c", "import sys; from agent_board import cli; sys.argv = ['board', *sys.argv[1:]]; sys.exit(cli.main())",
                            "--as", selector(http_board, COORDINATOR), "repo", "attach", "--branch", "working"],
                           cwd=http_board.repo, env=env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    assert reply.returncode == 3 and reply.stderr.startswith("owner_terminal_only")
    assert binding(http_board)[2] is None


def test_first_attach_needs_an_explicit_branch_even_on_a_feature_checkout(http_board):
    from test_store_repo import git

    git(http_board.repo, "checkout", "-q", "-b", "feature")
    refused = attach(http_board, COORDINATOR)
    assert_json_refusal(refused, "branch_required")
    assert binding(http_board)[2] is None


def test_reattach_without_a_branch_keeps_the_bound_one(http_board):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    again = attach(http_board, COORDINATOR)
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["branch"] == "working"
    other = attach(http_board, COORDINATOR, "--branch", "other")
    assert_json_refusal(other, "wrong_branch")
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


def test_wrong_repo_hint_points_the_lead_to_the_attached_folder(http_board, tmp_path):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    other = tmp_path / "elsewhere"
    init_committed_git(other)
    refused = attach(http_board, COORDINATOR, "--branch", "working", cwd=other)
    assert_json_refusal(refused, "wrong_repo", other_folder(http_board, other))
    text = attach(http_board, COORDINATOR, "--branch", "working", cwd=other, as_json=False)
    assert text.returncode == 3 and text.stderr == other_folder(http_board, other) + "\n"
    assert "repo attach" not in text.stderr
