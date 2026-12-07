"""The public CLI only accepts the root of a Git checkout."""

from conftest import BUILDER, REPLACEMENT
from helpers_server import CHANNEL, http_board
from test_cli import cli
from test_join_cli import invoke


def test_fresh_join_rejects_subdirectory_of_bound_repository(http_board):
    nested = http_board.repo / "src"
    nested.mkdir()
    args = ("join", "codex-builder-test", "--kind", "codex", "--channel", CHANNEL)

    result = invoke(*args, cwd=nested)

    assert result.returncode == 3 and result.stderr.startswith("not_git_root ")
    assert invoke(*args, cwd=http_board.repo).returncode == 0


def test_claim_rejects_subdirectory_of_linked_worktree(cli, http_board):
    task = http_board.create()["task_id"]
    nested = cli.worktree / "src"
    nested.mkdir()

    result = cli.call(BUILDER, "task", "claim", task, "--worktree", str(nested))

    assert result.returncode == 3 and result.stderr.startswith("not_git_root ")
    assert cli.data(BUILDER, "task", "claim", task, "--worktree", str(cli.worktree))["task_id"] == task


def test_takeover_rejects_subdirectory_of_linked_worktree(cli, http_board):
    task, claim = http_board.start()
    http_board.clock.advance(601)
    nested = http_board.replacement / "src"
    nested.mkdir()
    args = ("takeover", task, "--from", claim, "--worktree")

    result = cli.call(REPLACEMENT, *args, str(nested))

    assert result.returncode == 3 and result.stderr.startswith("not_git_root ")
    assert cli.data(REPLACEMENT, *args, str(http_board.replacement))["agent"] == REPLACEMENT
