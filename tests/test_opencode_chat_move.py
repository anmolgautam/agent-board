"""``board wake move NAME --to CHAT``: only the owner moves an OpenCode agent, and all of it happens at once."""

from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
from threading import Barrier, Event

import pytest

from agent_board import cli, cli_lifecycle, cli_owner
from agent_board.api_chat_move import Moves
from agent_board.client import Client
from agent_board.errors import BoardError, Busy
from agent_board.paths import Paths
from agent_board.wake_opencode import ChatLook, HostUnavailable
from chat_board import AGENT, CHAT as FIRST, ChatBoard, StillThread, pretend_macos, work
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401
import opencode_standin as standin
from test_wake_opencode_binding import (  # noqa: F401
    CHAT, METHOD, NAME, OTHER_CHAT, PID, _all, _confirm, _enable, _join, _owner, _ready, _row, _session, _sql, desk,
)

THIRD_CHAT = "ses_thirdchat00000Def56"
_CHANGED = (409, {"error": "invalid_transition", "reason": "opencode_move_changed"})
Seen = namedtuple("Seen", "title folder sub_agent archived reason", defaults=("Fix the login page", "/work/shop", False, False, None))


@pytest.fixture
def chats(desk, monkeypatch):  # noqa: F811
    """What OpenCode knows about each chat. Any other chat is gone."""
    known = {CHAT: Seen(folder=str(desk.board.repo)), OTHER_CHAT: Seen("Write the tests", "/work/shop/tests"), THIRD_CHAT: Seen("Read the logs")}

    def look(chat):
        desk.host.looks.append(chat)
        seen = known.get(chat, Seen(reason="opencode_gone"))
        if seen.reason is not None:
            raise HostUnavailable(seen.reason)
        return ChatLook(PID, seen.sub_agent, seen.archived, seen.title, seen.folder)

    monkeypatch.setattr(desk.host, "look", look)
    return known


def _move(desk, token=None, **body):  # noqa: F811
    reply = desk.board.call("POST", "/owner/wake/move", headers={"Authorization": f"Owner {token or desk.board.tokens[OWNER]}"}, unix=True, body=body)
    return reply.status, reply.data


def _moved(desk, chat=OTHER_CHAT, name=NAME):  # noqa: F811
    status, shown = _move(desk, agent=name, to=chat)
    assert status == 200, shown
    return _move(desk, agent=name, to=chat, request=shown["request"])


def _chat_of(desk, name=NAME):  # noqa: F811
    return _sql(desk.board, "SELECT opencode_chat FROM agents WHERE name=?", name)[0][0]


def _state(desk):  # noqa: F811
    return _sql(desk.board, "SELECT * FROM agents ORDER BY rowid"), _sql(desk.board, "SELECT * FROM sessions ORDER BY rowid"), _all(desk.board)


# What the owner sees, and the move.

def test_the_owner_sees_both_chats_and_nothing_changes(desk, chats):  # noqa: F811
    _ready(desk)
    before = _state(desk)
    status, shown = _move(desk, agent=NAME, to=OTHER_CHAT)
    request = shown.pop("request")
    assert (status, shown) == (200, {
        "agent": NAME,
        "from": {"thread": "…ab12", "title": "Fix the login page", "folder": str(desk.board.repo)},
        "to": {"thread": "…cd34", "title": "Write the tests", "folder": "/work/shop/tests"},
    })
    assert len(request) == 64 and CHAT not in json.dumps(shown) and OTHER_CHAT not in json.dumps(shown)
    assert _state(desk) == before


def test_a_confirmed_move_changes_the_chat_and_ends_the_wake_at_once(desk, chats):  # noqa: F811
    _ready(desk)
    agents, sessions, (_, attempts, events, inbox) = _state(desk)
    assert _moved(desk) == (200, {"agent": NAME, "thread": "…cd34", "state": "moved"})
    after_agents, after_sessions, (_, after_attempts, after_events, after_inbox) = _state(desk)
    assert _chat_of(desk) == OTHER_CHAT
    assert [row for row in after_agents if row[0] != NAME] == [row for row in agents if row[0] != NAME]
    assert (after_sessions, after_events, after_inbox) == (sessions, events, inbox)
    assert _sql(desk.board, "SELECT method,thread_uuid,state,approved_by,nonce_hash,generation FROM wake_targets WHERE agent=?", NAME) == [
        ("none", None, "off", None, None, 0)]


def test_an_agent_without_wake_moves_too(desk, chats):  # noqa: F811
    assert _moved(desk)[0] == 200
    assert _chat_of(desk) == OTHER_CHAT and _row(desk.board) == []


def test_an_agent_from_before_the_upgrade_gets_its_chat_from_the_owner(desk, chats):  # noqa: F811
    _sql(desk.board, "UPDATE agents SET opencode_chat=NULL WHERE name=?", NAME)
    status, shown = _move(desk, agent=NAME, to=CHAT)
    assert (status, shown["from"]) == (200, None)
    assert _move(desk, agent=NAME, to=CHAT, request=shown["request"])[0] == 200 and _chat_of(desk) == CHAT


@pytest.mark.parametrize("reason", ["opencode_gone", "opencode_unclear", "opencode_busy"])
def test_an_old_chat_that_cannot_be_read_does_not_stop_the_move(desk, chats, reason):  # noqa: F811
    chats[CHAT] = Seen(reason=reason)
    status, shown = _move(desk, agent=NAME, to=OTHER_CHAT)
    assert (status, shown["from"]) == (200, {"thread": "…ab12", "unread": reason})
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=shown["request"])[0] == 200 and _chat_of(desk) == OTHER_CHAT


# What is refused.

@pytest.mark.parametrize(("seen", "reason"), [
    (Seen(reason="opencode_stopped"), "opencode_stopped"), (Seen(reason="opencode_busy"), "opencode_busy"),
    (Seen(reason="opencode_gone"), "opencode_move_gone"), (Seen(sub_agent=True), "opencode_move_sub_agent"),
    (Seen(archived=True), "opencode_archived"),
])
@pytest.mark.parametrize("step", ["shown", "confirmed"])
def test_a_new_chat_that_cannot_take_the_agent_changes_nothing(desk, chats, seen, reason, step):  # noqa: F811
    _ready(desk)
    request = {} if step == "shown" else {"request": _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]}
    before = _state(desk)
    chats[OTHER_CHAT] = seen
    assert _move(desk, agent=NAME, to=OTHER_CHAT, **request) == (409, {"error": "invalid_transition", "reason": reason})
    assert _state(desk) == before


@pytest.mark.parametrize("change", ["title", "folder", "moved", "request", "target"])
def test_a_confirmation_of_something_else_changes_nothing(desk, chats, change):  # noqa: F811
    request, target = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"], OTHER_CHAT
    if change == "title":
        chats[OTHER_CHAT] = Seen("Another title", "/work/shop/tests")
    elif change == "folder":
        chats[OTHER_CHAT] = Seen("Write the tests", "/elsewhere")
    elif change == "moved":
        assert _moved(desk, THIRD_CHAT)[0] == 200
    elif change == "request":
        request = "0" * 64
    else:
        target = THIRD_CHAT
    before = _state(desk)
    assert _move(desk, agent=NAME, to=target, request=request) == (409, {"error": "invalid_transition", "reason": "opencode_move_changed"})
    assert _state(desk) == before


def test_a_move_that_won_during_the_last_look_is_kept(desk, chats):  # noqa: F811
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    real, waiting = desk.host.look, [True]

    def slow(chat):
        if chat == OTHER_CHAT and waiting:
            waiting.clear()
            assert _moved(desk, THIRD_CHAT)[0] == 200
        return real(chat)

    desk.host.look = slow
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request) == (409, {"error": "invalid_transition", "reason": "opencode_move_changed"})
    assert _chat_of(desk) == THIRD_CHAT


def test_of_two_moves_at_the_same_time_one_wins(desk, chats):  # noqa: F811
    _ready(desk)
    requests = {chat: _move(desk, agent=NAME, to=chat)[1]["request"] for chat in (OTHER_CHAT, THIRD_CHAT)}
    together, real = Barrier(2, timeout=20), desk.host.look

    def look(chat):
        seen = real(chat)
        together.wait()  # Both have read their chat before either writes.
        return seen

    desk.host.look = look
    with ThreadPoolExecutor(2) as pool:
        replies = dict(zip(requests, pool.map(lambda chat: _move(desk, agent=NAME, to=chat, request=requests[chat]), requests), strict=True))
    (winner,) = [chat for chat, reply in replies.items() if reply[0] == 200]
    (loser,) = [reply for reply in replies.values() if reply[0] != 200]
    assert _chat_of(desk) == winner and loser == (409, {"error": "invalid_transition", "reason": "opencode_move_changed"})


def test_of_two_equal_confirmations_at_the_same_time_one_wins(desk, chats):  # noqa: F811
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    together, real = Barrier(2, timeout=20), desk.host.look

    def look(chat):
        seen = real(chat)
        together.wait()
        return seen

    desk.host.look = look
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: _move(desk, agent=NAME, to=OTHER_CHAT, request=request), range(2)))
    assert sorted(replies, key=lambda reply: reply[0]) == [
        (200, {"agent": NAME, "thread": f"…{OTHER_CHAT[-4:]}", "state": "moved"}), _CHANGED]


# A question that the owner saw before the agent left and came back.

def _there_and_back(desk):  # noqa: F811
    assert _moved(desk, THIRD_CHAT)[0] == 200 and _moved(desk, CHAT)[0] == 200


@pytest.mark.parametrize("wake", ["on", "off"])
def test_an_old_question_ends_when_the_agent_left_and_came_back(desk, chats, wake):  # noqa: F811
    if wake == "on":
        _ready(desk)
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    _there_and_back(desk)
    before = _state(desk)
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request) == _CHANGED
    assert _state(desk) == before
    assert _moved(desk)[0] == 200


def test_the_agent_leaves_and_comes_back_during_the_last_look(desk, chats):  # noqa: F811
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    real, waiting = desk.host.look, [True]

    def slow(chat):
        if chat == OTHER_CHAT and waiting:
            waiting.clear()
            _there_and_back(desk)
        return real(chat)

    desk.host.look = slow
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request) == _CHANGED
    assert _chat_of(desk) == CHAT


def test_a_move_of_another_agent_ends_no_question(desk, chats):  # noqa: F811
    _join(desk.board, "second", opencode_chat=THIRD_CHAT)
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    assert _moved(desk, CHAT, "second")[0] == 200
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request)[0] == 200


def test_a_move_that_fails_does_not_use_up_the_question(desk, chats, monkeypatch):  # noqa: F811
    from agent_board import store_chat_owner

    request, before = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"], _state(desk)

    def fail(*_):
        raise Busy()

    with monkeypatch.context() as patch:
        patch.setattr(store_chat_owner, "end_binding", fail)
        assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request)[1]["error"] == "busy"
    assert _state(desk) == before
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request)[0] == 200 and _chat_of(desk) == OTHER_CHAT


def test_a_mark_is_not_read_while_a_move_is_being_written():
    """Between the commit and the new mark, an old question would still look right."""
    moves, asked = Moves(), Event()

    def ask():
        asked.set()
        return moves.mark(NAME)

    with ThreadPoolExecutor(1) as pool:
        with moves.moving(NAME) as old:
            answer = pool.submit(ask)
            assert asked.wait(20)
            with pytest.raises(TimeoutError):
                answer.result(timeout=1)
        assert answer.result(timeout=20) == moves.mark(NAME) != old
    with pytest.raises(Busy), moves.moving(NAME):
        raise Busy()
    assert moves.mark(NAME) == answer.result()


def test_a_chat_that_changed_without_the_server_ends_the_question(desk, chats):  # noqa: F811
    """The database decides, also when the server's own marks saw nothing."""
    request = _move(desk, agent=NAME, to=OTHER_CHAT)[1]["request"]
    _sql(desk.board, "UPDATE agents SET opencode_chat=? WHERE name=?", THIRD_CHAT, NAME)
    assert _move(desk, agent=NAME, to=OTHER_CHAT, request=request) == _CHANGED
    assert _chat_of(desk) == THIRD_CHAT


def test_a_restarted_board_takes_no_answer_to_an_older_question(desk, chats, tmp_path, monkeypatch):  # noqa: F811
    from agent_board.server import create_server
    from agent_board.server_owner import _wake_move

    path, owner, body = tmp_path / "copy.sqlite", namedtuple("Host", "name")(OWNER), {"agent": NAME, "to": OTHER_CHAT}
    with closing(sqlite3.connect(desk.board.database)) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target)
    for folder in ("home", "state"):
        monkeypatch.setenv(f"BOARD_{folder.upper()}", str(tmp_path / f"copy-{folder}"))

    def start():
        return create_server(path, port=0, clock=desk.board.clock, owner_token=desk.board.tokens[OWNER])

    def chat():
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT opencode_chat FROM agents WHERE name=?", (NAME,)).fetchone()[0]

    with start() as board:
        old = _wake_move(board, owner, dict(body))["request"]
        assert _wake_move(board, owner, dict(body))["request"] == old
    with start() as board:
        with pytest.raises(BoardError) as refused:
            _wake_move(board, owner, {**body, "request": old})
        assert (refused.value.code, refused.value.details) == ("invalid_transition", {"reason": "opencode_move_changed"})
        assert chat() == CHAT
        shown = _wake_move(board, owner, dict(body))
        assert _wake_move(board, owner, {**body, "request": shown["request"]})["state"] == "moved" and chat() == OTHER_CHAT


# A helper and the agent that started it never share a chat.

HELPER = "helper-seat"


@pytest.fixture
def family(desk, chats):  # noqa: F811
    """NAME in CHAT, and its helper in OTHER_CHAT."""
    _join(desk.board, HELPER, parent=_session(desk.board, NAME), channels=None, team=None, opencode_chat=OTHER_CHAT)
    return {NAME: (CHAT, HELPER, OTHER_CHAT), HELPER: (OTHER_CHAT, NAME, CHAT)}


def _shared(agent, other):
    return 409, {"error": "invalid_transition", "reason": "opencode_family_chat", "name": agent, "other": other}


@pytest.mark.parametrize("agent", [NAME, HELPER])
def test_a_helper_and_its_parent_never_get_one_chat(desk, family, agent):  # noqa: F811
    _, other, chat = family[agent]
    before, desk.host.looks[:] = _state(desk), []
    assert _move(desk, agent=agent, to=chat) == _shared(agent, other)
    assert _state(desk) == before and desk.host.looks == []
    assert _moved(desk, THIRD_CHAT, agent)[0] == 200


@pytest.mark.parametrize("when", ["before the answer", "during the last look"])
@pytest.mark.parametrize("agent", [NAME, HELPER])
def test_the_other_one_takes_the_chat_first(desk, family, agent, when):  # noqa: F811
    own, other, _ = family[agent]
    request = _move(desk, agent=agent, to=THIRD_CHAT)[1]["request"]
    if when == "before the answer":
        assert _moved(desk, THIRD_CHAT, other)[0] == 200
    else:
        real, waiting = desk.host.look, [True]

        def slow(chat):
            if waiting:
                waiting.clear()
                assert _moved(desk, THIRD_CHAT, other)[0] == 200
            return real(chat)

        desk.host.look = slow
    assert _move(desk, agent=agent, to=THIRD_CHAT, request=request) == _shared(agent, other)
    assert (_chat_of(desk, agent), _chat_of(desk, other)) == (own, THIRD_CHAT)


def test_of_a_helper_and_its_parent_moving_at_once_one_wins(desk, family):  # noqa: F811
    requests = {agent: _move(desk, agent=agent, to=THIRD_CHAT)[1]["request"] for agent in family}
    together, real = Barrier(2, timeout=20), desk.host.look

    def look(chat):
        seen = real(chat)
        together.wait()
        return seen

    desk.host.look = look
    with ThreadPoolExecutor(2) as pool:
        replies = dict(zip(requests, pool.map(lambda agent: _move(desk, agent=agent, to=THIRD_CHAT, request=requests[agent]), requests), strict=True))
    (loser,) = [agent for agent, reply in replies.items() if reply[0] != 200]
    assert replies[loser] == _shared(loser, family[loser][1])
    assert _chat_of(desk, loser) == family[loser][0] and _chat_of(desk, family[loser][1]) == THIRD_CHAT


def test_a_parent_from_before_the_upgrade_gets_a_chat_of_its_own(desk, family):  # noqa: F811
    _sql(desk.board, "UPDATE agents SET opencode_chat=NULL WHERE name=?", NAME)
    assert _move(desk, agent=NAME, to=OTHER_CHAT) == _shared(NAME, HELPER)
    assert _moved(desk, THIRD_CHAT)[0] == 200


def test_agents_that_are_not_parent_and_helper_may_share_a_chat(desk, family):  # noqa: F811
    _join(desk.board, "second", opencode_chat=THIRD_CHAT)
    _join(desk.board, "other-helper", parent=_session(desk.board, NAME), channels=None, team=None, opencode_chat=THIRD_CHAT)
    for agent, chat in (("second", CHAT), ("other-helper", OTHER_CHAT)):  # A stranger, and another helper of the same parent.
        assert _moved(desk, chat, agent)[0] == 200


@pytest.mark.parametrize("agent", [NAME, HELPER])
def test_the_owner_reads_whose_chat_it_is(family, owner, agent):
    _, other, chat = family[agent]
    status, out, err, asked = owner("wake", "move", agent, "--to", chat, answer=agent)
    assert (status, out, asked) == (3, "", "")
    assert err == (f"invalid_transition: {agent} cannot move to that chat, because it is the chat of {other}. A helper and its parent "
                   "each need a chat of their own. Fix: Choose another chat and run this again.\n")


@pytest.mark.parametrize(("body", "status", "error", "reason"), [
    ({"agent": NAME, "to": CHAT}, 409, "invalid_transition", "opencode_same_chat"),
    ({"agent": BUILDER, "to": OTHER_CHAT}, 409, "invalid_transition", "opencode_other_tool"),
    ({"agent": "nobody", "to": OTHER_CHAT}, 404, "not_found", None),
    ({"agent": NAME, "to": "ses_short"}, 400, "invalid_input", None), ({"agent": NAME}, 400, "invalid_input", None),
    ({"agent": NAME, "to": OTHER_CHAT, "request": None}, 400, "invalid_input", None),
    ({"agent": NAME, "to": OTHER_CHAT, "from": CHAT}, 400, "invalid_input", None),
])
def test_a_wrong_request_reaches_no_program(desk, chats, body, status, error, reason):  # noqa: F811
    before = _state(desk)
    assert _move(desk, **body) == (status, {"error": error, **({} if reason is None else {"reason": reason})})
    assert _state(desk) == before and desk.host.looks == []


def test_only_the_owners_credential_moves_an_agent(desk, chats):  # noqa: F811
    before = _state(desk)
    body = {"agent": NAME, "to": OTHER_CHAT}
    for agent in (COORDINATOR, NAME):
        assert desk.board.call("POST", "/owner/wake/move", as_agent=agent, unix=True, body=body).status in (401, 403)
        assert desk.board.call("POST", "/wake/move", as_agent=agent, body=body).status == 404
    assert _move(desk, token="wrong", **body)[0] == 401
    assert _state(desk) == before


# Nothing that was prepared for the old chat reaches it.

def test_a_pending_request_and_its_approval_end_with_the_move(desk, chats):  # noqa: F811
    assert _enable(desk)[0] == 200
    shown = _owner(desk, agent=NAME)[1]
    assert _moved(desk)[0] == 200
    before = _state(desk)
    assert _owner(desk, agent=NAME, request=shown["request"])[0] == 403
    assert _state(desk) == before and desk.queued == []


def test_an_old_confirmation_verifies_nothing_after_the_move(desk, chats):  # noqa: F811
    assert _enable(desk)[0] == 200
    shown = _owner(desk, agent=NAME)[1]
    assert _owner(desk, agent=NAME, request=shown["request"])[0] == 200
    nonce = desk.queued[-1].nonce
    assert _moved(desk)[0] == 200
    for chat in (CHAT, OTHER_CHAT):
        assert _confirm(desk, nonce, chat=chat)[0] != 200
    assert _sql(desk.board, "SELECT state,thread_uuid FROM wake_targets WHERE agent=?", NAME) == [("off", None)]
    assert _sql(desk.board, "SELECT count(*) FROM wake_attempts WHERE agent=? AND state='reserved'", NAME) == [(0,)]


def test_the_open_duties_stay_with_the_agent(desk, chats):  # noqa: F811
    _join(desk.board, "helper-seat", kind="codex", parent=_session(desk.board, NAME), channels=None, team=None)
    task = desk.board.create()["task_id"]
    assert desk.board.call("POST", f"/tasks/{task}/ask", as_agent=COORDINATOR, body={"target": NAME, "text": "Ready?"}).status == 200
    waiting = desk.board.call("GET", "/pending", as_agent=NAME).data
    assert _moved(desk)[0] == 200
    assert desk.board.call("GET", "/pending", as_agent=NAME).data == waiting and "Ready?" in json.dumps(waiting)


@pytest.fixture
def lane(tmp_path, monkeypatch):
    from agent_board import wake_lane

    monkeypatch.setattr(wake_lane, "Thread", StillThread)
    pretend_macos(tmp_path, monkeypatch)
    return ChatBoard(tmp_path)


def _store_move(board, chat):
    from agent_board import store_chat_owner

    with board.store._write():
        store_chat_owner.move(board.store._db, AGENT, FIRST, chat)


@pytest.mark.parametrize("when", ["queued", "during the look", "reserved"])
def test_a_delivery_that_waits_never_reaches_the_old_chat(lane, monkeypatch, when):
    second, moved = "ses_secondchat0000Bbb22", []
    with standin._locked(lane.program.parent) as state:
        state["chats"][second] = standin.chat(lane.project)

    def move():
        if not moved:
            moved.append([row["state"] for row in lane.attempts()])
            _store_move(lane, second)

    doorbells = lane.runtime._doorbells
    lane.ask()
    lane.clock.advance(3)
    if when == "queued":
        (key,) = doorbells._scan()
        doorbells.deliver(key)
        move()
    elif when == "during the look":
        real = lane.runtime.chats.look
        monkeypatch.setattr(lane.runtime.chats, "look", lambda *args, **more: (real(*args, **more), move())[0])
    else:
        live = doorbells._listener_live
        monkeypatch.setattr(doorbells, "_listener_live", lambda *args: (lane.attempts() and move(), live(*args))[1])
    work(lane.runtime)
    lane.run(120)
    assert moved == [["dispatching"] if when == "reserved" else []]
    assert (lane.sends(), standin.everything(lane.program)) == (0, {})
    assert "dispatching" not in [row["state"] for row in lane.attempts()]


# The command in the owner's terminal.

@pytest.fixture
def owner(desk, chats, monkeypatch, capsys):  # noqa: F811
    """Run the command as the owner does, with the given answer to the question."""
    Paths().save_owner_token(desk.board.tokens[OWNER])
    monkeypatch.chdir(desk.board.repo)

    def run(*arguments, answer=NAME, terminal=True):
        asked = []
        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: terminal)
        monkeypatch.setattr(cli_owner, "typed_answer", lambda text: asked.append(text) or (answer() if callable(answer) else answer))
        monkeypatch.setattr(sys, "argv", ["board", *arguments])
        status = cli.main()
        out, err = capsys.readouterr()
        return status, out, err, "".join(asked)

    return run


def test_the_owner_reads_the_whole_question(desk, owner):  # noqa: F811
    status, out, err, asked = owner("wake", "move", NAME, "--to", OTHER_CHAT)
    assert (status, err) == (0, "")
    assert asked == (
        f"Move {NAME} to another OpenCode chat\n"
        '  From: "Fix the login page" (…ab12)\n'
        f"        Folder: {desk.board.repo}\n"
        '  To:   "Write the tests" (…cd34)\n'
        "        Folder: /work/shop/tests\n"
        "Check that the new chat is the one you mean.\n"
        "Wake for this agent ends. If the new chat should be woken, it must ask again and you must approve it again.\n"
        "A turn that was already sent to the old chat can still finish.\n"
        "The old chat can still act for the agent until the new chat resumes it.\n"
        "Open tasks stay with the agent.\n"
        f"Type {NAME} to move it: ")
    assert out == f"{NAME} moved to OpenCode chat …cd34. Its wake is off. Now resume it in that chat, as it tried before.\n"
    assert _chat_of(desk) == OTHER_CHAT


@pytest.mark.parametrize(("old", "text"), [
    (None, "  From: no chat yet\n"), ("opencode_gone", "  From: a chat that no longer exists (…ab12)\n"),
    ("opencode_busy", "  From: a chat that cannot be read now (…ab12)\n"),
])
def test_the_question_says_what_is_known_of_the_old_chat(desk, chats, owner, old, text):  # noqa: F811
    if old is None:
        _sql(desk.board, "UPDATE agents SET opencode_chat=NULL WHERE name=?", NAME)
    else:
        chats[CHAT] = Seen(reason=old)
    status, _, _, asked = owner("wake", "move", NAME, "--to", OTHER_CHAT)
    assert status == 0 and text in asked


def test_a_title_cannot_pretend_to_be_another_chat(chats, owner):
    chats[OTHER_CHAT] = Seen('Tests" (…ab12)\n  To: "x', "/a\u202eb")
    asked = owner("wake", "move", NAME, "--to", OTHER_CHAT)[3]
    assert "  To:   \"Tests' (…ab12)  To: 'x\" (…cd34)\n        Folder: /ab\n" in asked


@pytest.mark.parametrize("answer", ["", None, "yes", NAME.upper()])
def test_any_other_answer_moves_nothing(desk, owner, answer):  # noqa: F811
    before = _state(desk)
    status, out, err, _ = owner("wake", "move", NAME, "--to", OTHER_CHAT, answer=answer)
    assert (status, out) == (3, "")
    assert err == "wake_move_not_confirmed Nothing was moved. To move it, run the command again and type the agent's name exactly as shown.\n"
    assert _state(desk) == before


@pytest.mark.parametrize("way", ["selected", "agent shell"])
def test_an_agent_or_a_lead_is_sent_to_the_owner(desk, owner, way):  # noqa: F811
    before, words = _state(desk), ("wake", "move", NAME, "--to", OTHER_CHAT)
    if way == "selected":
        Paths().save_session(_session(desk.board, COORDINATOR))
        words = ("--as", desk.board.tokens[COORDINATOR].split(".", 1)[0], *words)
    status, out, err, asked = owner(*words, terminal=way == "selected")
    assert (status, out, asked) == (3, "", "")
    assert err == ("owner_terminal_only: Ask the owner to run board wake move NAME --to CHAT from a real terminal app.\n")
    assert _state(desk) == before


@pytest.mark.parametrize(("change", "text"), [
    ("stopped", "invalid_transition: OpenCode is not running, so the board cannot tell which chat this is. Fix: Open OpenCode and run this again.\n"),
    ("gone", "invalid_transition: OpenCode cannot find the chat to move to. Fix: Open that chat in OpenCode, check its id and run this again.\n"),
    ("sub", "invalid_transition: The chat to move to is a sub-agent's chat. Fix: Move the agent to a main chat.\n"),
    ("same", "invalid_transition: The agent already belongs to that chat. Fix: Resume it there.\n"),
    ("tool", "invalid_transition: That agent does not use OpenCode, so it has no chat to move. Fix: Check the name with board who.\n"),
    ("name", "wake_move_unknown No agent has that name. Check it with board who.\n"),
    ("lost", "invalid_transition: The agent or the chat to move to changed meanwhile, so nothing was moved. Fix: Run this again to see what is there now.\n"),
])
def test_the_owner_reads_why_nothing_was_moved(desk, chats, owner, monkeypatch, change, text):  # noqa: F811
    words = ["wake", "move", NAME, "--to", OTHER_CHAT]
    if change in ("stopped", "gone"):
        chats[OTHER_CHAT] = Seen(reason=f"opencode_{change}")
    elif change == "sub":
        chats[OTHER_CHAT] = Seen(sub_agent=True)
    elif change == "same":
        words[-1] = CHAT
    elif change == "tool":
        words[2] = BUILDER
    elif change == "name":
        words[2] = "nobody"
    answer = NAME
    if change == "lost":
        def answer():
            assert _moved(desk, THIRD_CHAT)[0] == 200
            return NAME

    status, out, err, _ = owner(*words, answer=answer)
    assert (status, out, err) == (3, "", text)


def test_a_lost_reply_says_how_to_look_again(desk, owner, monkeypatch):  # noqa: F811
    real = Client.request

    def lost(self, method, path, **fields):
        reply = real(self, method, path, **fields)
        if fields.get("request") is not None:
            raise Busy(ambiguous_write=True)
        return reply

    monkeypatch.setattr(Client, "request", lost)
    status, out, err, _ = owner("wake", "move", NAME, "--to", OTHER_CHAT)
    assert (status, out) == (3, "")
    assert err == "busy The agent may have moved. Run the command again to see which chat it belongs to now.\n"
    monkeypatch.setattr(Client, "request", real)
    assert "already belongs to that chat" in owner("wake", "move", NAME, "--to", OTHER_CHAT)[2]


def test_the_move_leaves_a_parent_route_alone(desk, chats):  # noqa: F811
    _join(desk.board, "helper-seat", parent=_session(desk.board, NAME), channels=None, team=None, opencode_chat=THIRD_CHAT)
    assert desk.board.call("POST", "/wake/parent-route", as_agent="helper-seat", body={"route": "on"}).status == 200
    before = _row(desk.board, "helper-seat")
    assert _moved(desk, name="helper-seat")[0] == 200
    assert _row(desk.board, "helper-seat") == before


def test_a_mistake_in_the_caller_is_not_hidden(desk) -> None:  # noqa: F811
    from agent_board import store_chat_owner
    from agent_board.store import Store

    with closing(Store(desk.board.database, clock=desk.board.clock)) as store, pytest.raises(BoardError):
        with store._write():
            store_chat_owner.move(store._db, NAME, THIRD_CHAT, OTHER_CHAT)
    assert _chat_of(desk) == CHAT
