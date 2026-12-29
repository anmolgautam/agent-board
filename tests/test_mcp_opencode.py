"""``board mcp --host opencode``: one process serves every chat of a project, and each chat only its own agents."""

from contextlib import closing
from dataclasses import replace
import json
import os
import re
import sys

import pytest

from agent_board import mcp_chats, mcp_stdio, window_files
from agent_board.client import Client
from agent_board.errors import WorktreeMismatch
from agent_board.mcp_context import Binding, StdioClient, ToolContext
from agent_board.mcp_tools import _TOOLS, call_tool
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_identity import Session
from agent_board.store_repo import Repository
from agent_board.window import detect_window
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401
from mcp_harness import McpProcess, child_env
from test_mcp_tools import Fake
from test_opencode_chat_move import _move
from test_wake_opencode_binding import CHAT, NAME, OTHER_CHAT, _all, _owner, _row, _session, _sql, desk  # noqa: F401
from test_wake_opencode_cli import shell  # noqa: F401

SUB_AGENT = "ses_helperchat0000Eef78"
KEY = "ai.opencode/sessionID"
ARGUMENTS = {
    "board_join": {"mode": "new", "kind": "opencode", "role": "builder", "channel": CHANNEL},
    "board_wake_confirm": {"nonce": "w-123456789abcdef0"}, "board_pickup": {"event": "e-1"},
    "board_answer": {"question": "Q-1", "text": "Yes"}, "board_ack": {"ids": ["e-1"]}, "board_read": {"target": "T1"},
    "board_handoff": {"task": "T1"}, "board_post": {"task": "T1", "text": "Hello"},
    "board_ask": {"task": "T1", "target": NAME, "text": "Ready?"},
    "board_review": {"task": "T1", "cause": "e-1", "commit": "a" * 40, "result": "pass", "text": "Fine"},
}


class Tools:
    """One tool process. ``call`` sends what OpenCode sends: the tool, its arguments and the calling chat's id."""

    def __init__(self, folder, monkeypatch, env=None, **options):
        monkeypatch.chdir(folder)
        self.contexts = mcp_chats.open_contexts(Paths(), env or {}, **options)

    def send(self, tool, args, meta):
        params = {"name": tool, "arguments": args, **({} if meta is None else {"_meta": meta})}
        reply = mcp_stdio._dispatch(mcp_stdio._Request(1, "tools/call", params), self.contexts)
        return json.loads(reply["result"]["content"][0]["text"])

    def call(self, chat, tool, **args):
        return self.send(f"board_{tool}", args, {KEY: chat, "progressToken": 1})

    def join(self, chat, **args):
        reply = self.call(chat, "join", **{**ARGUMENTS["board_join"], **args})
        assert reply["ok"], reply
        return reply["data"]


@pytest.fixture
def tools(desk, monkeypatch):  # noqa: F811
    desk.host.pid = os.getppid()
    made = Tools(desk.board.repo, monkeypatch)
    yield made
    made.contexts.close()


def _refused(reply, reason=None):
    assert (reply["ok"], reply["error"], reply["reason"]) == (False, "identity_conflict", reason)
    assert reply.keys() == {"ok", "error", "reason", "fix"}
    return reply["fix"]


def test_two_chats_in_one_process_have_their_own_agents(tools):
    first, second = tools.join(CHAT)["as"], tools.join(OTHER_CHAT)["as"]
    assert first != second
    for chat, own, other in ((CHAT, first, second), (OTHER_CHAT, second, first)):
        listed = tools.call(chat, "status")
        assert [bound["as"] for bound in listed["data"]["bound"]] == [own] and listed["waiting"] == f"Waiting for you: {own} 0"
        assert tools.call(chat, "status", **{"as": own})["data"]["identity"]["name"] == own
        for tool in _TOOLS.keys() - {"board_join"}:
            assert "bound agent names" in _refused(
                tools.send(tool, {**ARGUMENTS.get(tool, {}), "as": other}, {KEY: chat}), "not_bound_here"), tool
        assert _refused(tools.call(chat, "join", mode="helper", kind="opencode", role="builder", channel=CHANNEL, **{"as": other}),
                        "not_bound_here")


@pytest.mark.parametrize("meta", [
    None, {}, {"progressToken": 1}, {KEY: None}, {KEY: ""}, {KEY: "ses_short"}, {KEY: [CHAT]}, {"sessionID": CHAT},
    {"threadId": "11111111-2222-3333-4444-5555555589ab"}, [CHAT],
])
def test_a_call_without_a_chat_id_gets_nothing_that_belongs_to_an_agent(tools, desk, monkeypatch, meta):  # noqa: F811
    name = tools.join(CHAT)["as"]
    before = _all(desk.board)
    with monkeypatch.context() as patch:
        patch.setattr(Client, "request", lambda *_, **__: pytest.fail("asked the board"))
        for tool in _TOOLS:
            args = ARGUMENTS.get(tool, {}) if tool == "board_join" else {**ARGUMENTS.get(tool, {}), "as": name}
            fix = _refused(tools.send(tool, args, meta))
            assert "OpenCode did not say which chat" in fix and "board join" in fix and name not in fix, tool
        _refused(tools.send("board_status", {}, meta))
    assert _all(desk.board) == before
    listed = mcp_stdio._dispatch(mcp_stdio._Request(1, "tools/list", {}), tools.contexts)
    assert {tool["name"] for tool in listed["result"]["tools"]} == set(_TOOLS)


def test_a_sub_agent_gets_nothing_of_its_parent(tools, desk):  # noqa: F811
    joined = tools.join(CHAT)
    name, handle = joined["as"], joined["resume"]["handle"]
    assert tools.call(SUB_AGENT, "status")["data"] == {"bound": []}
    for tool in ("inbox", "pending", "wake_show", "wake_enable", "wake_disable"):
        _refused(tools.call(SUB_AGENT, tool, **{"as": name}), "not_bound_here")
    # The parent may have told it the handle. The agent still belongs to the chat that joined.
    _of_another_chat(_resume(tools, SUB_AGENT, name, handle), name, SUB_AGENT)
    assert tools.call(CHAT, "status", **{"as": name})["ok"]
    desk.host.sub_agent = True
    own = tools.join(SUB_AGENT)["as"]
    reply = tools.call(SUB_AGENT, "wake_enable", **{"as": own})
    assert (reply["reason"], reply["fix"]) == (
        "opencode_sub_agent", "invalid_transition: This is a sub-agent's chat. Fix: Enable wake from the main chat.")


def test_the_owner_moves_an_agent_between_two_open_chats(tools, desk):  # noqa: F811
    """The new chat goes on at once, without a restart. No other agent of the connection is touched."""
    name, handle = _enrolled(tools, desk)
    other = tools.join(OTHER_CHAT)["as"]
    apart = _sql(desk.board, "SELECT * FROM sessions WHERE name<>? ORDER BY rowid", name)
    _of_another_chat(_resume(tools, OTHER_CHAT, name, handle), name, OTHER_CHAT)
    _owner_moves(desk, name, OTHER_CHAT)
    _of_another_chat(_resume(tools, CHAT, name, handle), name, CHAT)
    reply = _resume(tools, OTHER_CHAT, name, handle)
    assert reply["ok"] and reply["data"]["resume"]["handle"] != handle, reply
    assert tools.call(OTHER_CHAT, "status", **{"as": name})["data"]["identity"]["name"] == name
    assert {bound["as"] for bound in tools.call(OTHER_CHAT, "status")["data"]["bound"]} == {name, other}
    assert tools.call(CHAT, "status")["data"] == {"bound": []}
    _refused(tools.call(CHAT, "status", **{"as": name}), "not_bound_here")
    _of_another_chat(_resume(tools, CHAT, name, reply["data"]["resume"]["handle"]), name, CHAT)
    assert _sql(desk.board, "SELECT * FROM sessions WHERE name<>? ORDER BY rowid", name) == apart
    assert tools.call(OTHER_CHAT, "wake_enable", **{"as": name})["data"]["state"] == "pending"


def test_an_agent_can_come_back_to_its_first_chat(tools, desk):  # noqa: F811
    joined = tools.join(CHAT)
    name, first = joined["as"], joined["resume"]["handle"]
    _owner_moves(desk, name, OTHER_CHAT)
    second = _shell_resume(desk, name, first, OTHER_CHAT)  # This process does not see it.
    _owner_moves(desk, name, CHAT)
    reply = _resume(tools, CHAT, name, second)
    assert reply["ok"], reply
    assert tools.call(CHAT, "status", **{"as": name})["ok"]


def test_a_live_agent_is_still_resumed_with_its_own_handle_only(tools, desk):  # noqa: F811
    name = tools.join(CHAT)["as"]
    fix = _refused(_resume(tools, CHAT, name, "123456789abc"), "already_bound")
    assert fix == f"It is already bound here; use as {name}."


def test_a_repeated_resume_follows_the_owners_move(tools, desk, monkeypatch):  # noqa: F811
    """The first answer is lost. A repeat names the new session only to the chat the agent belongs to now."""
    joined = tools.join(CHAT)
    name, handle = joined["as"], joined["resume"]["handle"]
    process = Tools(desk.board.repo, monkeypatch)
    try:
        first = _resume(process, CHAT, name, handle, op_key="same-key-1")
        assert first["ok"] and _resume(process, CHAT, name, handle, op_key="same-key-1")["reason"] == "already_bound"
        process.contexts._chats[CHAT].context.bindings.clear()
        again = _resume(process, CHAT, name, handle, op_key="same-key-1")
        assert again["ok"] and again["data"]["resume"] == first["data"]["resume"]
        _owner_moves(desk, name, OTHER_CHAT)
        process.contexts._chats[CHAT].context.bindings.clear()
        before = _states(desk, name)
        _of_another_chat(_resume(process, CHAT, name, handle, op_key="same-key-1"), name, CHAT)
        assert _states(desk, name) == before and process.call(CHAT, "status")["data"] == {"bound": []}
    finally:
        process.contexts.close()


def test_an_id_in_the_arguments_is_ignored(tools, desk):  # noqa: F811
    name = tools.join(CHAT)["as"]
    for key, value in ((KEY, OTHER_CHAT), ("sessionID", OTHER_CHAT), ("opencode_session", OTHER_CHAT), ("_meta", {KEY: OTHER_CHAT})):
        reply = tools.send("board_wake_enable", {"as": name, key: value}, {KEY: CHAT})
        assert reply["ok"] and reply["data"]["thread"] == "…ab12", key
        assert _row(desk.board, name)[0][2] == CHAT
        assert not tools.send("board_status", {"as": name, key: CHAT}, {KEY: OTHER_CHAT})["ok"]
        _refused(tools.send("board_status", {key: value}, None))


def test_another_chat_id_in_the_process_refuses_only_the_binding(desk, monkeypatch):  # noqa: F811
    desk.host.pid = os.getppid()
    inherited = Tools(desk.board.repo, monkeypatch, {"OPENCODE_SESSION_ID": OTHER_CHAT})
    name = inherited.join(CHAT)["as"]
    before = _all(desk.board)
    for tool, args in (("wake_enable", {}), ("wake_confirm", {"nonce": "w-123456789abcdef0"})):
        fix = _refused(inherited.call(CHAT, tool, **{"as": name, **args}))
        assert "another chat's id" in fix and OTHER_CHAT not in fix
    assert _all(desk.board) == before and inherited.call(CHAT, "wake_show", **{"as": name})["ok"]
    same = Tools(desk.board.repo, monkeypatch, {"OPENCODE_SESSION_ID": CHAT})
    name = same.join(CHAT)["as"]
    assert same.call(CHAT, "wake_enable", **{"as": name})["data"]["state"] == "pending"


def test_the_tool_and_the_command_do_the_same(tools, shell, desk, monkeypatch):  # noqa: F811
    """One table of steps, done once with the board command and once with the tools, by the same agent."""
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    joined = tools.call(CHAT, "join", mode="resume", kind="opencode", name=NAME, handle=selector.split("@")[1])
    assert joined["ok"], joined
    selector = f"{NAME}@{joined['data']['resume']['handle']}"
    chat = [CHAT]

    def by_command(action, *values):
        monkeypatch.setenv("OPENCODE_SESSION_ID", chat[0])
        words = {"enable": ("--opencode",), "disable": (NAME,)}.get(action, values)
        status, out, err = shell("--as", selector, "wake", action, *words, selected=False)
        data = json.loads(shell("--as", selector, "--json", "wake", "show", selected=False)[1])
        # The tools give no advice with a plain refusal, for any host.
        text = (out or err).strip().removesuffix(" Check your board identity and role.")
        return text, data

    def by_tool(action, *values):
        monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
        reply = tools.call(CHAT, f"wake_{action}", **{"as": NAME, **({"nonce": values[0]} if values else {})})
        return reply["next"] if reply["ok"] else reply["fix"] or reply["error"], tools.call(CHAT, "wake_show", **{"as": NAME})["data"]

    def approve():
        shown = _owner(desk, agent=NAME)[1]
        assert _owner(desk, agent=NAME, request=shown["request"])[0] == 200

    steps = (
        ("private", lambda: setattr(desk.host, "pid", 10**9), "enable"),
        ("sub-agent", lambda: (setattr(desk.host, "pid", os.getppid()), setattr(desk.host, "sub_agent", True)), "enable"),
        ("stopped", lambda: (setattr(desk.host, "sub_agent", False), setattr(desk.host, "reason", "opencode_stopped")), "enable"),
        ("nothing", lambda: setattr(desk.host, "reason", None), "show"),
        ("pending", lambda: None, "enable"),
        ("waiting", lambda: None, "show"),
        ("approved", approve, "show"),
        ("moved", lambda: setattr(desk.host, "folder", "/"), "confirm"),
        ("verified", lambda: setattr(desk.host, "folder", str(desk.board.repo)), "confirm"),
        ("ready", lambda: None, "show"),
        ("off", lambda: None, "disable"),
        ("after", lambda: None, "show"),
        ("kept", lambda: None, "enable"),
        ("wrong nonce", lambda: desk.queued.append(replace(desk.queued[-1], nonce="w-0000000000000000")), "confirm"),
    )
    results = []
    for way in (by_command, by_tool):
        _sql(desk.board, "DELETE FROM wake_targets WHERE agent=?", NAME)
        desk.board.clock.advance(4000)
        desk.queued.clear()
        found = {}
        for label, prepare, action in steps:
            prepare()
            text, shown = way(action, *([desk.queued[-1].nonce] if action == "confirm" else []))
            stored = _sql(desk.board, "SELECT method,thread_uuid,state,approved_by,nonce_hash IS NULL FROM wake_targets WHERE agent=?", NAME)
            found[label] = (text, shown, stored)
        results.append(found)
    command, tool = results
    for label, *_ in steps:
        text, shown, stored = command[label]
        assert _untimed(tool[label][0]) == _untimed(text), label
        assert {key: value for key, value in tool[label][1].items() if not key.endswith("_at")} == {
            key: shown[key] for key in tool[label][1] if not key.endswith("_at")}, label
        assert tool[label][2] == stored, label
    assert command["pending"][0].endswith(f"The owner runs board wake approve {NAME} in their own terminal.")
    assert "verified" in command["verified"][0] and "wake off" in command["off"][0]


def _untimed(text):
    return re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC|(?<=from )\d\d:\d\d(?= on\.)", "TIME", text)


def test_a_review_from_another_chat_is_not_the_builders_connection(tools, desk):  # noqa: F811
    first, second = tools.join(CHAT)["as"], tools.join(OTHER_CHAT)["as"]
    task = desk.board.create()["task_id"]
    for chat, name in ((CHAT, first), (OTHER_CHAT, second)):
        assert tools.call(chat, "post", **{"as": name}, task=task, text="Hello")["ok"]
    used = dict(_sql(desk.board, "SELECT author,connection FROM events WHERE author IN (?,?) AND type='post'", first, second))
    assert len(set(used.values())) == 2 and None not in used.values()


def test_a_join_can_be_repeated_after_a_lost_reply(tools, desk, monkeypatch):  # noqa: F811
    real = Client.request

    def lost(self, method, path, **fields):
        reply = real(self, method, path, **fields)
        if path == "/join":
            monkeypatch.setattr(Client, "request", real)
            raise OSError("lost")
        return reply

    before = len(_sql(desk.board, "SELECT name FROM agents"))
    monkeypatch.setattr(Client, "request", lost)
    assert not tools.call(CHAT, "join", **ARGUMENTS["board_join"], op_key="same-key-1")["ok"]
    tools.call(CHAT, "join", **ARGUMENTS["board_join"], op_key="same-key-1")
    assert len(_sql(desk.board, "SELECT name FROM agents")) == before + 1


def test_the_number_of_chats_is_bounded_and_silent_ones_make_room() -> None:
    now, closed = [0.0], []
    contexts = mcp_chats.ChatContexts(
        lambda chat: (ToolContext(None, "", "", "", "opencode", opencode_chat=chat), lambda: closed.append(chat)),
        clock=lambda: now[0])
    names = [f"ses_numbered{number:012d}" for number in range(mcp_chats.MAX_CHATS + 1)]

    def join(chat):
        return json.loads(contexts.call("board_join", {"mode": "new", "kind": "opencode"}, {KEY: chat}, budget=10_000)["content"][0]["text"])

    for chat in names[:-1]:
        assert join(chat)["error"] == "not_git_root"
        now[0] += 1
    assert (join(names[-1])["reason"], closed) == ("limit_reached", [])
    # The first chat calls again, so the second one is now silent the longest.
    contexts.call("board_status", {}, {KEY: names[0]}, budget=10_000)
    now[0] += mcp_chats.SILENT_SECONDS
    assert join(names[-1])["error"] == "not_git_root" and closed == [names[1]]
    contexts.close()
    assert len(closed) == mcp_chats.MAX_CHATS + 1


def test_a_real_tool_process_reports_the_service_above_it(desk, tmp_path):  # noqa: F811
    desk.host.pid = os.getpid()
    argv = (sys.executable, "-m", "agent_board.cli", "mcp", "--host", "opencode")
    child = McpProcess(desk.board.repo, child_env(extra={"CODEX_THREAD_ID": "11111111-2222-3333-4444-5555555589ab"}), tmp_path / "mcp.log", argv=argv)
    try:
        child.initialize()

        def call(chat, tool, args):
            reply = child.request("tools/call", {"name": tool, "arguments": args, "_meta": {KEY: chat}})
            return json.loads(reply["content"][0]["text"])

        name = call(CHAT, "board_join", ARGUMENTS["board_join"])["data"]["as"]
        assert call(CHAT, "board_wake_enable", {"as": name})["data"]["state"] == "pending"
        assert call(OTHER_CHAT, "board_status", {})["data"] == {"bound": []}
        assert child.close() == 0
    finally:
        child.kill()
    assert _row(desk.board, name)[0][2] == CHAT


def test_a_plain_tool_process_names_the_way_to_wake_an_opencode_chat() -> None:
    context = ToolContext(Fake(), "/project", "/project", "/project/.git", None)
    context.bindings[NAME] = Binding(Session(NAME, "123456789abc", "proof"), "opencode", "builder", ("demo",), None)
    reply = json.loads(call_tool(context, "board_wake_enable", {"as": NAME})["content"][0]["text"])
    assert reply["data"]["state"] == "setup_required" and "board wake enable --opencode" in reply["data"]["setup"]


@pytest.mark.parametrize("state", ["none", "approved", "verified"])
def test_a_resume_says_whether_wake_is_on(tools, shell, desk, monkeypatch, state):  # noqa: F811
    name, handle = _enrolled(tools, desk, state)
    reply = _resume(tools, CHAT, name, handle)
    monkeypatch.setenv("OPENCODE_SESSION_ID", CHAT)
    handle = reply["data"]["resume"]["handle"]
    status, _, text = shell("join", name, "--resume", handle, "--kind", "opencode", selected=False)
    assert reply["ok"] and status == 0, (reply, text)
    if state == "verified":
        assert reply["next"].startswith("Wake is on") and reply["next"] in text
        assert "cannot be reached" not in reply["next"] + text
    else:
        assert "board_wake_enable" in reply["next"] and "board wake enable" not in reply["next"]
        assert "board wake enable --opencode" in text


def test_a_resume_also_moves_the_selection_of_the_chats_shell(tools, desk):  # noqa: F811
    paths, key = Paths(), detect_window({"OPENCODE_SESSION_ID": CHAT}).key
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    paths.save_session(_session(desk.board, NAME))
    window_files.bind_primary(paths, key, "board", selector)
    reply = tools.call(CHAT, "join", mode="resume", kind="opencode", name=NAME, handle=selector.split("@")[1])
    assert window_files.selector_for_name(paths, key, NAME) == f"{NAME}@{reply['data']['resume']['handle']}" != selector


# The pool forgets a chat, and a restart forgets them all. The wake binding still names the agent's chat.

def _evicted(tools, monkeypatch):
    """Let other chats push every joined chat out of the pool."""
    later = tools.contexts._clock() + mcp_chats.SILENT_SECONDS
    with monkeypatch.context() as patch:
        patch.setattr(mcp_chats, "MAX_CHATS", 1)
        patch.setattr(tools.contexts, "_clock", lambda: later)
        for index in range(len(tools.contexts._chats)):
            _resume(tools, f"ses_anotherchat{index:03d}Ggh90", "nobody", "123456789abc")
    assert not {CHAT, OTHER_CHAT} & set(tools.contexts._chats)
    return tools


@pytest.fixture(params=["evicted", "restarted"])
def forget(request, tools, desk, monkeypatch):  # noqa: F811
    """Make the tool process forget who joined, in each of the two ways it can happen."""
    made = []

    def run():
        if request.param == "evicted":
            return _evicted(tools, monkeypatch)
        (made[-1] if made else tools).contexts.close()
        made.append(Tools(desk.board.repo, monkeypatch))
        return made[-1]

    yield run
    for process in made:
        process.contexts.close()


def _enrolled(tools, desk, state="verified"):  # noqa: F811
    """Join in the chat and take its wake as far as ``state``."""
    joined = tools.join(CHAT)
    name = joined["as"]
    if state != "none":
        assert tools.call(CHAT, "wake_enable", **{"as": name})["data"]["state"] == "pending"
    if state in ("approved", "verified"):
        shown = _owner(desk, agent=name)[1]
        assert _owner(desk, agent=name, request=shown["request"])[0] == 200
    if state == "verified":
        assert tools.call(CHAT, "wake_confirm", **{"as": name, "nonce": desk.queued[-1].nonce})["ok"]
    return name, joined["resume"]["handle"]


def _resume(tools, chat, name, handle, **more):
    return tools.call(chat, "join", mode="resume", kind="opencode", name=name, handle=handle, **more)


def _of_another_chat(reply, name, chat):
    """The refusal gives the owner's whole command, with the id of the chat that asked."""
    assert _refused(reply, "other_chat") == (
        f"identity_conflict: {name} does not belong to this OpenCode chat, so nothing changed. "
        f"Fix: To move it here, show your owner this line: board wake move {name} --to {chat}")


def _owner_moves(desk, name, chat):  # noqa: F811
    shown = _move(desk, agent=name, to=chat)[1]
    assert _move(desk, agent=name, to=chat, request=shown["request"])[0] == 200


def _shell_resume(desk, name, handle, chat=CHAT):  # noqa: F811
    """Resume as the board command does in the chat's shell, and return the handle."""
    moved = Client(Paths().socket, Paths().read_session(f"{name}@{handle}")).request(
        "POST", "/join", name=name, kind="opencode", resume=handle, cwd=str(desk.board.repo), opencode_chat=chat)
    Paths().save_session(Session(moved["name"], moved["handle"], moved["secret"]))
    return moved["handle"]


def _states(desk, name):  # noqa: F811
    return _sql(desk.board, "SELECT handle,ended_at IS NULL FROM sessions WHERE name=? ORDER BY rowid", name), _row(desk.board, name)


@pytest.mark.parametrize("state", ["pending", "approved", "verified"])
def test_another_chat_cannot_resume_an_enrolled_agent_the_process_forgot(tools, desk, forget, state):  # noqa: F811
    name, handle = _enrolled(tools, desk, state)
    before = _states(desk, name)
    process = forget()
    for chat in (OTHER_CHAT, SUB_AGENT):
        _of_another_chat(_resume(process, chat, name, handle), name, chat)
        assert process.call(chat, "status")["data"] == {"bound": []}
    assert _states(desk, name) == before


@pytest.mark.parametrize("state", ["pending", "approved", "verified"])
def test_its_own_chat_keeps_its_session_and_its_wake_through_two_restarts(tools, desk, forget, state):  # noqa: F811
    name, handle = _enrolled(tools, desk, state)
    before = _states(desk, name)
    for _ in range(2):
        process = forget()
        _of_another_chat(_resume(process, OTHER_CHAT, name, handle), name, OTHER_CHAT)
        reply = _resume(process, CHAT, name, handle)
        assert reply["ok"], reply
        assert (reply["data"]["as"], reply["data"]["resume"]["handle"]) == (name, handle)
        assert process.call(CHAT, "status", **{"as": name})["ok"]
        assert _states(desk, name) == before


def test_a_wake_that_waits_for_its_confirmation_can_be_confirmed_after_a_restart(tools, desk, forget):  # noqa: F811
    name, handle = _enrolled(tools, desk, "approved")
    process = forget()
    assert _resume(process, CHAT, name, handle)["ok"]
    assert process.call(CHAT, "wake_confirm", **{"as": name, "nonce": desk.queued[-1].nonce})["ok"]
    assert process.call(CHAT, "wake_show", **{"as": name})["data"]["wake"] == "verified"


@pytest.mark.parametrize("forget", ["restarted"], indirect=True)
def test_two_chats_come_back_each_to_their_own_agent(tools, desk, forget):  # noqa: F811
    first, handle = _enrolled(tools, desk)
    joined = tools.join(OTHER_CHAT)
    second, other = joined["as"], joined["resume"]["handle"]
    assert tools.call(OTHER_CHAT, "wake_enable", **{"as": second})["data"]["state"] == "pending"
    before = _states(desk, first), _states(desk, second)
    process = forget()
    _of_another_chat(_resume(process, CHAT, second, other), second, CHAT)
    _of_another_chat(_resume(process, OTHER_CHAT, first, handle), first, OTHER_CHAT)
    assert _resume(process, CHAT, first, handle)["ok"] and _resume(process, OTHER_CHAT, second, other)["ok"]
    assert (_states(desk, first), _states(desk, second)) == before


@pytest.mark.parametrize("end", ["disabled", "revoked", "expired"])
def test_its_own_chat_gets_a_new_session_once_its_wake_has_ended(tools, desk, forget, end):  # noqa: F811
    name, handle = _enrolled(tools, desk)
    if end == "expired":
        _sql(desk.board, "UPDATE wake_targets SET expires_at=? WHERE agent=?", desk.board.clock.now(), name)
    elif end == "disabled":
        assert tools.call(CHAT, "wake_disable", **{"as": name})["ok"]
    else:
        assert desk.board.call("POST", "/wake/disable", as_agent=COORDINATOR, body={"agent": name}).status == 200
    process = forget()
    reply = _resume(process, CHAT, name, handle)
    assert reply["ok"] and reply["data"]["resume"]["handle"] != handle, reply
    assert process.call(CHAT, "wake_show", **{"as": name})["data"]["wake"] != "verified"


def test_its_own_chat_must_still_come_from_the_checkout_it_claimed(tools, desk, tmp_path):  # noqa: F811
    name, handle = _enrolled(tools, desk)
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
        (team,), = _sql(desk.board, "SELECT team FROM team_members WHERE agent=?", name)
        task = store.create_task(COORDINATOR, CHANNEL, "Work in one checkout", team=team, builder=name).task_id
        store.claim(name, task, worktree=desk.board.repo)
    before, session = _states(desk, name), Paths().read_session(f"{name}@{handle}")
    with pytest.raises(WorktreeMismatch):
        Client(Paths().socket, session).request(
            "POST", "/join", name=name, kind="opencode", resume=handle, cwd=str(tmp_path), opencode_chat=CHAT)
    assert _states(desk, name) == before


def test_its_own_shell_keeps_the_session_and_the_wake(tools, desk):  # noqa: F811
    name, handle = _enrolled(tools, desk)
    before = _states(desk, name)
    assert _shell_resume(desk, name, handle) == handle and _states(desk, name) == before


@pytest.mark.parametrize("end", ["never enabled", "disabled", "revoked", "expired", "rotated"])
def test_the_end_of_the_wake_gives_the_agent_to_no_other_chat(tools, desk, forget, end):  # noqa: F811
    name, handle = _enrolled(tools, desk, "none" if end == "never enabled" else "verified")
    if end == "disabled":
        assert tools.call(CHAT, "wake_disable", **{"as": name})["ok"]
    elif end == "revoked":
        assert desk.board.call("POST", "/wake/disable", as_agent=COORDINATOR, body={"agent": name}).status == 200
    elif end == "expired":
        _sql(desk.board, "UPDATE wake_targets SET expires_at=? WHERE agent=?", desk.board.clock.now(), name)
    elif end == "rotated":
        with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
            session = store.resume(Paths().read_session(f"{name}@{handle}"), "opencode", opencode_chat=CHAT)
        Paths().save_session(session)
        handle = session.handle
    before, process = _states(desk, name), forget()
    _of_another_chat(_resume(process, OTHER_CHAT, name, handle), name, OTHER_CHAT)
    assert _states(desk, name) == before
    reply = _resume(process, CHAT, name, handle)
    assert reply["ok"] and process.call(CHAT, "status", **{"as": name})["ok"], reply


@pytest.mark.parametrize("change", [
    {"opencode_chat": "ses_short"}, {"opencode_chat": ""}, {"opencode_chat": [CHAT]},
    {"kind": "codex"}, {"codex_thread": "11111111-2222-3333-4444-5555555589ab"},
])
def test_a_resume_takes_only_a_well_formed_chat_of_the_same_tool(desk, change):  # noqa: F811
    session = _session(desk.board, NAME)
    body = {"name": NAME, "kind": "opencode", "resume": session.handle, "cwd": str(desk.board.repo), "opencode_chat": CHAT, **change}
    reply = desk.board.call("POST", "/join", as_agent=NAME, body=body)
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")
    assert desk.board.call("GET", "/whoami", as_agent=NAME).status == 200


def test_an_agent_belongs_to_the_chat_that_joined_it(tools, desk):  # noqa: F811
    first, second = tools.join(CHAT)["as"], tools.join(OTHER_CHAT)["as"]
    assert _sql(desk.board, "SELECT name,opencode_chat FROM agents WHERE name IN (?,?) ORDER BY rowid", first, second) == [
        (first, CHAT), (second, OTHER_CHAT)]


def test_a_helper_cannot_join_with_its_parents_chat(tools, desk):  # noqa: F811
    """OpenCode names only the calling chat. A sub-agent joins from its own shell."""
    name = tools.join(CHAT)["as"]
    before = _sql(desk.board, "SELECT name FROM agents")
    reply = tools.call(CHAT, "join", mode="helper", kind="opencode", role="helper", channel=CHANNEL, **{"as": name})
    assert "helper's own chat" in _refused(reply, "parent_chat") and _sql(desk.board, "SELECT name FROM agents") == before


def test_a_plain_tool_process_cannot_join_an_opencode_agent(desk, monkeypatch):  # noqa: F811
    monkeypatch.chdir(desk.board.repo)
    repo, client = Repository.inspect(desk.board.repo), StdioClient(Paths())
    context = ToolContext(client, repo.root, repo.root, repo.git_dir, None, connection_id=client.connection_id)
    try:
        reply = json.loads(call_tool(context, "board_join", ARGUMENTS["board_join"])["content"][0]["text"])
        assert "board mcp --host opencode" in _refused(reply, "no_chat")
    finally:
        client.close()


def test_an_agent_of_another_tool_names_no_opencode_chat(desk):  # noqa: F811
    session = _session(desk.board, BUILDER)
    body = {"name": BUILDER, "kind": "codex", "resume": session.handle, "cwd": str(desk.board.repo)}
    reply = desk.board.call("POST", "/join", as_agent=BUILDER, body={**body, "opencode_chat": CHAT})
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")
    assert desk.board.call("POST", "/join", as_agent=BUILDER, body=body).status == 200


def test_an_opencode_chat_hears_that_the_limit_kept_the_confirmation_back(tools, desk):  # noqa: F811
    name, _handle = _enrolled(tools, desk)
    sent = len(desk.queued)
    reply = tools.call(CHAT, "wake_enable", **{"as": name})
    assert (reply["data"]["state"], reply["data"]["handshake"], len(desk.queued)) == ("approved", None, sent)
    assert reply["data"]["next_confirmation_at"] > desk.board.clock.now()
    assert "No confirmation was sent" in reply["next"] and "Enable wake again in this chat from " in reply["next"]
