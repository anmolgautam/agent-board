"""One OpenCode chat and several board processes: a crash or a race never brings a second notice."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import multiprocessing
from multiprocessing.synchronize import Barrier, Event
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import time

import pytest

from agent_board import store_wake_dispatch as dispatch, wake_lane
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.wake_opencode import OpenCode
from chat_board import AGENT, CHAT, ChatBoard, StillThread, chat_board, wire, work
import opencode_standin as standin
from test_wake_opencode_binding import CHAT, NAME, _approved, _confirm, _enable, _join, _sql, desk  # noqa: F401
from helpers_server import http_board  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
_SPAWN = multiprocessing.get_context("spawn")


@pytest.fixture
def board(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch) as opened:
        yield opened


def _wait_for(ready: Callable[[], bool], seconds: float = 20) -> None:
    until = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < until, "nothing happened in time"
        time.sleep(0.02)


def _dispatcher(database: Path, now: float, start: Barrier | None, sending: Event | None) -> None:
    """Another board process on the same database. It does one round, or stops just before its send."""
    wake_lane.Thread = StillThread  # type: ignore[misc,assignment]
    if sending is not None:
        def stuck(*_: object) -> str:
            sending.set()
            time.sleep(60)
            return "unknown"

        OpenCode.send = stuck  # type: ignore[method-assign,assignment]
    clock = FakeClock(now)
    store = Store(database, clock=clock)
    runtime = wire(store, Paths(), clock)
    if start is not None:
        start.wait(timeout=30)
    work(runtime)
    store.close()


def _start(board, start: Barrier | None = None, sending: Event | None = None):
    process = _SPAWN.Process(target=_dispatcher, args=(board.path, board.clock.now(), start, sending))
    process.start()
    return process


def _kill(process) -> None:
    os.kill(process.pid, signal.SIGKILL)
    process.join(timeout=10)


@pytest.mark.parametrize("dispatchers", [2, 4])
def test_several_dispatchers_send_one_notice(board, dispatchers):
    standin.update(board.program, slow=0.05)
    board.ask()
    board.clock.advance(3)
    start = _SPAWN.Barrier(dispatchers)
    processes = [_start(board, start) for _ in range(dispatchers)]
    for process in processes:
        process.join(timeout=60)
        assert process.exitcode == 0
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (1, 1, 1)
    assert [row["state"] for row in board.attempts()] == ["sent"]


def test_a_board_killed_before_its_send_never_sends_that_notice(board):
    board.ask()
    board.clock.advance(3)
    sending = _SPAWN.Event()
    process = _start(board, sending=sending)
    assert sending.wait(timeout=30)
    # The id and the charge are already there for the next process to find.
    row, = board.attempts()
    assert (row["state"], len(row["native_item_id"]), board.charges()) == ("dispatching", 36, 1)
    _kill(process)
    board.restart()
    board.run(1300)
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (0, 1, 0)
    assert board.show()["delivery_state"] == "delivery unknown"
    assert len(board.told()) == 1


@pytest.mark.parametrize("chat", ["idle", "busy"])
def test_a_board_killed_after_the_notice_arrived_finds_it(board, chat):
    if chat == "busy":
        standin.start_turn(board.program, CHAT)
    standin.update(board.program, after_send=60)
    board.ask()
    board.clock.advance(3)
    process = _start(board)
    try:
        _wait_for((board.program.parent / "after_send").exists)
        _kill(process)
    finally:
        (board.program.parent / "go_on").touch()
    assert board.attempts()[0]["state"] == "dispatching"
    board.restart()
    board.run(100)
    assert (board.sends(), board.charges(), [row["state"] for row in board.attempts()]) == (1, 1, ["sent"])
    if chat == "busy":
        standin.end_turn(board.program, CHAT)
    assert board.inside()["turns"] == 1


@pytest.mark.parametrize("change", ["disable", "new binding", "new handle"])
def test_a_change_during_the_send_sends_nothing_under_the_new_generation(board, change):
    standin.update(board.program, after_send=1)
    board.ask()
    board.clock.advance(3)
    process = _start(board)
    _wait_for((board.program.parent / "after_send").exists)
    if change == "new binding":
        board.bind()
    else:
        with board.store._write() as now:
            if change == "disable":
                board.store._db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (AGENT,))
            else:
                board.store._db.execute("UPDATE sessions SET ended_at=? WHERE name=?", (now, AGENT))
    process.join(timeout=30)
    assert process.exitcode == 0
    board.step(3)
    assert (board.sends(), board.charges(), [row["generation"] for row in board.attempts()]) == (1, 1, [1])
    assert "dispatching" not in {row["state"] for row in board.attempts()}


def test_of_twenty_confirmations_at_once_one_succeeds(desk):  # noqa: F811
    nonce = _approved(desk)
    with ThreadPoolExecutor(20) as pool:
        replies = list(pool.map(lambda _: _confirm(desk, nonce), range(20)))
    assert sorted(status for status, _ in replies).count(200) == 1
    assert _sql(desk.board, "SELECT state,generation FROM wake_targets WHERE agent=?", NAME) == [("verified", 1)]


def test_of_two_agents_that_name_one_chat_one_holds_it(desk):  # noqa: F811
    _join(desk.board, "second")
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda name: _enable(desk, name=name), (NAME, "second")))
    assert sorted(status for status, _ in replies) == [200, 403]
    assert len(_sql(desk.board, "SELECT agent FROM wake_targets WHERE thread_uuid=?", CHAT)) == 1


class _Watch:
    """Count the host commands that run at the same time, and how long each round lasts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = self.peak = 0
        self.rounds: list[float] = []
        lock, run, one_round = threading.Lock(), OpenCode._run, wake_lane.ChatLane.round

        def counted(host, *arguments, **options):
            with lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            try:
                return run(host, *arguments, **options)
            finally:
                with lock:
                    self.now -= 1

        def timed(lane):
            started = time.monotonic()
            one_round(lane)
            self.rounds.append(time.monotonic() - started)

        monkeypatch.setattr(OpenCode, "_run", counted)
        monkeypatch.setattr(wake_lane.ChatLane, "round", timed)


def _wake_the_others(
    folder: Path, monkeypatch: pytest.MonkeyPatch, chats: int, done: Callable[[ChatBoard], bool], *, stopped: bool = False,
    **host: object,
) -> tuple[dict[str, float], _Watch]:
    """Give every chat and one Codex and one Claude agent work, and time the notices of those two with real workers."""
    folder.mkdir()
    monkeypatch.setenv("BOARD_HOME", str(folder / "home"))
    opened = ChatBoard(folder, agents=chats)
    watch = _Watch(monkeypatch)
    standin.update(opened.program, **host)
    if stopped:
        for chat in opened.chats.values():
            standin.press_stop(opened.program, chat)
    others = {}
    for index, (name, kind, method) in enumerate((("codex-seat", "codex", "codex_queue"), ("claude-seat", "claude", "claude_channel"))):
        opened.agents[name] = opened.store.join(name, kind, channels=["general"])
        opened.bind(name, method=method, thread=f"{index}3131313-1313-4313-8313-131313131313")
        others[name] = 0.0
    for name in opened.agents:
        opened.ask(agent=name)
    opened.store.close()

    # From here on real time, real threads and a second store, as in the server.
    store = Store(opened.path, clock=(clock := _RunningClock(opened.clock.now())))
    runtime = wire(store, opened.paths, clock)
    doorbells = runtime._doorbells
    assert doorbells is not None
    left: list[float] = []

    def send(job: dispatch.Dispatch, count: int, timeout: float) -> object:
        if job.binding.key.agent in others:
            others[job.binding.key.agent] = clock.elapsed()
            left.append(timeout)
            return "sent"
        return runtime.send_doorbell(job, count, timeout, codex=lambda *_: pytest.fail("not a Codex chat"))

    doorbells._send = send  # type: ignore[assignment]
    clock.start()
    assert runtime.start()
    try:
        _wait_for(lambda: all(others.values()), 30)
        _wait_for(lambda: done(opened), 60)
    finally:
        _wait_for(runtime.stop, 30)
        with store._read():
            charges = [store._db.execute("SELECT count(*) FROM wake_budget_charges WHERE agent=?", (name,)).fetchone()[0] for name in others]
        store.close()
    assert (charges, left) == ([1, 1], [15.0, 15.0])
    assert opened.harmless()
    return others, watch


class _RunningClock:
    """The board's fixture time, moving at real speed once started."""

    def __init__(self, begin: float) -> None:
        self._begin, self._started = begin, None

    def start(self) -> None:
        self._started = time.monotonic()

    def elapsed(self) -> float:
        return 0.0 if self._started is None else time.monotonic() - self._started

    def now(self) -> float:
        return self._begin + self.elapsed()


def _all_held(board: ChatBoard) -> bool:
    return _states(board) == ["deferred"] * 30 and board.sends() == 0


def _all_sent(board: ChatBoard) -> bool:
    return _states(board) == ["sent"] * 4 and board.sends() == 4


def _states(board: ChatBoard) -> list[str]:
    with closing(sqlite3.connect(f"file:{board.path}?mode=ro", uri=True)) as db:
        return [row[0] for row in db.execute(
            "SELECT d.state FROM wake_dispatch d JOIN wake_targets w USING(agent,generation) WHERE w.method='opencode_session'")]


# 30 chats and the two others make the 32 bindings that a board may have. Four chats at 1.1 seconds need more than one round.
@pytest.mark.parametrize(("chats", "slow", "done", "stopped"), [
    (30, 30, _all_held, False), (4, 1.1, _all_sent, False), (30, 0, _all_held, True),
], ids=["32 hanging", "4 slow", "30 stopped"])
def test_slow_chats_do_not_delay_codex_and_claude(tmp_path, monkeypatch, chats, slow, done, stopped):
    alone, _ = _wake_the_others(tmp_path / "alone", monkeypatch, 0, lambda _: True)
    beside, watch = _wake_the_others(tmp_path / "beside", monkeypatch, chats, done, stopped=stopped, slow=slow)
    print(f"\n{chats} chats, {slow} s a command: alone {alone}, beside {beside}, rounds {[round(one, 1) for one in watch.rounds]}")
    # Waiting for a single hanging command would take two seconds.
    assert all(seconds < alone[name] + 1.5 for name, seconds in beside.items()), (alone, beside)
    assert watch.peak == 1
    assert max(watch.rounds) < wake_lane.ROUND_SECONDS + 1
