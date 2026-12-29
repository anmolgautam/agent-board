"""An OpenCode agent belongs to the chat it joined from. Only its owner's command moves it to another chat."""

from contextlib import closing
import json
import sys

import pytest

from agent_board import cli, window_files
from agent_board.client import Client
from agent_board.errors import BoardError
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_repo import Repository
from agent_board.window import detect_window
from conftest import BUILDER, COORDINATOR, init_committed_git
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_opencode_chat_move import _move
from test_wake_opencode_binding import CHAT, NAME, OTHER_CHAT, _enable, _ready, _session, _sql, desk  # noqa: F401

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
    """Everything that a join or a resume can change. When a session was last seen is left out: every call counts for that."""
    return [_sql(desk.board, "SELECT name,handle,secret_hash,ended_at,end_reason FROM sessions ORDER BY rowid")] + [
        _sql(desk.board, f"SELECT * FROM {table} ORDER BY rowid")
        for table in ("agents", "teams", "team_members", "channels", "op_keys", "wake_targets")]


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


# An agent that exists. Five ways give it a new session, and each asks the same question first.

def _store_way(method, **more):
    def way(desk, chat):  # noqa: F811
        with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
            try:
                session = getattr(store, method)(_session(desk.board, NAME), "opencode", cwd=desk.board.repo, opencode_chat=chat, **more)
            except BoardError as error:
                return error.code, error.details.get("reason"), error.details.get("name")
        return "new session", session.handle

    return way


def _join_way(**more):
    def way(desk, chat):  # noqa: F811
        body = {"name": NAME, "kind": "opencode", "resume": _session(desk.board, NAME).handle, "cwd": str(desk.board.repo), **more}
        return _answer(desk.board.call("POST", "/join", as_agent=NAME, unix=True, body=body if chat is None else {**body, "opencode_chat": chat}))

    return way


def _reclaim_way(desk, chat):  # noqa: F811
    task, claim = _sql(desk.board, "SELECT task_id,id FROM claims WHERE agent=?", NAME)[0]
    body = {"worktree": str(desk.board.repo), "from_claim": f"c-{claim}", **({} if chat is None else {"opencode_chat": chat})}
    reply = desk.board.call("POST", f"/tasks/T{task}/reclaim", as_agent=NAME, unix=True, body=body)
    return _answer(reply, lambda data: data["session"])


def _answer(reply, session=lambda data: data):
    if reply.status == 200:
        return "new session", session(reply.data)["handle"]
    return reply.data["error"], reply.data.get("reason"), reply.data.get("name")


WAYS = {
    "join --resume HANDLE": _join_way(), "join --resume": _join_way(recover=True),
    "resume": _store_way("resume"), "recover": _store_way("recover"), "reclaim": _reclaim_way,
}


@pytest.fixture
def quiet(desk):  # noqa: F811
    """The agent has been silent, and it holds a claim that ran out."""
    init_committed_git(desk.board.repo)
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
        task = store.create_task(COORDINATOR, CHANNEL, "Work in one checkout", team="claude", builder=NAME).task_id
        store.claim(NAME, task, worktree=desk.board.repo)
        desk.board.clock.advance(601)
        store.expire_due()
    return desk


def _owner_moves(desk, chat):  # noqa: F811
    shown = _move(desk, agent=NAME, to=chat)[1]
    assert _move(desk, agent=NAME, to=chat, request=shown["request"])[0] == 200


def _everything(desk):  # noqa: F811
    return _identity(desk) + [_sql(desk.board, f"SELECT * FROM {table} ORDER BY rowid") for table in ("claims", "tasks", "events", "wake_dispatch")]


@pytest.mark.parametrize("wake", ["none", "pending", "verified"])
@pytest.mark.parametrize(("chat", "reason"), [(OTHER_CHAT, "other_chat"), (None, "no_chat")])
@pytest.mark.parametrize("way", WAYS)
def test_only_the_agents_own_chat_gets_its_session(quiet, way, chat, reason, wake):
    if wake != "none":
        (_enable if wake == "pending" else _ready)(quiet)
        quiet.board.clock.advance(200)
    before = _everything(quiet)
    assert WAYS[way](quiet, chat) == ("identity_conflict", reason, NAME if reason == "other_chat" else None)
    assert _everything(quiet) == before


@pytest.mark.parametrize("wake", ["none", "pending", "verified"])
@pytest.mark.parametrize("way", WAYS)
def test_the_agents_own_chat_gets_its_session(quiet, way, wake):
    if wake != "none":
        (_enable if wake == "pending" else _ready)(quiet)
        quiet.board.clock.advance(200)
    old = _session(quiet.board, NAME).handle
    outcome, handle = WAYS[way](quiet, CHAT)
    # A chat whose wake is open keeps its session when it joins again, because a new one would end that wake.
    kept = wake != "none" and way.startswith("join")
    assert (outcome, handle == old) == ("new session", kept)
    assert _chat_of(quiet, NAME) == CHAT


@pytest.mark.parametrize("way", WAYS)
def test_an_agent_without_a_chat_waits_for_the_owner(quiet, way):
    _sql(quiet.board, "UPDATE agents SET opencode_chat=NULL WHERE name=?", NAME)
    before = _everything(quiet)
    assert WAYS[way](quiet, CHAT) == ("identity_conflict", "other_chat", NAME)
    assert _everything(quiet) == before


@pytest.mark.parametrize("way", WAYS)
def test_the_owners_move_decides_who_gets_the_session(quiet, way):
    _ready(quiet)
    quiet.board.clock.advance(200)
    _owner_moves(quiet, OTHER_CHAT)
    before = _everything(quiet)
    assert WAYS[way](quiet, CHAT) == ("identity_conflict", "other_chat", NAME) and _everything(quiet) == before
    old = _session(quiet.board, NAME).handle
    outcome, handle = WAYS[way](quiet, OTHER_CHAT)
    assert outcome == "new session" and handle != old


@pytest.mark.parametrize("way", ["resume", "recover", "reclaim"])
def test_a_malformed_chat_gets_nothing(quiet, way):
    before = _everything(quiet)
    assert WAYS[way](quiet, "ses_short")[0] == "invalid_input" and _everything(quiet) == before


@pytest.mark.parametrize("wake", ["none", "pending", "verified"])
def test_another_chat_cannot_ask_to_be_woken_for_the_agent(desk, wake):  # noqa: F811
    if wake != "none":
        (_enable if wake == "pending" else _ready)(desk)
    before, desk.host.looks[:] = _everything(desk), []
    for chat in (OTHER_CHAT, THIRD_CHAT):
        assert _enable(desk, chat=chat) == (409, {"error": "identity_conflict", "reason": "other_chat", "name": NAME})
    assert _everything(desk) == before and desk.host.looks == []


def test_a_move_during_a_slow_wake_request_refuses_it(desk):  # noqa: F811
    desk.host.during = lambda: _sql(desk.board, "UPDATE agents SET opencode_chat=? WHERE name=?", OTHER_CHAT, NAME)
    assert _enable(desk) == (409, {"error": "identity_conflict", "reason": "other_chat", "name": NAME})
    assert _sql(desk.board, "SELECT * FROM wake_targets WHERE agent=?", NAME) == []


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


def _refusal(chat):
    return (f"identity_conflict: {NAME} does not belong to this OpenCode chat, so nothing changed. "
            f"Fix: To move it here, show your owner this line: board wake move {NAME} --to {chat}\n")


_COMMANDS = {
    "join --resume HANDLE": ("join", NAME, "--resume", "HANDLE", "--kind", "opencode"),
    "join --resume": ("join", NAME, "--resume", "--kind", "opencode"),
    "task reclaim": ("task", "reclaim", "TASK"), "task claim": ("task", "claim", "TASK"),
}


@pytest.mark.parametrize("command", _COMMANDS)
def test_each_command_names_its_chat_and_prints_the_owners_line(quiet, run, command):
    old = _session(quiet.board, NAME)
    Paths().save_session(old)
    selector, (task,) = f"{NAME}@{old.handle}", _sql(quiet.board, "SELECT task_id FROM claims WHERE agent=?", NAME)[0]
    words = tuple({"HANDLE": old.handle, "TASK": f"T{task}"}.get(word, word) for word in _COMMANDS[command])
    window_files.bind_primary(Paths(), detect_window({"OPENCODE_SESSION_ID": CHAT}).key, "board", selector)
    if words[0] == "task":
        words = ("--as", selector, *words)
    _owner_moves(quiet, OTHER_CHAT)
    before = _everything(quiet)
    assert run(*words, chat=CHAT) == (2, "", _refusal(CHAT))
    status, out, err = run("--json", *words, chat=CHAT)
    assert (status, out) == (2, "") and json.loads(err) == {
        "error": "identity_conflict", "reason": "other_chat", "message": _refusal(CHAT).strip()}
    if command != "join --resume":  # Without a chat id this shell has no window, so nothing is even sent.
        status, out, err = run(*words)
        assert (status, out) == (2, "") and "Run it from inside the OpenCode chat." in err
    assert _everything(quiet) == before
    _owner_moves(quiet, CHAT)
    status, out, err = run(*words, chat=CHAT)
    assert status == 0, err
    (handle,), = _sql(quiet.board, "SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", NAME)
    assert handle != old.handle and f"{NAME}@{handle}" in out


def test_the_wake_command_of_another_chat_prints_the_owners_line(desk, run):  # noqa: F811
    Paths().save_session(_session(desk.board, NAME))
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    before = _everything(desk)
    assert run("--as", selector, "wake", "enable", "--opencode", chat=OTHER_CHAT) == (2, "", _refusal(OTHER_CHAT))
    assert _everything(desk) == before


@pytest.mark.parametrize("command", ["task reclaim", "task claim"])
def test_a_reclaim_of_another_tool_sends_what_it_sent_before(desk, run, monkeypatch, command):  # noqa: F811
    init_committed_git(desk.board.repo)
    (team,), = _sql(desk.board, "SELECT team FROM team_members WHERE agent=?", BUILDER)
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
        task = store.create_task(COORDINATOR, CHANNEL, "Work in one checkout", builder=BUILDER, team=team).task_id
        store.claim(BUILDER, task, worktree=desk.board.repo)
        desk.board.clock.advance(601)
        store.expire_due()
    Paths().save_session(_session(desk.board, BUILDER))
    sent, real = [], Client.request
    monkeypatch.setattr(Client, "request", lambda self, method, path, **fields: sent.append((path, fields)) or real(self, method, path, **fields))
    status, _, err = run("--as", desk.board.tokens[BUILDER].split(".", 1)[0], *command.split(), task, chat=OTHER_CHAT)
    assert status == 0, err
    assert "opencode_chat" not in {key for path, fields in sent if path.endswith("/reclaim") for key, value in fields.items() if value is not None}
    assert any(path.endswith("/reclaim") for path, _ in sent)


def test_a_join_of_another_tool_sends_what_it_sent_before(desk, run, monkeypatch):  # noqa: F811
    sent, real = [], Client.request
    monkeypatch.setattr(Client, "request", lambda self, method, path, **fields: sent.append((path, fields)) or real(self, method, path, **fields))
    assert run("join", "codex-builder", "--kind", "codex", "--channel", CHANNEL, chat=None)[0] == 0
    assert dict(sent)["/join"].get("opencode_chat") is None


# The upgrade.

def test_an_agent_from_before_the_upgrade_has_no_chat(desk):  # noqa: F811
    columns = {row[1]: row[2:5] for row in _sql(desk.board, "PRAGMA table_info(agents)")}
    assert columns["opencode_chat"] == ("TEXT", 0, None)
    assert {_chat_of(desk, name) for name in (BUILDER, COORDINATOR)} == {None}
