"""A board with OpenCode chats and the stand-in host, driven step by step on a fake clock."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys
from threading import Condition
from types import SimpleNamespace

import pytest

from agent_board import api_wake, server_wait, store_wake, store_wake_dispatch as dispatch, wake_lane, wake_opencode
from agent_board.clock import Clock, FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Event, Store
from agent_board.store_identity import Session
from agent_board.store_repo import Repository

from conftest import init_committed_git
import opencode_standin as standin

CHANNEL = "general"
CHAT = "ses_firstchat00000Aab12"
LEAD, AGENT = "lead-seat", "opener"


# It passes the guard's self-test as the real one does, and runs any other program as it is.
_GUARD = """#!/bin/sh
shift 2
if [ "$1" = /bin/sh ]; then echo refused; exit 1; fi
exec "$@"
"""


def pretend_macos(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the stand-in host run on every system. For tests that are not about the guard, which only macOS has."""
    guard = folder / "sandbox-exec"
    guard.write_text(_GUARD)
    guard.chmod(0o700)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(wake_opencode, "_SANDBOX", guard)


class StillThread:
    """Stand in for the lane's thread, so that a test runs each round itself."""

    def __init__(self, **_: object) -> None:
        self._alive = False

    def start(self) -> None:
        self._alive = True

    def join(self, _timeout: float | None = None) -> None:
        self._alive = False

    def is_alive(self) -> bool:
        return self._alive


def wire(store: Store, paths: Paths, clock: Clock) -> PickupRuntime:
    """Connect a runtime as the server does, without starting it."""
    runtime = PickupRuntime(store, paths, lambda: None, version_probe=lambda *_: "unavailable")
    runtime.configure_host_wake(SimpleNamespace(  # type: ignore[arg-type]
        _changed=Condition(), _waits={}, _last_wait={}, _episode_clock=clock.now))
    assert runtime.lane is not None
    if wake_lane.Thread is StillThread:
        runtime.lane.start()
    return runtime


def work(runtime: PickupRuntime) -> None:
    """Scan once, and let the lane work until it has nothing more to do."""
    assert runtime._doorbells is not None and runtime.lane is not None
    for key in runtime._doorbells._scan():
        runtime._doorbells.deliver(key)
    while runtime.lane._has_work():
        runtime.lane.round()


class ChatBoard:
    """Real dispatch, lane and adapter. Only the host program and the clock are stand-ins."""

    def __init__(self, folder: Path, *, agents: int = 1) -> None:
        self.folder, self.clock, self.path = folder, FakeClock(1000), folder / "chats.sqlite"
        self.project = folder / "project"
        init_committed_git(self.project)
        self.program = standin.install(folder / "host", chats={})
        self.paths = Paths()
        self.paths.opencode_path_file.parent.mkdir(parents=True, exist_ok=True)
        self.paths.opencode_path_file.write_text(f"{self.program}\n")
        self.paths.opencode_path_file.chmod(0o600)
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.path, clock=self.clock)
        self.lead = self.store.join(LEAD, "claude", channels=[CHANNEL], repository=Repository.inspect(self.project)).name
        self.store.coordinator_take(self.lead, CHANNEL)
        with self.store._write():
            self.git_dir = self.store._db.execute("SELECT git_dir FROM channels WHERE channel=?", (CHANNEL,)).fetchone()[0]
        self.agents: dict[str, Session] = {}
        self.chats: dict[str, str] = {}
        for index in range(agents):
            self.add_agent(AGENT if index == 0 else f"{AGENT}-{index}", CHAT if index == 0 else f"ses_chatnumber{index:08d}")
        self.runtime = wire(self.store, self.paths, self.clock)

    @property
    def agent(self) -> Session:
        return self.agents[AGENT]

    @property
    def key(self) -> dispatch.BindingKey:
        return dispatch.BindingKey(AGENT, self.row("wake_targets")["generation"])

    def add_agent(self, name: str, chat: str) -> None:
        self.agents[name] = self.store.join(name, "opencode", channels=[CHANNEL], opencode_chat=chat)
        self.chats[name] = chat
        with standin._locked(self.program.parent) as state:
            state["chats"][chat] = standin.chat(self.project)
        self.bind(name)

    def bind(self, name: str = AGENT, *, method: str = "opencode_session", thread: str | None = None) -> None:
        """Write a verified binding. The way there has its own tests."""
        session = self.agents[name]
        with self.store._write() as now:
            self.store._db.execute("UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL WHERE agent=?", (name,))
            self.store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,approved_by,
                     generation,generation_floor,channel,repo_id,expires_at)
                   SELECT ?,?,?,'verified',?,?,?,1,1,channel,repo_id,? FROM channels WHERE channel=?
                   ON CONFLICT(agent) DO UPDATE SET state='verified',session_handle=excluded.session_handle,
                     generation=wake_targets.generation_floor+1,generation_floor=wake_targets.generation_floor+1,
                     channel=excluded.channel,repo_id=excluded.repo_id,expires_at=excluded.expires_at""",
                (name, method, thread or self.chats[name], session.handle, now, self.lead, now + store_wake.BINDING_LEASE_SECONDS, CHANNEL),
            )

    def restart(self) -> None:
        """End the board's process as a crash does, and start the next one."""
        self.store.close()
        self.store = Store(self.path, clock=self.clock)
        self.runtime = wire(self.store, self.paths, self.clock)
        with self.store._write() as now:
            dispatch.recover(self.store._db, now)

    # Work, as other agents and the woken agent make it.

    def ask(self, text: str = "What is the value?", agent: str = AGENT) -> Event:
        task = self.store.create_task(self.lead, CHANNEL, "Chat fixture")
        return self.store.ask(self.lead, task.task_id, agent, text)

    def answer(self, question: Event, agent: str = AGENT) -> None:
        self.store.answer(agent, str(question.data["question_id"]), "Done")
        self.calls_board(agent)

    def calls_board(self, agent: str = AGENT) -> None:
        """Any authenticated call of the bound agent."""
        self.runtime.binding_seen(self.agents[agent])

    def reads_pending(self, agent: str = AGENT) -> None:
        """The authenticated read that counts as a pickup."""
        server_wait.drain_pending(self.store, self.agents[agent], {"mode": "wake", "limit": "50"}, lambda _page: True)
        self.calls_board(agent)

    # Time.

    def step(self, seconds: float = 0, *, runtime: PickupRuntime | None = None) -> None:
        """Advance the clock, scan once, and let the lane work until it has nothing more to do."""
        self.clock.advance(seconds)
        current = self.runtime if runtime is None else runtime
        work(current)

    def run(self, seconds: float, every: float = 10.0) -> None:
        """Let time pass in small steps, as the scheduler does."""
        for _ in range(int(seconds / every)):
            self.step(every)

    # What happened.

    def row(self, table: str, agent: str = AGENT) -> sqlite3.Row:
        with self.store._read():
            row: sqlite3.Row = self.store._db.execute(f"SELECT * FROM {table} WHERE agent=? ORDER BY rowid DESC LIMIT 1", (agent,)).fetchone()
        return row

    def attempts(self, agent: str = AGENT) -> list[sqlite3.Row]:
        with self.store._read():
            return self.store._db.execute("SELECT * FROM wake_dispatch_attempts WHERE agent=? ORDER BY id", (agent,)).fetchall()

    def charges(self, agent: str = AGENT) -> int:
        with self.store._read():
            return int(self.store._db.execute("SELECT count(*) FROM wake_budget_charges WHERE agent=?", (agent,)).fetchone()[0])

    def inside(self, agent: str = AGENT) -> dict[str, object]:
        return standin.inside(self.program, self.chats[agent])

    def sends(self) -> int:
        return sum("session.synthetic" in str(call["arguments"]) for call in standin.calls(self.program))

    def commands(self) -> int:
        return len(standin.calls(self.program))

    def told(self) -> list[str]:
        """The board's own posts to the coordinator."""
        with self.store._read():
            rows = self.store._db.execute(
                """SELECT json_extract(e.data,'$.text') FROM events e JOIN inbox i ON i.event_id=e.id
                   WHERE e.type='post' AND e.author IS NULL AND i.agent=? ORDER BY e.id""", (self.lead,)).fetchall()
        return [row[0] for row in rows]

    def show(self, agent: str = AGENT) -> dict[str, object]:
        reply = api_wake.dispatch(self.store, agent, self.agents[agent].handle, "GET", "/wake", {}, wake_available=False,
                                  hold_reason=self.runtime.hold_reason)
        assert isinstance(reply, tuple)
        return reply[0]

    def harmless(self) -> bool:
        """No repeated id, no started service and no killed one."""
        return all(chat["repeats"] == 0 for chat in standin.everything(self.program).values()) and not any(
            (self.program.parent / name).exists() for name in ("started", "killed"))


@contextmanager
def chat_board(folder: Path, monkeypatch: pytest.MonkeyPatch, *, agents: int = 1) -> Iterator[ChatBoard]:
    """Open a board whose lane runs only when the test says so, and check at the end that OpenCode was left alone."""
    monkeypatch.setattr(wake_lane, "Thread", StillThread)
    board = ChatBoard(folder, agents=agents)
    try:
        yield board
        assert board.harmless()
    finally:
        board.store.close()


__all__ = ["AGENT", "CHAT", "ChatBoard", "StillThread", "chat_board", "pretend_macos", "wire", "work"]
