"""An OpenCode agent belongs to the chat it joined from. Only its owner's command moves it to another chat."""

import os
import sys

import pytest

from agent_board import cli
from agent_board.paths import Paths
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_wake_opencode_binding import CHAT, NAME, OTHER_CHAT, _join, _session, _sql, desk  # noqa: F401

THIRD_CHAT = "ses_thirdchat00000Def56"
_BAD_CHATS = ["ses_short", "", [CHAT], "ses_with a space 000000"]


def _new(desk, as_agent=None, unix=True, **change):  # noqa: F811
    """Send a new join as the board command does."""
    repo = Repository.inspect(desk.board.repo)
    body = {"kind": "opencode", "repo": repo.root, "git_dir": repo.git_dir, "channels": [CHANNEL], **change}
    return desk.board.call("POST", "/join", as_agent=as_agent, unix=unix, body={k: v for k, v in body.items() if v is not None})


def _chat_of(desk, name):  # noqa: F811
    return _sql(desk.board, "SELECT opencode_chat FROM agents WHERE name=?", name)[0][0]


def _identity(desk):  # noqa: F811
    """Everything that a join or a resume can change."""
    return [_sql(desk.board, f"SELECT * FROM {table} ORDER BY rowid")
            for table in ("agents", "sessions", "teams", "team_members", "channels", "op_keys", "wake_targets")]


# A new agent.

def test_a_new_agent_belongs_to_the_chat_it_joins_from(desk):  # noqa: F811
    reply = _new(desk, opencode_chat=CHAT)
    assert reply.status == 200, reply.data
    assert _chat_of(desk, reply.data["name"]) == CHAT
    assert CHAT not in str(reply.data)


@pytest.mark.parametrize("name", [None, "opencode-builder"])
def test_a_join_without_a_chat_creates_nothing(desk, name):  # noqa: F811
    before = _identity(desk)
    reply = _new(desk, name=name, channels=["a-new-channel"], op_key="same-key-1")
    assert (reply.status, reply.data["error"], reply.data["reason"]) == (409, "identity_conflict", "no_chat")
    assert _identity(desk) == before


@pytest.mark.parametrize("chat", _BAD_CHATS)
def test_a_join_with_a_malformed_chat_creates_nothing(desk, chat):  # noqa: F811
    before = _identity(desk)
    reply = _new(desk, opencode_chat=chat)
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")
    assert _identity(desk) == before


def test_an_agent_of_another_tool_joins_without_a_chat(desk):  # noqa: F811
    before = _identity(desk)
    reply = _new(desk, kind="codex", opencode_chat=CHAT)
    assert (reply.status, reply.data["error"]) == (400, "invalid_input") and _identity(desk) == before
    reply = _new(desk, kind="codex")
    assert reply.status == 200 and _chat_of(desk, reply.data["name"]) is None


def test_a_helper_belongs_to_its_own_chat(desk):  # noqa: F811
    reply = _new(desk, as_agent=NAME, helper=True, opencode_chat=THIRD_CHAT)
    assert reply.status == 200, reply.data
    assert (_chat_of(desk, reply.data["name"]), _chat_of(desk, NAME)) == (THIRD_CHAT, CHAT)


@pytest.mark.parametrize(("chat", "reason"), [(CHAT, "parent_chat"), (None, "no_chat")])
def test_a_helper_waits_until_its_own_chat_is_known(desk, chat, reason):  # noqa: F811
    before = _identity(desk)
    reply = _new(desk, as_agent=NAME, helper=True, opencode_chat=chat)
    assert (reply.status, reply.data["error"], reply.data["reason"]) == (409, "identity_conflict", reason)
    assert _identity(desk) == before


def test_a_helper_of_a_parent_without_a_chat_waits_too(desk):  # noqa: F811
    _sql(desk.board, "UPDATE agents SET opencode_chat=NULL WHERE name=?", NAME)
    reply = _new(desk, as_agent=NAME, helper=True, opencode_chat=THIRD_CHAT)
    assert (reply.status, reply.data["reason"]) == (409, "parent_chat")


def test_an_opencode_helper_of_another_tools_agent_needs_only_its_own_chat(desk):  # noqa: F811
    reply = _new(desk, as_agent=BUILDER, helper=True, opencode_chat=CHAT)
    assert reply.status == 200 and _chat_of(desk, reply.data["name"]) == CHAT


def test_the_first_start_of_a_channel_creates_no_agent_without_a_chat(desk):  # noqa: F811
    before = _identity(desk)
    repo = Repository.inspect(desk.board.repo)
    body = {"kind": "opencode", "channel": "fresh", "branch": "pilot", "repo": repo.root, "git_dir": repo.git_dir}
    reply = desk.board.call("POST", "/up", unix=True, body=body)
    assert (reply.status, reply.data) == (409, {"error": "identity_conflict", "reason": "no_chat"})
    assert _identity(desk) == before


# The command line.

@pytest.fixture
def run(desk, monkeypatch, capsys):  # noqa: F811
    """Run one board command in the project's folder. ``chat`` is the chat whose shell runs it."""
    monkeypatch.chdir(desk.board.repo)

    def execute(*arguments, chat=None):
        if chat is None:
            monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
        else:
            monkeypatch.setenv("OPENCODE_SESSION_ID", chat)
        monkeypatch.setattr(sys, "argv", ["board", *arguments])
        status = cli.main()
        out, err = capsys.readouterr()
        return status, out, err

    return execute


def test_the_join_command_names_its_own_chat(desk, run):  # noqa: F811
    status, out, err = run("join", "opencode-builder", "--kind", "opencode", "--channel", CHANNEL, chat=THIRD_CHAT)
    assert status == 0, err
    assert _chat_of(desk, "opencode-builder") == THIRD_CHAT
    Paths().save_session(_session(desk.board, NAME))
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    status, out, err = run("--as", selector, "join", "--helper", "--kind", "opencode", "--role", "helper", "--focus", "tests", chat=OTHER_CHAT)
    assert status == 0, err
    assert _chat_of(desk, out.split()[-1].split("@")[0]) == OTHER_CHAT


def test_the_join_command_says_why_it_refuses(desk, run):  # noqa: F811
    before = _identity(desk)
    status, out, err = run("join", "opencode-builder", "--kind", "opencode", "--channel", CHANNEL)
    assert (status, out) == (2, "")
    assert err == ("identity_conflict: An OpenCode agent belongs to one chat, and this call names none. "
                   "Fix: Run it from inside the OpenCode chat. Start the board's tools for OpenCode with board mcp --host opencode.\n")
    Paths().save_session(_session(desk.board, NAME))
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    status, out, err = run("--as", selector, "join", "--helper", "--kind", "opencode", "--role", "helper", "--focus", "tests", chat=CHAT)
    assert (status, out) == (2, "")
    assert err == ("identity_conflict: A helper needs an OpenCode chat of its own. This one is its parent's, or the board does not know the parent's. "
                   "Fix: Run the join in the helper's own chat, with the parent's selector.\n")
    assert _identity(desk) == before


def test_a_join_of_another_tool_sends_what_it_sent_before(desk, run, monkeypatch):  # noqa: F811
    from agent_board.client import Client

    sent, real = [], Client.request
    monkeypatch.setattr(Client, "request", lambda self, method, path, **fields: sent.append((path, fields)) or real(self, method, path, **fields))
    assert run("join", "codex-builder", "--kind", "codex", "--channel", CHANNEL, chat=None)[0] == 0
    assert "opencode_chat" not in dict(sent)["/join"]


# The upgrade.

def test_an_agent_from_before_the_upgrade_has_no_chat(desk):  # noqa: F811
    columns = {row[1]: row[2:5] for row in _sql(desk.board, "PRAGMA table_info(agents)")}
    assert columns["opencode_chat"] == ("TEXT", 0, None)
    assert {_chat_of(desk, name) for name in (BUILDER, COORDINATOR)} == {None}
