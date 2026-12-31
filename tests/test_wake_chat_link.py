"""One chat that joined under two names: which of them the board may wake there."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import subprocess
from threading import Barrier, Condition
from types import SimpleNamespace

import pytest

from agent_board import api_wake, health, pickup_runtime, store_wake, store_wake_dispatch as dispatch
from agent_board.cli_errors import fix_line
from agent_board.clock import FakeClock
from agent_board.errors import IdentityConflict, InvalidTransition, NotAllowed
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_wake import BINDING_LEASE_SECONDS
from agent_board.store_threads import AllBoards
from agent_board.wake_channel_registry import ChannelRegistry
from agent_board.wake_codex import DoorbellJob, WakeResult
from helpers_server import http_board  # noqa: F401
from test_cli import BOARD
from test_join_cli import join
from waits import MUST_HAPPEN

OTHER_CHAT = "24242424-2424-4242-8242-242424242424"
CHAT = "13131313-1313-4313-8313-131313131313"
CHANNEL = "studio"
LEAD, FIRST, SECOND = "studio-lead", "codex-builder", "codex-builder-2"


class Studio:
    """A real store and runtime. Only the clock and the host program are stand-ins."""

    def __init__(self, store, clock, monkeypatch, project):
        self.store, self.db, self.clock, self.sent, self.jobs = store, store._db, clock, [], []
        store.bootstrap_owner(channels=[CHANNEL])
        self.sessions = {name: store.join(name, kind, channels=[CHANNEL])
                         for name, kind in ((LEAD, "claude"), (FIRST, "codex"), (SECOND, "codex"))}
        store.coordinator_take(LEAD, CHANNEL)
        with store._write():
            if project:
                store._db.execute("UPDATE channels SET git_dir='fixture.git',repo_id=? WHERE channel=?", ("a" * 32, CHANNEL))
            store._db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES(1,?)", (CHANNEL,))
        monkeypatch.setattr(pickup_runtime, "run_wake", lambda job, **_: self.sent.append(job) or WakeResult("sent", None, 0.0))
        self.runtime = pickup_runtime.PickupRuntime(store, Paths(), lambda: None, version_probe=lambda *_: "supported")
        self.runtime.configure_host_wake(SimpleNamespace(_changed=Condition(), _waits={}, _last_wait={}, _episode_clock=clock.now))
        self.runtime._wake_available = True

    def call(self, name, action, **values):
        reply = api_wake.dispatch(self.store, name, self.sessions[name].handle, "POST", f"/wake/{action}", values, wake_available=True)
        return api_wake.complete(self.store, reply, lambda job: self.jobs.append(job) or True)

    def ask(self, name, chat=CHAT):
        return self.call(name, "enable", codex_thread=chat)["state"]

    def approve(self, name):
        """The owner reads the request in the terminal and approves it."""
        shown, _ = api_wake.owner_approve(self.store, "owner", {"agent": name})
        reply = api_wake.owner_approve(self.store, "owner", {"agent": name, "request": shown["request"]})
        return api_wake.complete(self.store, reply, lambda job: self.jobs.append(job) or True)["state"]

    def confirm(self, name):
        """The notice with the code came into the chat, and the chat runs its command."""
        return self.call(name, "confirm", nonce=self.jobs[-1].nonce)["state"]

    def wake_on(self, name, chat=CHAT):
        assert (self.ask(name, chat), self.approve(name), self.confirm(name)) == ("pending", "approved", "verified")

    def rejoin(self, name):
        """The same agent continues in another window, which ends its earlier session."""
        self.sessions[name] = self.store.resume(self.sessions[name], "codex")

    def show(self, name):
        return api_wake.dispatch(self.store, name, self.sessions[name].handle, "GET", "/wake", {}, wake_available=True)[0]

    def row(self, name):
        with self.store._read():
            return self.db.execute("SELECT * FROM wake_targets WHERE agent=?", (name,)).fetchone()

    def work(self, name):
        """Give the agent a task and let the board deliver what is due. Return the chats that got a notice."""
        self.store.create_task(LEAD, CHANNEL, "Fixture", team="codex", builder=name)
        self.clock.advance(dispatch.COALESCE_SECONDS)
        self.sent.clear()
        for key in self.runtime._doorbells._scan():
            self.runtime._doorbells.deliver(key)
        return [job.thread_id for job in self.sent if isinstance(job, DoorbellJob)]


@pytest.fixture
def studio(tmp_path, monkeypatch, request):
    clock = FakeClock(1_000)
    with closing(Store(tmp_path / "studio.sqlite", clock=clock)) as store:
        opened = Studio(store, clock, monkeypatch, getattr(request, "param", "project") == "project")
        try:
            yield opened
        finally:
            opened.runtime.stop()


def test_a_chat_gets_wake_under_its_second_name_after_the_first_name_turned_it_off(studio):
    """The owner's case: codex-builder joined, turned wake off, and the same chat joined again as codex-builder-2."""
    studio.wake_on(FIRST)
    studio.call(FIRST, "disable")
    studio.clock.advance(3600)
    studio.wake_on(SECOND)
    assert studio.work(SECOND) == [CHAT]
    assert studio.work(FIRST) == []


def _failed(studio):
    studio.ask(FIRST)
    studio.approve(FIRST)
    assert studio.call(SECOND, "confirm", nonce=studio.jobs[-1].nonce)["state"] == "failed"


def _stale(studio):
    studio.wake_on(FIRST)
    studio.rejoin(FIRST)
    assert studio.row(FIRST)["state"] == "stale"


def _confirmation_over(studio):
    studio.ask(FIRST)
    studio.approve(FIRST)
    studio.clock.advance(600)


def _confirmed_too_late(studio):
    _confirmation_over(studio)
    assert studio.confirm(FIRST) == "expired"


def _lease_over(studio):
    studio.wake_on(FIRST)
    studio.clock.advance(BINDING_LEASE_SECONDS)


def _request_of_a_replaced_session(studio):
    studio.ask(FIRST)
    studio.rejoin(FIRST)
    assert studio.row(FIRST)["state"] == "pending"


def _revoked_by_the_lead(studio):
    studio.wake_on(FIRST)
    studio.call(LEAD, "disable", agent=FIRST)


def _request_taken_back(studio):
    studio.ask(FIRST)
    studio.call(FIRST, "disable")


@pytest.mark.parametrize("end", [
    _failed, _stale, _confirmation_over, _confirmed_too_late, _lease_over, _request_of_a_replaced_session, _revoked_by_the_lead,
    _request_taken_back,
])
def test_a_wake_that_nobody_uses_lets_the_chat_go(studio, end):
    end(studio)
    floor = studio.row(FIRST)["generation_floor"]
    assert studio.ask(SECOND) == "pending"
    left, taken = studio.row(FIRST), studio.row(SECOND)
    assert (left["method"], left["thread_uuid"], left["state"], left["approved_by"], left["nonce_hash"], left["generation"]) == (
        "none", None, "off", None, None, 0)
    assert left["generation_floor"] == floor
    assert (taken["thread_uuid"], taken["approved_by"], taken["session_handle"]) == (CHAT, None, studio.sessions[SECOND].handle)


def _waits_for_the_owner(studio):
    studio.ask(FIRST)
    studio.clock.advance(30 * 24 * 3600)


def _confirmation_under_way(studio):
    studio.ask(FIRST)
    studio.approve(FIRST)
    studio.clock.advance(599)


def _approved_and_the_code_is_held_back(studio):
    """The limit of one confirmation in five minutes leaves an approval that the chat may still use."""
    studio.wake_on(FIRST)
    studio.call(LEAD, "disable", agent=FIRST)
    assert (studio.ask(FIRST), studio.approve(FIRST)) == ("pending", "approved")
    assert studio.row(FIRST)["nonce_until"] is None
    studio.clock.advance(599)


def _verified(studio):
    studio.wake_on(FIRST)
    studio.clock.advance(BINDING_LEASE_SECONDS - 1)


@pytest.mark.parametrize("use", [
    _waits_for_the_owner, _confirmation_under_way, _approved_and_the_code_is_held_back, _verified,
])
def test_a_wake_in_use_keeps_its_chat(studio, use):
    use(studio)
    before = tuple(studio.row(FIRST))
    with pytest.raises(NotAllowed) as refused:
        studio.ask(SECOND)
    assert refused.value.details == {"reason": "chat_in_use", "name": FIRST}
    assert fix_line(refused.value, None).splitlines() == [
        "not_allowed: This chat is already set up for wake as codex-builder.",
        "Fix: Run board --as codex-builder@HANDLE wake disable in this chat, or ask the channel lead to run"
        " board wake disable codex-builder. Then enable wake again.",
    ]
    assert tuple(studio.row(FIRST)) == before and studio.row(SECOND) is None


@pytest.mark.parametrize("studio", ["no project"], indirect=True)
def test_a_working_wake_without_a_project_keeps_its_chat(studio):
    """Such a wake works, but its row has no lease to show for it: generation 0 and no end."""
    studio.wake_on(FIRST)
    assert (studio.row(FIRST)["generation"], studio.row(FIRST)["expires_at"]) == (0, None)
    studio.clock.advance(BINDING_LEASE_SECONDS)
    with pytest.raises(NotAllowed) as refused:
        studio.ask(SECOND)
    assert refused.value.details == {"reason": "chat_in_use", "name": FIRST}
    assert studio.row(FIRST)["state"] == "verified"
    studio.call(FIRST, "disable")
    studio.wake_on(SECOND)


@pytest.mark.parametrize("studio", ["no project"], indirect=True)
def test_an_agent_that_continues_elsewhere_leaves_its_chat_without_an_approval(studio, tmp_path):
    """A known limit: a wake without an end does not pin its agent to the chat. The next name still starts at a request."""
    studio.wake_on(FIRST)
    studio.sessions[FIRST] = studio.store.resume_join(studio.sessions[FIRST], "codex", cwd=tmp_path, codex_thread=OTHER_CHAT)
    assert studio.row(FIRST)["state"] == "stale"
    assert studio.ask(SECOND) == "pending" and studio.row(SECOND)["approved_by"] is None
    assert studio.ask(FIRST, OTHER_CHAT) == "pending"


@pytest.mark.parametrize("who", [FIRST, LEAD])
@pytest.mark.parametrize("use", [_waits_for_the_owner, _confirmation_under_way, _verified])
def test_the_printed_step_frees_the_chat(studio, use, who):
    use(studio)
    studio.call(who, "disable", **({} if who == FIRST else {"agent": FIRST}))
    studio.clock.advance(300)
    studio.wake_on(SECOND)


def test_a_refusal_does_not_name_an_agent_of_another_channel(studio):
    studio.wake_on(FIRST)
    studio.sessions["stranger"] = studio.store.join("stranger", "codex", channels=["elsewhere"])
    with pytest.raises(NotAllowed) as refused:
        studio.ask("stranger")
    assert refused.value.details == {"reason": "chat_in_use", "name": None}
    assert fix_line(refused.value, None).splitlines() == [
        "not_allowed: This chat is already set up for wake as another agent.",
        "Fix: Turn wake off under the name this chat used before, then enable it again.",
    ]


def test_two_names_that_ask_at_the_same_moment_leave_one_holder(studio, tmp_path):
    studio.wake_on(FIRST)
    studio.call(FIRST, "disable")
    third = "codex-builder-3"
    studio.sessions[third] = studio.store.join(third, "codex", channels=[CHANNEL])
    gate = Barrier(2)

    def ask(name):
        with closing(Store(tmp_path / "studio.sqlite", clock=studio.clock)) as store:
            gate.wait()
            try:
                return api_wake.dispatch(store, name, studio.sessions[name].handle, "POST", "/wake/enable", {"codex_thread": CHAT},
                                         wake_available=True)[0]["state"]
            except NotAllowed as error:
                return error.details["reason"]

    with ThreadPoolExecutor(2) as pool:
        answers = dict(zip((SECOND, third), pool.map(ask, (SECOND, third)), strict=True))
    assert sorted(answers.values()) == ["chat_in_use", "pending"]
    winner = next(name for name, answer in answers.items() if answer == "pending")
    with studio.store._read():
        holders = [row["agent"] for row in studio.db.execute("SELECT agent FROM wake_targets WHERE thread_uuid=?", (CHAT,))]
    assert holders == [winner]


def test_an_approval_of_the_old_request_never_reaches_the_new_name(studio):
    """The owner still reads the first request when its session ends and the second name asks."""
    studio.ask(FIRST)
    shown, _ = api_wake.owner_approve(studio.store, "owner", {"agent": FIRST})
    studio.rejoin(FIRST)
    assert studio.ask(SECOND) == "pending"
    for name in (FIRST, SECOND):
        with pytest.raises(NotAllowed):
            api_wake.owner_approve(studio.store, "owner", {"agent": name, "request": shown["request"]})
    with pytest.raises(NotAllowed) as refused:  # The lead approves by the name in an old notice.
        studio.call(LEAD, "approve", agent=FIRST)
    assert refused.value.details == {"reason": "wake_not_pending"}
    assert studio.row(SECOND)["state"] == "pending" and studio.row(FIRST)["approved_by"] is None


def test_a_worker_that_stopped_before_the_send_sends_nothing_for_the_old_name(studio, monkeypatch):
    """The notice for the first name is leased when the chat changes hands. The worker goes on after that."""
    studio.wake_on(FIRST)
    studio.store.create_task(LEAD, CHANNEL, "Fixture", team="codex", builder=FIRST)
    old = dispatch.BindingKey(FIRST, studio.row(FIRST)["generation"])
    studio.clock.advance(dispatch.COALESCE_SECONDS)
    can_send, asked = dispatch.can_send, []

    def change_hands_first(db, *args, **kwargs):
        if not asked:
            asked.append(db.execute("SELECT state FROM wake_dispatch WHERE agent=?", (FIRST,)).fetchone()["state"])
            store_wake.disable(db, FIRST, studio.sessions[FIRST].handle, studio.clock.now())
            assert store_wake.enable(db, SECOND, studio.sessions[SECOND].handle, CHAT, studio.clock.now()) == "pending"
        return can_send(db, *args, **kwargs)

    monkeypatch.setattr(dispatch, "can_send", change_hands_first)
    studio.runtime._doorbells.deliver(old)
    assert asked and studio.sent == []


def test_an_old_confirmation_does_no_harm_after_the_chat_changed_hands(studio):
    _confirmation_over(studio)
    late = studio.jobs[-1]
    assert studio.ask(SECOND) == "pending"
    assert studio.runtime.enqueue_handshake(late) is False and studio.sent == []
    with studio.store._read():
        attempts = [row["state"] for row in studio.db.execute("SELECT state FROM wake_attempts WHERE agent=?", (FIRST,))]
    assert attempts == ["cancelled"]
    with pytest.raises(NotAllowed) as refused:
        studio.call(FIRST, "confirm", nonce=late.nonce)
    assert refused.value.details == {"reason": "wake_code_unknown"}
    assert studio.row(SECOND)["state"] == "pending"


def test_the_old_name_keeps_its_work_and_can_wake_in_another_chat(studio):
    studio.wake_on(FIRST)
    studio.store.create_task(LEAD, CHANNEL, "Fixture", team="codex", builder=FIRST)
    old = studio.row(FIRST)["generation"]
    studio.call(FIRST, "disable")
    studio.wake_on(SECOND)
    assert (studio.show(FIRST)["wake"], studio.show(FIRST)["thread"]) == ("off", None)
    assert (studio.show(SECOND)["wake"], studio.show(SECOND)["thread"]) == ("verified", "…1313")
    studio.clock.advance(3600)
    with studio.store._read() as now:
        waiting = health.read_health(studio.db, AllBoards(), CHANNEL, now)[CHANNEL].unreachable
    assert [(item.agent, item.state) for item in waiting] == [(FIRST, "not_reachable")]
    studio.wake_on(FIRST, OTHER_CHAT)
    assert studio.row(FIRST)["generation"] == old + 1
    assert studio.work(FIRST) == [OTHER_CHAT]
    assert studio.row(SECOND)["state"] == "verified"


def test_an_old_helper_that_loses_its_chat_keeps_the_copies_to_its_parent(studio):
    """A helper cannot ask for wake now, but a row from an older version can still hold a chat."""
    studio.wake_on(FIRST)
    studio.call(FIRST, "disable")
    with studio.store._write():
        studio.db.execute("UPDATE agents SET joined_by=? WHERE name=?", (LEAD, FIRST))
    assert studio.ask(SECOND) == "pending"
    assert (studio.row(FIRST)["method"], studio.row(FIRST)["thread_uuid"]) == ("parent", None)
    assert studio.show(FIRST)["parent_route"] == "on"


def test_a_claude_connector_waits_for_a_chat_in_use_and_only_enable_moves_the_link(studio):
    first, second = "claude-one", "claude-two"
    for name in (first, second):
        studio.sessions[name] = studio.store.join(name, "claude", channels=[CHANNEL])

    def register(channels, name):
        lease = api_wake.register_channel(studio.store, channels, name, studio.sessions[name].handle,
                                          {"binding": CHAT, "instance": OTHER_CHAT if name == first else CHAT}, capacity=4)
        lease.polling = False

    def ask(channels, name):
        return api_wake.dispatch(studio.store, name, studio.sessions[name].handle, "POST", "/wake/enable",
                                 {"claude_channel": CHAT}, wake_available=True, channels=channels)[0]["state"]

    channels = ChannelRegistry()
    register(channels, first)
    assert ask(channels, first) == "pending"
    with pytest.raises(InvalidTransition) as refused:
        register(ChannelRegistry(), second)  # Also after a restart, when no terminal is connected yet.
    assert refused.value.details == {"reason": "chat_in_use"}

    studio.call(first, "disable")
    with pytest.raises(InvalidTransition) as refused:  # The first terminal is still connected.
        register(channels, second)
    assert refused.value.details == {"reason": "chat_in_use"}
    assert channels.connected(first, studio.sessions[first].handle, CHAT)

    channels = ChannelRegistry()  # Its lease ended with the terminal.
    register(channels, second)
    assert studio.row(first)["thread_uuid"] == CHAT and studio.row(second) is None
    assert ask(channels, second) == "pending"
    assert studio.row(first)["thread_uuid"] is None


def test_an_opencode_agent_gets_an_unused_link_only_in_its_own_chat(studio):
    chat, method = "ses_0123456789abcdefABCDEFGHIJ", "opencode_session"
    names = {"open-one": chat, "open-two": chat, "open-three": "ses_9876543210abcdefABCDEFGHIJ"}
    for name, own in names.items():
        studio.sessions[name] = studio.store.join(name, "opencode", channels=[CHANNEL], opencode_chat=own)

    def ask(name):
        with studio.store._write() as now:
            return store_wake.enable(studio.db, name, studio.sessions[name].handle, chat, now, method=method)

    assert ask("open-one") == "pending"
    with pytest.raises(NotAllowed) as refused:
        ask("open-two")
    assert refused.value.details == {"reason": "chat_in_use", "name": "open-one"}
    studio.call("open-one", "disable")
    with pytest.raises(IdentityConflict) as moved:
        ask("open-three")
    assert moved.value.details == {"reason": "other_chat", "name": "open-three"}
    assert ask("open-two") == "pending" and studio.row("open-one")["thread_uuid"] is None


@pytest.mark.parametrize("caller,action,values,reason", [
    (SECOND, "enable", {"claude_channel": CHAT}, "wake_other_tool"),
    (SECOND, "confirm", {"nonce": "w-0123456789abcdef"}, "wake_code_unknown"),
    (SECOND, "approve", {"agent": SECOND}, "wake_not_approver"),
    (LEAD, "approve", {"agent": SECOND}, "wake_not_pending"),
])
def test_a_refusal_on_the_way_to_wake_says_why(studio, caller, action, values, reason):
    with pytest.raises(NotAllowed) as refused:
        studio.call(caller, action, **values)
    assert refused.value.details == {"reason": reason}
    assert " Fix: " in fix_line(refused.value, None)


def test_the_refusal_reaches_the_command_line_with_the_name(http_board):  # noqa: F811
    first, second = (join("join", name, "--kind", "codex", "--channel", "general", cwd=http_board.repo)
                     for name in ("codex-builder-window", "codex-builder-chat"))

    def in_chat(selector, *args):
        env = {key: value for key, value in os.environ.items() if key not in {"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "BOARD_AS"}}
        return subprocess.run([BOARD, "--as", selector, "wake", *args], cwd=http_board.repo, env={**env, "CODEX_THREAD_ID": CHAT},
                              capture_output=True, text=True, timeout=MUST_HAPPEN)

    assert in_chat(first, "enable", "--codex-thread", CHAT).returncode == 0
    refused = in_chat(second, "enable", "--codex-thread", CHAT)
    assert refused.returncode != 0 and refused.stderr.splitlines() == [
        "not_allowed: This chat is already set up for wake as codex-builder-window.",
        "Fix: Run board --as codex-builder-window@HANDLE wake disable in this chat, or ask the channel lead to run"
        " board wake disable codex-builder-window. Then enable wake again.",
    ]
    assert in_chat(first, "disable").returncode == 0
    assert in_chat(second, "enable", "--codex-thread", CHAT).returncode == 0
