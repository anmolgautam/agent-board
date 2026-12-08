"""The server accepts the generated checkout names the CLI picks: T-NAME, then T-NAME-2 to T-NAME-9."""

import sqlite3

import pytest

from agent_board import cli_worktrees, store_repo
from agent_board.errors import WorktreeMismatch
from agent_board.store_repo import Checkout, check_generated

ACTOR = "codex-builder"
TASK = 7


@pytest.fixture
def db(tmp_path):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE channels(channel TEXT, repo TEXT, branch TEXT)")
    connection.execute("CREATE TABLE events(id INTEGER, thread_id INTEGER, type TEXT, data TEXT)")
    connection.execute("INSERT INTO channels VALUES ('alpha', ?, 'dev')", (str(tmp_path / "repo"),))
    yield connection
    connection.close()


def check(db, tmp_path, name, branch, *, actor=ACTOR):
    path = str(tmp_path / "repo" / ".board" / "worktrees" / name)
    check_generated(db, "alpha", TASK, actor, path, 1, Checkout("common", "0" * 40, branch))


@pytest.mark.parametrize("suffix", ["", "-2", "-9"])
def test_unsuffixed_and_suffixed_names_are_accepted(db, tmp_path, suffix):
    name = f"T{TASK}-{ACTOR}{suffix}"
    check(db, tmp_path, name, f"board/{name}")


@pytest.mark.parametrize(("name", "branch"), [
    (f"T{TASK}-{ACTOR}-2", f"board/T{TASK}-{ACTOR}-3"),
    (f"T{TASK}-{ACTOR}-2", f"board/T{TASK}-{ACTOR}"),
    (f"T{TASK}-{ACTOR}", f"board/T{TASK}-{ACTOR}-2"),
    (f"T{TASK}-{ACTOR}-10", f"board/T{TASK}-{ACTOR}-10"),
    (f"T{TASK}-{ACTOR}-1", f"board/T{TASK}-{ACTOR}-1"),
    (f"T{TASK}-{ACTOR}-02", f"board/T{TASK}-{ACTOR}-02"),
    (f"T{TASK}-other-builder", f"board/T{TASK}-other-builder"),
    (f"T{TASK + 1}-{ACTOR}-2", f"board/T{TASK + 1}-{ACTOR}-2"),
])
def test_mismatched_or_out_of_range_names_are_refused(db, tmp_path, name, branch):
    with pytest.raises(WorktreeMismatch):
        check(db, tmp_path, name, branch)


def test_a_symlinked_spelling_is_not_accepted(db, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "repo", target_is_directory=True)
    name = f"T{TASK}-{ACTOR}-2"
    with pytest.raises(WorktreeMismatch):
        check_generated(db, "alpha", TASK, ACTOR, str(link / ".board" / "worktrees" / name), 1,
                        Checkout("common", "0" * 40, f"board/{name}"))


def test_the_server_and_cli_share_the_suffix_bound():
    assert store_repo.MAX_GENERATED_SUFFIX == cli_worktrees._MAX_SUFFIX == 9
