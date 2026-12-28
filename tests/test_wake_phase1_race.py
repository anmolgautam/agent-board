"""Independent Phase 1 checks for one Codex queue submission per unresolved range."""

from collections.abc import Iterator
from contextlib import closing
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Barrier
import os
from pathlib import Path
import sqlite3
import sys
from threading import Condition
from types import SimpleNamespace

import pytest

from _sqlite_procs import PROCESS_TIMEOUT, SPAWN, spawn_worker
from _wake_recovery import RecoveryBoard, wake_recovery as wake_recovery
from agent_board import api_wake, store_wake_dispatch as dispatch
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from agent_board.wake_channel_registry import ChannelRegistry

_ITEM = "00000000-0000-7000-8000-000000000010"
_THREAD = "13131313-1313-4313-8313-131313131313"
_RACERS = 4
def _fake_cli(log: Path, mode: str) -> str:
    return f"""#!{sys.executable}
from pathlib import Path
import sys
import time

mode = {mode!r}
log = Path({str(log)!r})
item = {_ITEM!r}
thread = ""
args = sys.argv[1:]
if args[:1] == ["--version"]:
    sys.stdout.write("codex-cli 0.179.0\\n")
    raise SystemExit(0)
if "--thread" in args:
    thread = args[args.index("--thread") + 1]
with log.open("a", encoding="utf-8") as stream:
    stream.write("queued\\n")
    stream.flush()
if mode == "timeout":
    time.sleep(30)
    raise SystemExit(0)
if mode == "unparseable":
    sys.stdout.write("queued without a receipt\\n")
    raise SystemExit(0)
sys.stdout.write("Queued message " + item + " for thread " + thread + ".\\n")
"""


def _write_cli(directory: Path, log: Path, mode: str) -> Path:
    directory.mkdir(mode=0o700)
    executable = directory / "codex"
    executable.write_text(_fake_cli(log, mode), encoding="utf-8")
    executable.chmod(0o700)
    paths = Paths()
    paths.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.codex_path_file.write_text(f"{executable}\n", encoding="utf-8")
    paths.codex_path_file.chmod(0o600)
    return executable


def _runtime(store: Store, clock: FakeClock) -> PickupRuntime:
    listener = SimpleNamespace(
        _changed=Condition(), _waits={}, _last_wait={}, _episode_clock=clock.now,
    )
    runtime = PickupRuntime(store, Paths(), lambda: None, version_probe=lambda *_: "supported")
    runtime.configure_host_wake(listener)
    runtime._wake_available = True
    return runtime


def _submissions(log: Path) -> int:
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line == "queued")


def _attempts(store: Store, agent: str) -> list[sqlite3.Row]:
    with store._read():
        return list(store._db.execute(
            """SELECT id, state, native_item_id, coordinator_notice_id, event_id
               FROM wake_dispatch_attempts WHERE agent=? ORDER BY id""",
            (agent,),
        ))


def _notices(store: Store) -> int:
    with store._read():
        return int(store._db.execute(
            "SELECT count(*) FROM events WHERE type='post' AND data LIKE '%still has unresolved work%'",
        ).fetchone()[0])


def _status(board: RecoveryBoard) -> str | None:
    channels = ChannelRegistry(clock=board.clock.now)
    channels.register(board.window.name, board.window.handle, _THREAD, _THREAD, capacity=1)
    view, _ = api_wake.dispatch(
        board.store, board.window.name, board.window.handle, "GET", "/wake", {},
        wake_available=True, channels=channels,
    )
    state = view.get("delivery_state")
    return state if isinstance(state, str) else None


def _arm(
    board: RecoveryBoard, tmp_path: Path, mode: str = "ok",
) -> tuple[PickupRuntime, Path]:
    log = tmp_path / "queue.log"
    log.write_text("", encoding="utf-8")
    _write_cli(tmp_path / "codex-bin", log, mode)
    return _runtime(board.store, board.clock), log


def _ready(board: RecoveryBoard) -> None:
    board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)


def _deliver_worker(
    pipe: Connection, path: Path, at: float, agent: str, generation: int, crash: bool, start: Barrier,
) -> None:
    clock = FakeClock(at)
    with pipe, closing(Store(path, clock=clock)) as store:
        runtime = _runtime(store, clock)
        start.wait(timeout=PROCESS_TIMEOUT)
        if crash:
            def die(*_args: object, **_kwargs: object) -> bool:
                os._exit(99)

            dispatch.finish = die
            runtime._doorbells.deliver(dispatch.BindingKey(agent, generation))
        else:
            runtime._doorbells.deliver(dispatch.BindingKey(agent, generation))
        pipe.send(True)


def _notice_worker(
    pipe: Connection, path: Path, at: float, start: Barrier,
) -> None:
    clock = FakeClock(at)
    with pipe, closing(Store(path, clock=clock)) as store:
        runtime = _runtime(store, clock)
        start.wait(timeout=PROCESS_TIMEOUT)
        with store._write() as now:
            runtime._doorbells._missed_codex_notices(now)
        pipe.send(True)


def _race(target: object, board: RecoveryBoard, *extra: object) -> None:
    start = SPAWN.Barrier(_RACERS)
    workers = []
    try:
        for _ in range(_RACERS):
            parent, child = SPAWN.Pipe()
            process = SPAWN.Process(
                target=target,
                args=(child, board.path, board.clock.now(), *extra, start),
            )
            process.start()
            child.close()
            workers.append((process, parent))
        for process, parent in workers:
            if not parent.poll(PROCESS_TIMEOUT):
                raise ChildProcessError("phase 1 worker sent no result before the deadline")
            parent.recv()
            process.join(PROCESS_TIMEOUT)
            if process.exitcode != 0:
                raise ChildProcessError(f"phase 1 worker exit code: {process.exitcode}")
    finally:
        for process, parent in workers:
            if process.is_alive():
                process.kill()
                process.join(PROCESS_TIMEOUT)
            parent.close()
            process.close()


@pytest.fixture
def phase1(
    wake_recovery: RecoveryBoard, tmp_path: Path,
) -> Iterator[tuple[RecoveryBoard, PickupRuntime, Path]]:
    runtime, log = _arm(wake_recovery, tmp_path)
    try:
        yield wake_recovery, runtime, log
    finally:
        runtime.stop()


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_concurrent_submitters_emit_one_receipted_queue_item(
    phase1: tuple[RecoveryBoard, PickupRuntime, Path],
) -> None:
    board, runtime, log = phase1
    _ready(board)
    _race(_deliver_worker, board, board.window.name, 1, False)
    runtime._doorbells.deliver(board.key)
    rows = _attempts(board.store, board.window.name)
    assert _submissions(log) == 1
    assert len(rows) == 1
    assert rows[0]["state"] == "sent"
    assert rows[0]["native_item_id"] == _ITEM
    assert _status(board) == "Awaiting pickup"


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_concurrent_missed_reminders_post_one_coordinator_notice(
    phase1: tuple[RecoveryBoard, PickupRuntime, Path],
) -> None:
    board, runtime, log = phase1
    _ready(board)
    assert runtime._doorbells.deliver(board.key)
    board.clock.advance(600)
    _race(_notice_worker, board)
    with board.store._write() as now:
        runtime._doorbells._missed_codex_notices(now)
    rows = _attempts(board.store, board.window.name)
    assert _notices(board.store) == 1
    assert rows[0]["coordinator_notice_id"] is not None
    board.clock.advance(600)
    with board.store._write() as now:
        runtime._doorbells._missed_codex_notices(now)
    assert _notices(board.store) == 1
    assert _submissions(log) == 1


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
@pytest.mark.parametrize("mode", ["unparseable", "timeout"])
def test_ambiguous_cli_outcome_does_not_resubmit(
    wake_recovery: RecoveryBoard, tmp_path: Path, mode: str,
) -> None:
    runtime, log = _arm(wake_recovery, tmp_path, mode)
    try:
        _ready(wake_recovery)
        runtime._doorbells.deliver(wake_recovery.key)
        wake_recovery.clock.advance(dispatch.COALESCE_SECONDS)
        runtime._doorbells.deliver(wake_recovery.key)
        wake_recovery.clock.advance(600)
        runtime._doorbells.deliver(wake_recovery.key)
        rows = _attempts(wake_recovery.store, wake_recovery.window.name)
        assert _submissions(log) == 1
        assert len(rows) == 1
        assert rows[0]["state"] in {"sent", "uncertain"}
        assert rows[0]["native_item_id"] is None
        assert _status(wake_recovery) == "Delivery unconfirmed"
    finally:
        runtime.stop()


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_crash_after_possible_enqueue_does_not_resubmit(
    phase1: tuple[RecoveryBoard, PickupRuntime, Path],
) -> None:
    board, runtime, log = phase1
    _ready(board)
    start = SPAWN.Barrier(1)
    with spawn_worker(
        _deliver_worker, board.path, board.clock.now(), board.window.name, 1, True, start,
    ) as child:
        child.process.join(PROCESS_TIMEOUT)
        assert child.process.exitcode == 99
    assert _submissions(log) == 1
    with board.store._write() as now:
        dispatch.recover(board.store._db, now)
    runtime._doorbells.deliver(board.key)
    board.clock.advance(600)
    runtime._doorbells.deliver(board.key)
    rows = _attempts(board.store, board.window.name)
    assert _submissions(log) == 1
    assert rows[0]["state"] == "uncertain"
    assert rows[0]["native_item_id"] is None


@pytest.mark.parametrize("wake_recovery", ["codex_queue"], indirect=True)
def test_completed_idle_wakes_once_then_stays_quiet_until_handled(
    phase1: tuple[RecoveryBoard, PickupRuntime, Path],
) -> None:
    board, runtime, log = phase1
    question, = board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    assert runtime._doorbells.deliver(board.key)
    assert _submissions(log) == 1
    board.page()
    pickup = board.store.pickup(board.window.name, question.id)
    board.resolve(question)
    board.store.ack(board.window.name, [question.id])
    board.clock.advance(600)
    runtime._doorbells.deliver(board.key)
    assert pickup.id
    assert _submissions(log) == 1
    follow, = board.questions(1)
    board.clock.advance(dispatch.COALESCE_SECONDS)
    assert runtime._doorbells.deliver(board.key)
    assert follow.id
    assert _submissions(log) == 2
