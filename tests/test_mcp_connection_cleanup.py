"""``board mcp`` shutdown and connection-row cleanup.

On EOF the process waits at most a shared drain bound for running calls, then closes its
connection once and exits. ``StdioClient.close`` never waits on an open in flight past its
budget; a connection opened after close began is closed by its opener. On the board, a row idle
for over an hour is deleted at the next open, inside that open's transaction.

Every child process and thread here has a hard time limit; wall-clock bounds are upper bounds
with generous margins, and lower bounds appear only where they prove a wait happened.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import subprocess
import sys
from threading import Event
from time import monotonic

import pytest

from agent_board import mcp_context, server_connection
from agent_board.cli_errors import fix_line
from agent_board.clock import FakeClock
from agent_board.client import Unreachable
from agent_board.errors import Busy, InvalidInput
from agent_board.mcp_context import StdioClient
from agent_board.paths import Paths
from agent_board.store import Store
from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import McpBoard, mcp_board  # noqa: F401 -- fixture

HOUR = 3600
DRAIN = 5.0
CLOSE_GRACE = 2.0
MARGIN = 4.0
PROOF = "c-" + "1" * 12 + "." + "2" * 64
SRC = Path(__file__).resolve().parents[1] / "src"


# Board side: rows idle for over an hour are deleted at the next open ---------------------------


@pytest.fixture
def store(tmp_path: Path) -> Iterator[tuple[Store, FakeClock]]:
    clock = FakeClock(1_000_000)
    with closing(Store(tmp_path / "board.sqlite", clock=clock)) as opened:
        yield opened, clock


def _rows(store: Store, *ids: str) -> int:
    marks = ",".join("?" for _ in ids)
    return int(store._db.execute(f"SELECT count(*) FROM connections WHERE id IN ({marks})", ids).fetchone()[0])  # noqa: S608 -- placeholders only


def test_a_row_idle_over_an_hour_is_deleted_at_the_next_open(store) -> None:
    board, clock = store
    lost = server_connection.open_connection(board)  # e.g. an open whose reply never reached the client
    clock.advance(HOUR + 1)
    server_connection.open_connection(board)
    assert _rows(board, lost["id"]) == 0


def test_a_row_idle_under_an_hour_is_kept_and_its_proof_still_revives(store) -> None:
    board, clock = store
    idle = server_connection.open_connection(board)
    clock.advance(HOUR - 1)  # Past the 31-minute live window, inside the hour.
    server_connection.open_connection(board)
    assert _rows(board, idle["id"]) == 1
    assert server_connection.verify(board, f"{idle['id']}.{idle['secret']}") == idle["id"]


def test_a_proof_idle_over_an_hour_is_refused_as_unknown(store) -> None:
    board, clock = store
    slept = server_connection.open_connection(board)
    clock.advance(HOUR + 1)
    with pytest.raises(InvalidInput) as refused:
        server_connection.verify(board, f"{slept['id']}.{slept['secret']}")
    assert refused.value.details == {"reason": "connection_unknown"}


def test_the_expiry_delete_uses_the_last_use_index(store) -> None:
    board, _clock = store
    plan = " ".join(str(row[-1]) for row in board._db.execute(
        "EXPLAIN QUERY PLAN DELETE FROM connections WHERE last_used <= ?", (0,)))
    assert "connections_by_use" in plan, plan


def test_open_cost_stays_small_with_a_full_table_of_dead_rows(store) -> None:
    board, clock = store
    with board._write() as now:
        board._db.executemany(
            "INSERT INTO connections(id,secret_hash,opened_at,last_used) VALUES (?,?,?,?)",
            [(f"c-{index:012x}", "0" * 64, now - 2 * HOUR, now - 2 * HOUR) for index in range(server_connection.MAX_ROWS - 1)],
        )
    started = monotonic()
    server_connection.open_connection(board)
    elapsed = monotonic() - started
    assert board._db.execute("SELECT count(*) FROM connections").fetchone()[0] == 1
    assert elapsed < 2.0, elapsed  # Generous: the measured cost is in the report.


_OPENER = """
import sys
from contextlib import closing
from agent_board import server_connection
from agent_board.store import Store

ready, go = sys.argv[2], sys.argv[3]
open(ready, "w").close()
import os, time
end = time.monotonic() + 20
while not os.path.exists(go):
    if time.monotonic() > end:
        raise SystemExit(3)
    time.sleep(0.005)
with closing(Store(sys.argv[1])) as store:
    for _ in range(int(sys.argv[4])):
        server_connection.open_connection(store)
"""


def test_two_processes_opening_at_once_delete_only_dead_rows(tmp_path: Path) -> None:
    database = tmp_path / "board.sqlite"
    dead = [f"c-{index:012x}" for index in range(200)]
    live = [f"c-{0x100000000000 + index:012x}" for index in range(40)]
    idle = [f"c-{0x200000000000 + index:012x}" for index in range(40)]
    with closing(Store(database)) as board, board._write() as now:
        rows = [(row, now - 2 * HOUR) for row in dead] + [(row, now - 60) for row in live]
        rows += [(row, now - HOUR + 300) for row in idle]  # Past the live window, inside the hour.
        board._db.executemany("INSERT INTO connections(id,secret_hash,opened_at,last_used) VALUES (?,?,?,?)",
                              [(row, "0" * 64, used, used) for row, used in rows])
    each = 30
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    go = tmp_path / "go"
    children = []
    for name in ("a", "b"):
        ready = tmp_path / f"ready-{name}"
        children.append((ready, subprocess.Popen(
            [sys.executable, "-c", _OPENER, str(database), str(ready), str(go), str(each)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)))
    try:
        end = monotonic() + 30
        while not all(ready.exists() for ready, _ in children):
            assert monotonic() < end, "openers never started"
            Event().wait(0.01)
        go.touch()
        for _ready, child in children:
            _out, err = child.communicate(timeout=60)
            assert child.returncode == 0, err.decode(errors="replace")[-400:]
    finally:
        for _ready, child in children:
            if child.poll() is None:
                child.kill()
    with closing(sqlite3.connect(database)) as db:
        present = {row[0] for row in db.execute("SELECT id FROM connections")}
    assert present.isdisjoint(dead)
    assert set(live) <= present and set(idle) <= present
    assert len(present) == len(live) + len(idle) + 2 * each
