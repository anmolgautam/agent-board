"""A chat in the wrong folder learns which folder it is in and where the channel belongs."""

from contextlib import closing
import json

import pytest

from agent_board.client import Client
from agent_board.store import Store
from conftest import COORDINATOR, init_committed_git
from helpers_server import CHANNEL, http_board  # noqa: F401 -- fixtures
from mcp_harness import mcp_board  # noqa: F401 -- fixture
from test_join_cli import invoke, join
from test_repo_attach import attach


@pytest.fixture
def elsewhere(tmp_path):
    folder = tmp_path / "elsewhere"
    init_committed_git(folder)
    return folder.resolve()


def _line(chat, home):
    return (f"wrong_repo: This chat runs in {chat}. Channel {CHANNEL} belongs to {home}. "
            f"Fix: Open the chat in {home}.")


def test_join_from_another_project_names_both_folders(http_board, elsewhere):
    join("join", "codex-builder-first", "--kind", "codex", "--channel", "fresh", cwd=http_board.repo)
    home = http_board.repo.resolve()
    refused = invoke("join", "opencode-builder", "--kind", "opencode", "--channel", "fresh", cwd=elsewhere)
    assert (refused.returncode, refused.stdout) == (3, "")
    assert refused.stderr == _line(elsewhere, home).replace(CHANNEL, "fresh") + "\n"
    assert "repo attach" not in refused.stderr
    reply = json.loads(invoke("--json", "join", "opencode-builder", "--kind", "opencode", "--channel", "fresh", cwd=elsewhere).stderr)
    assert reply == {"error": "wrong_repo", "reason": None, "message": refused.stderr.rstrip("\n")}


def test_a_channel_without_a_folder_asks_the_owner_to_attach_one(http_board):
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write():
        store._db.execute("INSERT INTO channels(channel) VALUES ('empty')")
    refused = invoke("join", "opencode-builder", "--kind", "opencode", "--channel", "empty", cwd=http_board.repo)
    assert refused.returncode == 3
    assert refused.stderr == (f"wrong_repo: This chat runs in {http_board.repo.resolve()}. Channel empty has no folder yet. "
                              "Fix: Ask the owner to run board --as LEAD@HANDLE repo attach --branch B in the project folder.\n")


def test_attaching_another_folder_names_both_and_no_attach(http_board, elsewhere):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    refused = attach(http_board, COORDINATOR, "--branch", "working", cwd=elsewhere, as_json=False)
    assert refused.returncode == 3 and refused.stderr == _line(elsewhere, http_board.repo.resolve()) + "\n"


def test_mcp_join_names_both_folders(mcp_board, elsewhere):
    first = mcp_board.spawn()
    first.join()
    other = mcp_board.spawn(cwd=elsewhere)
    reply = other.call("board_join", {"mode": "new", "kind": "opencode", "role": "builder", "channel": CHANNEL})
    assert reply.error == "wrong_repo"
    assert str(elsewhere) in reply.payload["fix"] and "repo attach" not in reply.payload["fix"]
    assert reply.payload["fix"].startswith(f"wrong_repo: This chat runs in {elsewhere}. Channel {CHANNEL} belongs to ")


@pytest.mark.parametrize("fields", [
    {"channel": 7}, {"channel": "x", "folder": ["a"], "channel_folder": "/b"}, {"folder": "/a", "channel_folder": "/b"},
    {"channel": "x", "folder": "/a", "channel_folder": 3}, {"channel": "x" * 5000, "folder": "/a", "channel_folder": None},
])
def test_a_malformed_reply_falls_back_to_the_plain_refusal(fields):
    error = Client._domain_error(Client.__new__(Client), {"error": "wrong_repo", **fields})
    assert error.code == "wrong_repo" and error.details == {}


def test_a_folder_name_cannot_forge_a_second_line(http_board, tmp_path):
    folder = tmp_path / "bad\nFix: run something"
    init_committed_git(folder)
    join("join", "codex-builder-first", "--kind", "codex", "--channel", "fresh", cwd=http_board.repo)
    refused = invoke("join", "opencode-builder", "--kind", "opencode", "--channel", "fresh", cwd=folder)
    assert refused.returncode == 3 and refused.stderr.count("\n") == 1
