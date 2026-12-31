"""Which OpenCode chat a binding names, and what every step checks again before it changes anything."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
import json
import multiprocessing
from multiprocessing.synchronize import Event
from pathlib import Path
from queue import Queue
import sqlite3
import time
from types import SimpleNamespace

import pytest

from agent_board import api_wake, api_wake_chat, cli_opencode, store_chat_owner, store_wake, wake_methods
from agent_board.errors import BoardError
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from agent_board.store_identity import Session
from agent_board.wake_opencode import ChatLook, HostUnavailable, OpenCode
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401

NAME = "opener"
CHAT, OTHER_CHAT = "ses_firstchat00000Aab12", "ses_otherchat00000Bcd34"
METHOD = "opencode_session"
PID = 4242
TITLE = "Fix the login page"
_ENQUEUE = PickupRuntime.enqueue_handshake
_CODEX = "11111111-2222-3333-4444-5555555589ab"


@dataclass
class Host:
    """OpenCode as the board sees it. ``during`` runs in the middle of a look, as a slow answer would."""

    folder: str
    title: str = TITLE
    pid: int = PID
    sub_agent: bool = False
    archived: bool = False
    reason: str | None = None
    during: Callable[[], object] | None = None
    looks: list[str] = field(default_factory=list)

    def look(self, chat: str) -> ChatLook:
        self.looks.append(chat)
        if self.during is not None:
            during, self.during = self.during, None
            during()
        if self.reason is not None:
            raise HostUnavailable(self.reason)  # type: ignore[arg-type]
        return ChatLook(self.pid, self.sub_agent, self.archived, self.title, self.folder)


@pytest.fixture
def desk(http_board, monkeypatch, tmp_path):
    host = Host(str(tmp_path / "repository"))
    queued = []
    monkeypatch.setattr(OpenCode, "look", lambda _self, chat, *_, **__: host.look(chat))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", lambda _runtime, job: queued.append(job) or True)
    _sql(http_board, "INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", CHANNEL)
    _join(http_board, NAME)
    return SimpleNamespace(board=http_board, host=host, queued=queued, tmp=tmp_path)


def _join(board, name, kind="opencode", **options):
    with closing(Store(board.database, clock=board.clock)) as store:
        own = {"opencode_chat": CHAT} if kind == "opencode" else {}
        session = store.join(name, kind, **{"channels": [CHANNEL], "team": "claude", **own, **options})
    board.tokens[name] = f"{session.name}@{session.handle}.{session.secret}"
    return session


def _sql(board, statement, *values):
    with closing(sqlite3.connect(board.database, timeout=10)) as db, db:
        return db.execute(statement, values).fetchall()


def _row(board, name=NAME):
    return _sql(board, "SELECT * FROM wake_targets WHERE agent=?", name)


def _all(board):
    return [_sql(board, f"SELECT * FROM {table} ORDER BY rowid") for table in ("wake_targets", "wake_attempts", "events", "inbox")]


def _enable(desk, chat=CHAT, name=NAME, pids=(11, PID)):
    reply = desk.board.call("POST", "/wake/enable", as_agent=name, body={"opencode_session": chat, "opencode_pids": list(pids)})
    return reply.status, reply.data


def _enable_other_chat(desk):
    """The owner moves the agent to another chat, and that chat asks for wake."""
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store, store._write():
        store_chat_owner.move(store._db, NAME, CHAT, OTHER_CHAT)
    return _enable(desk, OTHER_CHAT)


def _owner(desk, **body):
    reply = desk.board.call("POST", "/owner/wake/approve", headers={"Authorization": f"Owner {desk.board.tokens[OWNER]}"}, unix=True, body=body)
    return reply.status, reply.data


def _confirm(desk, nonce, chat=CHAT, name=NAME):
    body = {"nonce": nonce} if chat is None else {"nonce": nonce, "opencode_session": chat}
    reply = desk.board.call("POST", "/wake/confirm", as_agent=name, body=body)
    return reply.status, reply.data


def _refused(reason, code="invalid_transition", status=409):
    return status, {"error": code, "reason": reason}


def _approved(desk):
    assert _enable(desk)[0] == 200
    shown = _owner(desk, agent=NAME)[1]
    assert _owner(desk, agent=NAME, request=shown["request"])[0] == 200
    return desk.queued[-1].nonce


def _ready(desk):
    assert _confirm(desk, _approved(desk)) == (200, {"agent": NAME, "state": "verified"})


def _session(board, name):
    selector, secret = board.tokens[name].split(".", 1)
    return Session(*selector.split("@"), secret)


def _resume(desk, name=NAME):
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
        session = store.resume(_session(desk.board, name), "opencode", opencode_chat=CHAT)
    desk.board.tokens[name] = f"{session.name}@{session.handle}.{session.secret}"


def _detach(desk):
    _sql(desk.board, "UPDATE channels SET git_dir=? WHERE channel=?", str(desk.tmp), CHANNEL)


# Enable.

def test_a_chat_asks_and_waits_for_the_owner(desk):
    status, reply = _enable(desk)
    assert (status, reply) == (200, {"agent": NAME, "state": "pending", "handshake": None, "method": METHOD, "thread": "…ab12"})
    assert desk.host.looks == [CHAT] and desk.queued == []
    stored = _sql(desk.board, """SELECT method,thread_uuid,state,channel,generation,approved_by,
                                 repo_id=(SELECT repo_id FROM channels WHERE channel=w.channel) FROM wake_targets w WHERE agent=?""", NAME)
    assert stored == [(METHOD, CHAT, "pending", CHANNEL, 0, None, 1)]
    # The lead cannot approve this chat, so the lead is not asked to.
    assert _sql(desk.board, "SELECT count(*) FROM events WHERE data LIKE '%approval requested%'") == [(0,)]
    view = desk.board.ok("GET", "/wake", as_agent=NAME)
    assert (view["wake"], view["thread"], view["method"]) == ("pending", "…ab12", METHOD)
    assert "approval_lead" not in view and "control_channel" not in view


@pytest.mark.parametrize(("change", "reason"), [
    ({"reason": "opencode_missing"}, "opencode_missing"),
    ({"reason": "opencode_guard"}, "opencode_guard"),
    ({"reason": "opencode_version"}, "opencode_version"),
    ({"reason": "opencode_stopped"}, "opencode_stopped"),
    ({"reason": "opencode_not_local"}, "opencode_not_local"),
    ({"reason": "opencode_unclear"}, "opencode_unclear"),
    ({"reason": "opencode_busy"}, "opencode_busy"),
    ({"reason": "opencode_gone"}, "opencode_gone"),
    ({"pid": 5}, "opencode_private"),
    ({"sub_agent": True}, "opencode_sub_agent"),
    ({"archived": True}, "opencode_archived"),
    ({"folder": "/"}, "opencode_other_project"),
])
def test_a_chat_that_cannot_be_bound_changes_nothing(desk, change, reason):
    before = _all(desk.board)
    for name, value in change.items():
        setattr(desk.host, name, value)
    assert _enable(desk) == _refused(reason)
    assert _all(desk.board) == before


@pytest.mark.parametrize("step", ["enable", "approve"])
def test_a_project_that_git_cannot_name_now_changes_nothing(desk, monkeypatch, step):
    def fails(_folder, _git_dir):
        raise HostUnavailable("opencode_unclear")

    if step == "approve":
        _enable(desk)
        shown = _owner(desk, agent=NAME)[1]
    before = _all(desk.board)
    monkeypatch.setattr(api_wake_chat, "in_project", fails)
    assert (_enable(desk) if step == "enable" else _owner(desk, agent=NAME, request=shown["request"])) == _refused("opencode_unclear")
    assert _all(desk.board) == before


@pytest.mark.parametrize("place", ["repository", "worktrees/ctx-t2", "repository/sub"])
def test_a_subfolder_and_a_linked_worktree_are_the_same_project(desk, place):
    (desk.tmp / "repository/sub").mkdir()
    desk.host.folder = str(desk.tmp / place)
    assert _enable(desk)[1]["state"] == "pending"


@pytest.mark.parametrize("body", [
    {"opencode_session": "ses_short", "opencode_pids": [1]}, {"opencode_session": _CODEX, "opencode_pids": [1]},
    {"opencode_session": CHAT}, {"opencode_session": CHAT, "opencode_pids": []}, {"opencode_session": CHAT, "opencode_pids": [1] * 9},
    {"opencode_session": CHAT, "opencode_pids": ["1"]}, {"opencode_session": CHAT, "opencode_pids": [0]}, {"opencode_session": CHAT, "opencode_pids": [True]},
    {"opencode_session": CHAT, "opencode_pids": [1], "codex_thread": _CODEX},
])
def test_a_malformed_request_reaches_no_program(desk, body):
    reply = desk.board.call("POST", "/wake/enable", as_agent=NAME, body=body)
    assert (reply.status, reply.data) == (400, {"error": "invalid_input"})
    assert desk.host.looks == []


def test_only_a_live_opencode_agent_with_a_project_may_ask(desk):
    assert _enable(desk, name=BUILDER) == (403, {"error": "not_allowed", "reason": "wake_other_tool"})
    parent = _join(desk.board, "other-opener")
    _join(desk.board, "small-helper", parent=parent, channels=None, team=None, opencode_chat=OTHER_CHAT)
    assert _enable(desk, name="small-helper") == (403, {"error": "not_allowed", "reason": "helper_uses_parent"})
    _sql(desk.board, "UPDATE channels SET git_dir=NULL WHERE channel=?", CHANNEL)
    assert _enable(desk) == _refused("opencode_no_project")
    assert desk.host.looks == []


def test_an_opencode_agent_cannot_bind_another_kind_of_chat(desk):
    reply = desk.board.call("POST", "/wake/enable", as_agent=NAME, body={"codex_thread": _CODEX})
    assert (reply.status, reply.data) == (403, {"error": "not_allowed", "reason": "wake_other_tool"})


def test_one_chat_has_one_holder(desk):
    _join(desk.board, "other-opener")
    _enable(desk)
    before = _all(desk.board)
    assert _enable(desk, name="other-opener") == (403, {"error": "not_allowed", "reason": "chat_in_use", "name": NAME})
    assert _all(desk.board) == before


@pytest.mark.parametrize("change", ["handle", "project", "other holder", "own newer request"])
def test_a_change_during_a_slow_enable_refuses_it(desk, change):
    _join(desk.board, "other-opener")
    token = desk.board.tokens[NAME]

    def during():
        # The answer of OpenCode is still open. A request that needs the store lock and a writer both get through.
        if change == "handle":
            _resume(desk)
        elif change == "project":
            _detach(desk)
        elif change == "other holder":
            assert _enable(desk, name="other-opener")[0] == 200
        else:
            assert _enable_other_chat(desk)[0] == 200
        during.state = _all(desk.board)

    desk.host.during = during
    reply = desk.board.call("POST", "/wake/enable", headers={"Authorization": f"Bearer {token}"}, unix=True, body={
        "opencode_session": CHAT, "opencode_pids": [PID]})
    assert reply.status in (403, 409), reply.data
    assert _all(desk.board) == during.state


def test_a_new_request_ends_the_old_generation(desk):
    _ready(desk)
    assert _sql(desk.board, "SELECT generation FROM wake_targets WHERE agent=?", NAME) == [(1,)]
    assert _enable_other_chat(desk)[1]["state"] == "pending"
    assert _sql(desk.board, "SELECT state,generation,approved_by FROM wake_targets WHERE agent=?", NAME) == [("pending", 0, None)]


# Approve.

def test_the_owner_sees_the_chat_and_approves_it(desk):
    _enable(desk)
    desk.board.clock.advance(120)
    before = _all(desk.board)
    status, shown = _owner(desk, agent=NAME)
    request = shown.pop("request")
    assert (status, shown) == (200, {
        "agent": NAME, "tool": "opencode", "method": METHOD, "thread": "…ab12", "channels": [CHANNEL], "pending_seconds": 120,
        "title": TITLE, "folder": desk.host.folder,
    })
    assert _all(desk.board) == before
    assert _owner(desk, agent=NAME, request=request) == (200, {"agent": NAME, "state": "approved", "handshake": "queued"})
    assert desk.host.looks == [CHAT] * 3
    assert _sql(desk.board, "SELECT state,approved_by FROM wake_targets WHERE agent=?", NAME) == [("approved", OWNER)]


def test_the_title_is_cleaned_and_cut(desk):
    _enable(desk)
    desk.host.title = "a\x1b[2Jb\n\u202e" + "x" * 100
    title = _owner(desk, agent=NAME)[1]["title"]
    assert len(title) == 80 and title.startswith("a[2Jbxx") and title.endswith("…")


def test_a_method_that_cannot_send_is_not_approved(desk, monkeypatch):
    _enable(desk)
    monkeypatch.setitem(wake_methods._BY_NAME, METHOD, replace(wake_methods.capabilities(METHOD), sends=False))
    before = _all(desk.board)
    looked = len(desk.host.looks)
    assert _owner(desk, agent=NAME) == _refused("opencode_not_sending")
    assert _owner(desk, agent=NAME, request="0" * 64) == _refused("opencode_not_sending")
    assert _all(desk.board) == before and len(desk.host.looks) == looked


@pytest.mark.parametrize("step", ["show", "approve"])
@pytest.mark.parametrize(("change", "reason"), [
    ({"reason": "opencode_stopped"}, "opencode_stopped"), ({"reason": "opencode_gone"}, "opencode_gone"),
    ({"archived": True}, "opencode_archived"), ({"folder": "/"}, "opencode_moved"),
])
def test_the_chat_is_read_again_at_each_step_of_the_approval(desk, step, change, reason):
    _enable(desk)
    request = _owner(desk, agent=NAME)[1]["request"]
    before = _all(desk.board)
    for name, value in change.items():
        setattr(desk.host, name, value)
    body = {"agent": NAME} if step == "show" else {"agent": NAME, "request": request}
    assert _owner(desk, **body) == _refused(reason)
    assert _all(desk.board) == before and desk.queued == []


@pytest.mark.parametrize("when", ["before the look", "during the look"])
@pytest.mark.parametrize("change", ["title", "folder", "project", "channel", "handle", "same chat again", "other chat", "disabled"])
def test_an_approval_of_what_the_owner_no_longer_sees_changes_nothing(desk, change, when):
    _enable(desk)
    request = _owner(desk, agent=NAME)[1]["request"]
    (desk.tmp / "repository/sub").mkdir()

    def apply():
        if change == "title":
            desk.host.title = "Another title"
        elif change == "folder":
            desk.host.folder = str(desk.tmp / "repository/sub")
        elif change == "project":
            _detach(desk)
        elif change == "channel":
            _sql(desk.board, "UPDATE wake_targets SET channel=NULL,repo_id=NULL WHERE agent=?", NAME)
        elif change == "handle":
            _resume(desk)
        elif change == "disabled":
            desk.board.ok("POST", "/wake/disable", as_agent=NAME, body={})
        else:
            # Not even a repeated request from the same chat lets the older approval through.
            assert (_enable(desk) if change == "same chat again" else _enable_other_chat(desk))[0] == 200
        apply.state = _all(desk.board)

    if when == "before the look":
        apply()
    else:
        desk.host.during = apply
    status, data = _owner(desk, agent=NAME, request=request)
    assert status in (403, 409), data
    assert _all(desk.board) == apply.state and desk.queued == []


def test_a_lead_cannot_approve_a_chat_it_cannot_recognise(desk):
    _enable(desk)
    before = _all(desk.board)
    reply = desk.board.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": NAME})
    assert (reply.status, reply.data) == _refused("opencode_owner_only", "not_allowed", 403)
    assert _all(desk.board) == before and desk.queued == []


def test_a_lead_still_approves_codex(desk):
    desk.board.ok("POST", "/wake/enable", as_agent=BUILDER, body={"codex_thread": _CODEX})
    assert desk.board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})["state"] == "approved"
    assert desk.host.looks == []


def _approve_slowly(database: Path, request: str, folder: str, looking: Event, go_on: Event, result: "multiprocessing.Queue[str]") -> None:
    wake_methods._BY_NAME[METHOD] = replace(wake_methods.capabilities(METHOD), sends=True)

    class Slow:
        def look(self, _chat: str) -> ChatLook:
            looking.set()
            assert go_on.wait(20)
            return ChatLook(PID, False, False, TITLE, folder)

    with closing(Store(database)) as store:
        try:
            result.put(str(api_wake.owner_approve(store, OWNER, {"agent": NAME, "request": request}, chats=Slow())[0]["state"]))
        except BoardError as error:
            result.put(error.code)


@pytest.mark.parametrize("newer", ["same chat", "other chat", None])
def test_a_slow_approval_loses_to_a_newer_request_in_another_process(desk, newer):
    _enable(desk)
    request = _owner(desk, agent=NAME)[1]["request"]
    context = multiprocessing.get_context("spawn")
    looking, go_on, result = context.Event(), context.Event(), context.Queue()
    worker = context.Process(target=_approve_slowly, args=(desk.board.database, request, desk.host.folder, looking, go_on, result))
    worker.start()
    try:
        assert looking.wait(20)
        if newer is not None:
            assert (_enable(desk) if newer == "same chat" else _enable_other_chat(desk))[0] == 200
        before = _all(desk.board)
        go_on.set()
        answer = result.get(timeout=20)
    finally:
        go_on.set()
        worker.join(timeout=20)
    if newer is None:
        assert answer == "approved"
    else:
        assert answer == "not_allowed"
        assert _all(desk.board) == before


# Confirm.

def test_the_bound_chat_confirms_and_gets_a_new_generation(desk):
    _ready(desk)
    assert _sql(desk.board, "SELECT state,generation,session_handle,thread_uuid,nonce_hash FROM wake_targets WHERE agent=?", NAME) == [
        ("verified", 1, desk.board.tokens[NAME].split("@")[1].split(".")[0], CHAT, None)]
    view = desk.board.ok("GET", "/wake", as_agent=NAME)
    assert (view["wake"], view["binding_state"], view["method"], view["thread"]) == ("verified", "ready", METHOD, "…ab12")


def test_a_wrong_chat_burns_the_confirmation(desk):
    nonce = _approved(desk)
    assert _confirm(desk, nonce, OTHER_CHAT) == (200, {"agent": NAME, "state": "failed"})
    assert _sql(desk.board, "SELECT state,generation,nonce_hash,thread_uuid FROM wake_targets WHERE agent=?", NAME) == [("failed", 0, None, CHAT)]
    assert _confirm(desk, nonce) == (403, {"error": "not_allowed", "reason": "wake_code_unknown"})


def test_another_agent_burns_the_confirmation_as_today(desk):
    _join(desk.board, "other-opener")
    nonce = _approved(desk)
    assert _confirm(desk, nonce, name="other-opener")[1] == {"agent": "other-opener", "state": "failed"}
    assert _sql(desk.board, "SELECT state FROM wake_targets WHERE agent=?", NAME) == [("failed",)]


@pytest.mark.parametrize(("chat", "change", "reason"), [
    (None, {}, "opencode_no_chat"), (CHAT, {"folder": "/"}, "opencode_moved"), (CHAT, {"reason": "opencode_stopped"}, "opencode_stopped"),
    (CHAT, {"reason": "opencode_gone"}, "opencode_gone"), (CHAT, {"archived": True}, "opencode_archived"),
])
def test_a_confirmation_that_cannot_be_checked_is_refused_and_can_be_repeated(desk, chat, change, reason):
    nonce = _approved(desk)
    before, normal = _all(desk.board), replace(desk.host)
    for name, value in change.items():
        setattr(desk.host, name, value)
    assert _confirm(desk, nonce, chat) == _refused(reason)
    assert _all(desk.board) == before
    for name in change:
        setattr(desk.host, name, getattr(normal, name))
    assert _confirm(desk, nonce)[1]["state"] == "verified"


@pytest.mark.parametrize("when", ["before the look", "during the look"])
@pytest.mark.parametrize("change", ["project", "handle", "new request", "disabled"])
def test_a_confirmation_of_a_changed_binding_never_verifies(desk, change, when):
    nonce = _approved(desk)
    token = desk.board.tokens[NAME]

    def apply():
        {"project": lambda: _detach(desk), "handle": lambda: _resume(desk), "new request": lambda: _enable_other_chat(desk),
         "disabled": lambda: desk.board.ok("POST", "/wake/disable", as_agent=NAME, body={})}[change]()

    if when == "before the look":
        apply()
    else:
        desk.host.during = apply
    looked = len(desk.host.looks)
    reply = desk.board.call("POST", "/wake/confirm", headers={"Authorization": f"Bearer {token}"}, unix=True, body={"nonce": nonce, "opencode_session": CHAT})
    assert reply.data.get("state") != "verified"
    if when == "during the look":
        assert len(desk.host.looks) > looked and desk.host.during is None
    assert _sql(desk.board, "SELECT count(*) FROM wake_targets WHERE state='verified' OR generation>0") == [(0,)]


def test_an_old_confirmation_expires(desk):
    nonce = _approved(desk)
    desk.board.clock.advance(601)
    assert _confirm(desk, nonce)[1] == {"agent": NAME, "state": "expired"}


def test_codex_ignores_an_inherited_chat_id_and_never_looks(desk):
    desk.board.ok("POST", "/wake/enable", as_agent=BUILDER, body={"codex_thread": _CODEX})
    desk.board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})
    assert _confirm(desk, desk.queued[-1].nonce, CHAT, BUILDER) == (200, {"agent": BUILDER, "state": "verified"})
    assert desk.host.looks == []


# Renew, disable, new session.

@pytest.mark.parametrize("path", ["activity", "pending page"])
@pytest.mark.parametrize(("change", "renewed"), [(None, True), ("project", False)])
def test_a_binding_is_renewed_only_for_the_same_project(desk, change, renewed, path):
    _ready(desk)
    expires = "SELECT expires_at FROM wake_targets WHERE agent=?"
    ((before,),) = _sql(desk.board, expires, NAME)
    desk.board.clock.advance(1000)
    if change:
        _sql(desk.board, "UPDATE channels SET git_dir=NULL WHERE channel=?", CHANNEL)
    if path == "activity":
        desk.board.ok("GET", "/wake", as_agent=NAME)
    else:
        desk.board.ok("GET", "/pending?mode=wake", as_agent=NAME)
    # A page renews only once it has been delivered, so its reader can be here first.
    until = time.monotonic() + (20 if renewed else 1)
    while (after := _sql(desk.board, expires, NAME)[0][0]) == before and time.monotonic() < until:
        time.sleep(0.01)
    assert (after > before) is renewed
    assert desk.host.looks == [CHAT] * 4


def test_a_new_session_ends_the_binding(desk):
    _ready(desk)
    _resume(desk)
    assert _sql(desk.board, "SELECT state,thread_uuid FROM wake_targets WHERE agent=?", NAME) == [("stale", CHAT)]
    assert desk.board.ok("GET", "/wake", as_agent=NAME)["wake"] == "stale"


def test_disable_works_with_opencode_closed(desk):
    _ready(desk)
    desk.host.reason = "opencode_stopped"
    assert desk.board.ok("POST", "/wake/disable", as_agent=NAME, body={}) == {"agent": NAME, "state": "off", "approval": "kept"}
    assert desk.board.ok("GET", "/wake", as_agent=NAME)["wake"] == "off"


def test_codex_availability_says_nothing_about_opencode(desk):
    # No Codex program exists in this test, and the binding still reads as it is stored.
    _ready(desk)
    assert desk.board.ok("GET", "/wake", as_agent=NAME)["wake"] == "verified"


def test_a_confirmation_never_reaches_the_codex_program(desk, monkeypatch):
    ran, sent = [], Queue()
    monkeypatch.setattr(OpenCode, "send", lambda _self, chat, notice, text: sent.put((chat, notice, text)) or "accepted")
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", _ENQUEUE)
    monkeypatch.setattr(PickupRuntime, "_wake_available", True, raising=False)
    monkeypatch.setattr(PickupRuntime, "_dispatch", lambda _runtime, job: ran.append(job))
    _enable(desk)
    shown = _owner(desk, agent=NAME)[1]
    assert _owner(desk, agent=NAME, request=shown["request"])[1]["handshake"] == "queued"
    chat, notice, text = sent.get(timeout=10)
    selector = desk.board.tokens[NAME].split(".", 1)[0]
    assert (ran, chat, len(notice)) == ([], CHAT, 36)
    prefix = f"Agent Board: to confirm wake for this window run: board --as {selector} wake confirm w-"
    assert text.startswith(prefix) and _confirm(desk, "w-" + text.removeprefix(prefix)) == (200, {"agent": NAME, "state": "verified"})


@pytest.mark.parametrize(("chat", "result", "attempt", "charges", "sends"), [
    ({"reason": "opencode_stopped"}, "accepted", "unavailable", 0, 0), ({"interrupted": False}, "accepted", "unavailable", 0, 0),
    ({"reason": "opencode_unclear"}, "accepted", "unavailable", 0, 0),
    ({"interrupted": True}, "accepted", "unavailable", 0, 0), ({"interrupted": True, "asks": True}, "accepted", "unavailable", 0, 0),
    ({"folder": "/"}, "accepted", "unavailable", 0, 0), ({}, "refused", "unavailable", 0, 1), ({}, "unknown", "ambiguous", 1, 1),
])
def test_a_confirmation_that_cannot_go_out_is_not_charged(desk, monkeypatch, chat, result, attempt, charges, sends):
    sent = []
    monkeypatch.setattr(OpenCode, "send", lambda _self, chat, *_: sent.append(chat) or result)
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", _ENQUEUE)
    _enable(desk)
    shown = _owner(desk, agent=NAME)[1]
    looks, look = len(desk.host.looks), desk.host.look

    def changed(name):
        # The approval looks first. The confirmation looks again, right before it sends.
        if len(desk.host.looks) > looks:
            for field_name, value in chat.items():
                if field_name not in ("interrupted", "asks"):
                    setattr(desk.host, field_name, value)
        found = look(name)
        is_second = len(desk.host.looks) > looks + 1
        return replace(found, was_interrupted=is_second and "interrupted" in chat, runs_again=chat.get("interrupted"),
                       asks_person=is_second and "asks" in chat)

    monkeypatch.setattr(desk.host, "look", changed)
    assert _owner(desk, agent=NAME, request=shown["request"])[1]["handshake"] == "queued"
    until = time.monotonic() + 10
    while (found := _sql(desk.board, "SELECT state FROM wake_attempts")) != [(attempt,)]:
        assert time.monotonic() < until, found
        time.sleep(0.02)
    assert (_sql(desk.board, "SELECT count(*) FROM wake_budget_charges"), len(sent)) == ([(charges,)], sends)
    view = desk.board.ok("GET", "/wake", as_agent=NAME)
    reason = chat.get("reason") or ("interrupted" if "interrupted" in chat else "opencode_moved" if chat else None)
    # Nothing repeats a confirmation, so it must not read as if it went out by itself later.
    assert view.get("unavailable_reason") == ("interrupted_unconfirmed" if chat.get("interrupted") else reason)
    assert reason is None or view["unavailable_reason"] in cli_opencode.WAITS


@pytest.mark.parametrize(("where", "attempt", "charges"), [("look", "failed", 0), ("send", "ambiguous", 1)])
def test_a_confirmation_is_closed_after_a_crash_and_the_next_one_works(desk, monkeypatch, caplog, where, attempt, charges):
    crash = [False]

    def crashing(result):
        if crash[0]:
            crash[0] = False
            raise RuntimeError(f"private words about {CHAT}")
        return result

    sent = Queue()
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", _ENQUEUE)
    monkeypatch.setattr(OpenCode, "send", lambda _self, chat, _notice, text: crashing("accepted") if where == "send" and crash[0]
                        else sent.put(text) or "accepted")
    _enable(desk)
    shown = _owner(desk, agent=NAME)[1]
    look, looks = desk.host.look, len(desk.host.looks)

    def looked(chat):
        found = look(chat)
        # The approval looks first, and the lane after it.
        if len(desk.host.looks) == looks + 2:
            crash[0] = True
            if where == "look":
                crashing(None)
        return found

    monkeypatch.setattr(desk.host, "look", looked)
    assert _owner(desk, agent=NAME, request=shown["request"])[1]["handshake"] == "queued"
    until = time.monotonic() + 10
    while (found := _sql(desk.board, "SELECT state FROM wake_attempts")) != [(attempt,)]:
        assert time.monotonic() < until, found
        time.sleep(0.02)
    assert _sql(desk.board, "SELECT count(*) FROM wake_budget_charges") == [(charges,)] and sent.empty()
    # The worker is still there: the approved chat asks again and gets its code.
    desk.board.clock.advance(3700)
    assert _enable(desk)[1]["handshake"] == "queued"
    text = sent.get(timeout=10)
    assert _confirm(desk, text.rsplit(" ", 1)[1])[1]["state"] == "verified"
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "wake_confirmation_crashed" in logged and CHAT not in logged


# Nothing private stays behind.

def test_title_and_folder_reach_only_the_owner(desk, caplog):
    marks = ("MARKTITLE", "markfolder")
    (desk.tmp / "repository/markfolder").mkdir()
    desk.host.title, desk.host.folder = marks[0], str(desk.tmp / "repository/markfolder")
    caplog.set_level("DEBUG")
    replies = [_enable(desk)]
    shown = _owner(desk, agent=NAME)[1]
    assert shown["title"] == marks[0] and shown["folder"].endswith(marks[1])
    replies += [_owner(desk, agent=NAME, request=shown["request"]), _confirm(desk, desk.queued[-1].nonce)]
    desk.host.folder = f"/{marks[1]}"
    replies += [_enable(desk), desk.board.call("GET", "/wake", as_agent=NAME).data]
    text = json.dumps(replies)
    assert not any(mark in text for mark in marks) and CHAT not in text
    assert not any(mark in caplog.text for mark in (*marks, CHAT))
    raw = b"".join(path.read_bytes() for path in desk.board.database.parent.glob(f"{desk.board.database.name}*"))
    assert not any(mark.encode() in raw for mark in marks)


def test_the_look_never_runs_inside_a_transaction(desk):
    # During every look, another process can write and the server answers a request that needs its store.
    def check():
        _sql(desk.board, "UPDATE agents SET kind=kind WHERE name=?", BUILDER)
        assert desk.board.call("GET", "/wake", as_agent=BUILDER).status == 200
        check.ran += 1

    check.ran = 0
    desk.host.during = check
    _enable(desk)
    desk.host.during = check
    shown = _owner(desk, agent=NAME)[1]
    desk.host.during = check
    _owner(desk, agent=NAME, request=shown["request"])
    desk.host.during = check
    _confirm(desk, desk.queued[-1].nonce)
    assert check.ran == 4


def test_the_store_refuses_a_chat_without_a_project(desk):
    with closing(Store(desk.board.database, clock=desk.board.clock)) as store:
        store._db.execute("UPDATE channels SET git_dir=NULL")
        store._db.commit()
        with pytest.raises(BoardError) as error, store._write() as now:
            store_wake.enable(store._db, NAME, desk.board.tokens[NAME].split("@")[1].split(".")[0], CHAT, now, method=METHOD)
        assert error.value.details == {"reason": "opencode_no_project"}
