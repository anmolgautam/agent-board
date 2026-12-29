"""A chat in the wrong folder learns where its channel lives and gets its own join command back."""

from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from agent_board import wrong_folder
from agent_board.client import Client
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, add_worktree, init_committed_git
from helpers_server import CHANNEL, http_board  # noqa: F401 -- fixtures
from mcp_harness import mcp_board  # noqa: F401 -- fixture
from test_cli import BOARD, cli  # noqa: F401 -- fixture
from test_join_cli import invoke, join
from test_repo_attach import attach, selector

_ASK = ("--kind", "opencode", "--role", "reviewer", "--focus", "docs", "--channel", "fresh")
_RETRY = "env -u BOARD_AS board join --kind opencode --role reviewer --focus docs --channel fresh"
_CHAT = "ses_firstchat00000Aab12"  # An OpenCode agent joins from inside its chat.
_PLAIN = ("wrong_repo: Use a checkout of the channel's repository. "
          "If the channel has no folder yet, ask its lead to link one.")


def _checkout(path):
    init_committed_git(path)
    return path.resolve()


@pytest.fixture
def elsewhere(tmp_path):
    return _checkout(tmp_path / "elsewhere")


def _bind(folder, channel="fresh"):
    join("join", "codex-builder-first", "--kind", "codex", "--channel", channel, cwd=folder)


def _folderless(board, channel, *, lead=None):
    with closing(Store(board.database, clock=board.clock)) as store, store._write():
        store._db.execute("INSERT INTO channels(channel,lead) VALUES (?,?)", (channel, lead))


def _unlink(board, *, lead):
    """Model a channel whose agents joined before any folder was linked."""
    with closing(Store(board.database, clock=board.clock)) as store, store._write():
        store._db.execute("UPDATE channels SET repo=NULL, git_dir=NULL, branch=NULL, lead=? WHERE channel=?", (lead, CHANNEL))


def _wrong(chat, home, retry=_RETRY, channel="fresh"):
    return (f"wrong_repo: This chat is in {chat}. Channel {channel} uses {home}. "
            f"From a checkout of that repository, {'retry: ' + retry if retry else 'run the same command again.'}")


def _shell(command, cwd):
    """Run printed text as a user would: in a shell that has this test's board on its PATH."""
    env = {**os.environ, "PATH": f"{BOARD.parent}{os.pathsep}{os.environ['PATH']}", "BOARD_AS": "stale@1111", "OPENCODE_SESSION_ID": _CHAT}
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT"):
        env.pop(name, None)
    return subprocess.run(["bash", "-c", command], cwd=cwd, env=env, capture_output=True, text=True, timeout=10)


def _mcp_join(board, cwd, **fields):
    args = {"mode": "new", "kind": "opencode", "role": "reviewer", "channel": "fresh", **fields}
    return board.spawn(cwd=cwd).call("board_join", args)


def test_the_refusal_names_both_folders_and_the_command_to_repeat(http_board, elsewhere):
    _bind(http_board.repo)
    refused = invoke("join", *_ASK, cwd=elsewhere)
    assert (refused.returncode, refused.stdout) == (3, "")
    assert refused.stderr == _wrong(elsewhere, http_board.repo.resolve()) + "\n"
    reply = json.loads(invoke("--json", "join", *_ASK, cwd=elsewhere).stderr)
    assert reply == {"error": "wrong_repo", "reason": None, "message": refused.stderr.rstrip("\n")}


def test_the_printed_command_joins_from_the_linked_folder(http_board, elsewhere):
    _bind(http_board.repo)
    refused = invoke("join", *_ASK, cwd=elsewhere)
    again = _shell(refused.stderr.partition("retry: ")[2], http_board.repo)
    assert again.returncode == 0, again.stderr
    assert again.stdout.startswith("board --as opencode-reviewer-docs@")


def test_the_command_keeps_every_argument_and_quotes_it(http_board, elsewhere):
    _bind(http_board.repo, "two words; id")
    refused = invoke("join", "amp-builder", "--kind", "other", "--tool", "amp", "--team", "a'b", "--board", "two words; id",
                     cwd=elsewhere)
    retry = refused.stderr.rstrip("\n").partition("retry: ")[2]
    assert shlex.split(retry) == ["env", "-u", "BOARD_AS", "board", "join", "amp-builder", "--kind", "other", "--tool", "amp",
                                  "--team", "a'b", "--channel", "two words; id"]


def test_a_detected_kind_and_a_default_channel_stay_unwritten(http_board, elsewhere):
    _bind(http_board.repo, "general")
    refused = invoke("join", "--kind", "grok", "--role", "builder", cwd=elsewhere)
    assert refused.stderr.endswith("retry: env -u BOARD_AS board join --kind grok --role builder\n")
    assert "Channel general uses" in refused.stderr


def test_a_helper_join_keeps_its_parent(http_board, elsewhere):
    parent = selector(http_board, COORDINATOR)
    refused = invoke("--as", parent, "join", "--helper", "--kind", "codex", "--role", "builder", cwd=elsewhere)
    assert refused.returncode == 3
    assert refused.stderr.endswith(f"retry: board --as {parent} join --helper --kind codex --role builder\n")


@pytest.mark.parametrize("name", ["two words", "it's \"here\"", "new\nline", "$(id) `id` ; id", "back\\slash\ttab"])
def test_a_folder_name_is_quoted_data_on_one_line(http_board, tmp_path, name):
    home, chat = _checkout(tmp_path / "home" / name), _checkout(tmp_path / "chat" / name)
    _bind(home)
    refused = invoke("join", *_ASK, cwd=chat)
    assert refused.returncode == 3 and refused.stderr.count("\n") == 1
    line = refused.stderr.rstrip("\n")
    chat_word, _, rest = line.removeprefix("wrong_repo: This chat is in ").partition(". Channel fresh uses ")
    home_word = rest.partition(". From a checkout of that repository, retry: ")[0]
    for word, folder in ((chat_word, chat), (home_word, home)):
        assert _shell(f"printf %s {word}", tmp_path).stdout == str(folder)


def test_a_worktree_of_the_linked_repository_is_accepted(mcp_board, http_board, tmp_path):
    _bind(http_board.repo)
    worktree = add_worktree(http_board.repo, tmp_path / "another worktree")
    assert invoke("join", *_ASK, cwd=worktree, chat=_CHAT).returncode == 0
    assert _mcp_join(mcp_board, worktree, kind="grok").ok


def test_a_clone_of_the_linked_repository_is_refused(http_board, tmp_path):
    _bind(http_board.repo)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(http_board.repo), str(clone)], check=True, timeout=10)
    refused = invoke("join", *_ASK, cwd=clone)
    assert refused.stderr == _wrong(clone.resolve(), http_board.repo.resolve()) + "\n"


def _missing(home):
    return (f"wrong_repo: The linked checkout for fresh is unavailable at {home}. "
            "Put the folder back there, or open an existing worktree of that repository.")


@pytest.mark.parametrize("left", ["nothing", "an empty folder"])
def test_a_missing_linked_folder_is_said_plainly(mcp_board, http_board, elsewhere, tmp_path, left):
    home = _checkout(tmp_path / "gone")
    _bind(home)
    shutil.rmtree(home)
    if left == "an empty folder":
        home.mkdir()
    refused = invoke("join", *_ASK, cwd=elsewhere)
    assert refused.returncode == 3 and refused.stderr == _missing(home) + "\n"
    assert _mcp_join(mcp_board, elsewhere).payload["fix"] == _missing(home)


def test_a_linked_worktree_whose_repository_is_gone_is_unavailable(http_board, elsewhere, tmp_path):
    main = _checkout(tmp_path / "main")
    home = add_worktree(main, tmp_path / "linked")
    _bind(home)
    shutil.rmtree(main)
    assert invoke("join", *_ASK, cwd=elsewhere).stderr == _missing(home) + "\n"


def test_another_repository_at_the_linked_path_is_not_offered_again(http_board, tmp_path):
    main = _checkout(tmp_path / "main")
    home = add_worktree(main, tmp_path / "linked")
    _bind(home)
    shutil.rmtree(home)
    _checkout(home)
    assert invoke("join", *_ASK, cwd=home).stderr == _missing(home) + "\n"


def test_a_channel_without_a_folder_sends_others_to_its_lead(mcp_board, http_board):
    _folderless(http_board, "fresh")
    refused = invoke("join", *_ASK, cwd=http_board.repo)
    expected = (f"wrong_repo: This chat is in {http_board.repo.resolve()}. Channel fresh has no folder yet. "
                "Ask its lead to link one, then retry: ")
    assert refused.returncode == 3 and refused.stderr == expected + _RETRY + "\n"
    fix = _mcp_join(mcp_board, http_board.repo)
    assert fix.payload["fix"] == expected + "env -u BOARD_AS board join --kind opencode --role reviewer --channel fresh"
    assert "repo attach" not in refused.stderr + str(fix.payload)


def test_only_the_lead_of_a_channel_without_a_folder_hears_of_repo_attach(http_board):
    _unlink(http_board, lead=COORDINATOR)
    ask = ("join", "--helper", "--kind", "codex", "--role", "builder")
    lead, other = selector(http_board, COORDINATOR), selector(http_board, BUILDER)
    refused = invoke("--as", lead, *ask, cwd=http_board.repo)
    assert refused.stderr == (
        f"wrong_repo: This chat is in {http_board.repo.resolve()}. Channel '{CHANNEL}' has no folder yet. You lead it: ask the owner "
        f"to run board --as LEAD@HANDLE repo attach --branch B --channel '{CHANNEL}' in the project folder, "
        f"then retry: board --as {lead} join --helper --kind codex --role builder\n")
    refused = invoke("--as", other, *ask, cwd=http_board.repo)
    assert "has no folder yet. Ask its lead to link one" in refused.stderr and "repo attach" not in refused.stderr


def test_an_unknown_channel_shows_no_folder(mcp_board, http_board, elsewhere):
    # A new channel name starts a channel in the chat's own folder. A helper cannot leave its parent's channel.
    joined = invoke("join", "--kind", "opencode", "--role", "builder", "--channel", "unknown", cwd=elsewhere, chat=_CHAT)
    assert joined.returncode == 0
    parent = selector(http_board, COORDINATOR)
    refused = invoke("--as", parent, "join", "--helper", "--kind", "codex", "--role", "builder", "--channel", "nowhere", cwd=elsewhere)
    assert refused.returncode == 3 and refused.stderr.startswith("not_allowed")
    home = str(http_board.repo.resolve())
    assert home not in joined.stdout + joined.stderr + refused.stderr
    assert home not in str(_mcp_join(mcp_board, elsewhere, channel="unknown-too").payload)


def test_only_the_folder_of_the_asked_channel_is_shown(http_board, elsewhere, tmp_path):
    other = _checkout(tmp_path / "private")
    _bind(http_board.repo)
    join("join", "codex-builder-other", "--kind", "codex", "--channel", "other", cwd=other)
    assert str(other) not in invoke("join", *_ASK, cwd=elsewhere).stderr


def test_the_built_in_tools_say_the_same_as_the_cli(mcp_board, elsewhere):
    _bind(mcp_board.repo)
    ask = ("--kind", "opencode", "--role", "reviewer", "--team", "docs team", "--channel", "fresh")
    said = invoke("join", *ask, cwd=elsewhere).stderr.rstrip("\n")
    reply = _mcp_join(mcp_board, elsewhere, team="docs team")
    assert reply.error == "wrong_repo" and reply.payload["fix"] == said
    assert said.endswith("board join --kind opencode --role reviewer --team 'docs team' --channel fresh")


def test_a_built_in_helper_join_keeps_its_parent(mcp_board, elsewhere):
    parent = mcp_board.spawn().join(channel="fresh")["resume"]
    child = mcp_board.spawn(cwd=elsewhere)
    child.call("board_join", {"mode": "resume", "kind": "codex", "name": parent["name"], "handle": parent["handle"]})
    held = child.call("board_status", {})
    assert held.ok
    reply = child.call("board_join", {"mode": "helper", "as": parent["name"], "kind": "codex", "role": "builder", "channel": "fresh"})
    assert reply.error == "wrong_repo"
    retry = shlex.split(reply.payload["fix"].partition("retry: ")[2])
    assert retry[:2] == ["board", "--as"] and retry[2].startswith(parent["name"] + "@")
    assert retry[3:] == ["join", "--helper", "--kind", "codex", "--role", "builder", "--channel", "fresh"]


def test_attaching_another_folder_names_both_and_no_attach(http_board, elsewhere):
    assert attach(http_board, COORDINATOR, "--branch", "working").returncode == 0
    refused = attach(http_board, COORDINATOR, "--branch", "working", cwd=elsewhere, as_json=False)
    assert refused.returncode == 3
    assert refused.stderr == _wrong(elsewhere, http_board.repo.resolve(), None, f"'{CHANNEL}'") + "\n"


@pytest.mark.parametrize("fields", [
    {}, {"channel": 7}, {"channel": "x", "folder": ["a"], "channel_folder": "/b"}, {"folder": "/a", "channel_folder": "/b"},
    {"channel": "x", "folder": "/a", "channel_folder": 3}, {"channel": "x" * 5000, "folder": "/a", "channel_folder": None},
    {"channel": "x", "folder": "/\ud800", "channel_folder": "/b"},
])
def test_a_malformed_reply_falls_back_to_the_plain_refusal(fields):
    error = Client._domain_error(Client.__new__(Client), {"error": "wrong_repo", **fields})
    assert error.code == "wrong_repo" and error.details == {}
    assert wrong_folder.line(error.details, "board join") == _PLAIN


def test_a_reply_from_an_older_board_is_still_understood():
    error = Client._domain_error(Client.__new__(Client), {
        "error": "wrong_repo", "channel": "fresh", "folder": "/a", "channel_folder": "/b", "missing": "yes"})
    assert wrong_folder.line(error.details, _RETRY) == _wrong("/a", "/b")


def test_a_value_that_starts_with_a_dash_stays_a_value():
    assert wrong_folder.join_command(kind="codex", channels=["-x y"]) == "env -u BOARD_AS board join --kind codex --channel='-x y'"


def test_a_folder_the_board_may_not_read_is_not_called_missing(monkeypatch):
    def denied(path):
        raise PermissionError(path)

    monkeypatch.setattr(wrong_folder.os, "stat", denied)
    assert wrong_folder._gone(Path("/somewhere")) is False


@pytest.mark.parametrize("name", ["src", "two\nlines"])
def test_a_folder_that_is_no_checkout_root_is_named(mcp_board, http_board, tmp_path, name):
    inside, outside = http_board.repo / name, tmp_path / name
    for chat in (inside, outside):
        chat.mkdir()
        refused = invoke("join", *_ASK, cwd=chat)
        assert refused.returncode == 3 and refused.stderr.count("\n") == 1
        line = refused.stderr.rstrip("\n")
        word = line.removeprefix("not_git_root ").partition(" is not the root of a Git checkout. ")[0]
        assert _shell(f"printf %s {word}", tmp_path).stdout == str(chat.resolve())
        assert _mcp_join(mcp_board, chat).payload["fix"] == line


def test_the_named_folder_is_the_worktree_that_was_asked_for(cli, http_board):  # noqa: F811
    task, nested = http_board.create()["task_id"], cli.worktree / "src"
    nested.mkdir()
    refused = cli.call(BUILDER, "task", "claim", task, "--worktree", str(nested))
    assert refused.stderr.startswith(f"not_git_root {nested.resolve()} is not the root of a Git checkout. ")


def test_the_skill_tells_the_agent_to_repair_a_wrong_folder_itself():
    root = Path(__file__).resolve().parents[1]
    skill = (root / "skills/agent-board/SKILL.md").read_text()
    assert ("Open a chat in FOLDER and paste: Use the Agent Board skill in FOLDER. Join channel CHANNEL as ROLE.") in skill
    row = next(line for line in (root / "skills/agent-board/references/commands.md").read_text().splitlines()
               if line.startswith("| `wrong_repo` |"))
    assert "retry once" in row and "do not ask" in row.lower() and "repo attach" not in row
