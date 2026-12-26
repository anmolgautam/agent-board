"""``board mcp`` shutdown and connection-row cleanup.

On EOF the process waits at most a shared drain bound for running calls, then closes its
connection once and exits. ``StdioClient.close`` never waits on an open in flight past its
budget; a connection opened after close began is closed by its opener. On the board, a row idle
for over an hour is deleted at the next open, inside that open's transaction.

Every child process and thread here has a hard time limit; wall-clock bounds are upper bounds
with generous margins, and lower bounds appear only where they prove a wait happened.
"""

from collections.abc import Callable, Iterator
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
from agent_board.errors import BoardError, Busy, IdentityConflict, InvalidInput
from agent_board.mcp_context import StdioClient
from agent_board.paths import Paths
from agent_board.store import Store
from helpers_server import http_board  # noqa: F401 -- fixture used by mcp_board
from mcp_harness import McpBoard, UnixProxy, mcp_board, proxy  # noqa: F401 -- fixtures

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


def test_a_board_restart_keeps_a_live_proof(tmp_path: Path) -> None:
    # Rows live in the database, so a call that spans a restart keeps its connection.
    clock = FakeClock(1_000_000)
    with closing(Store(tmp_path / "board.sqlite", clock=clock)) as before:
        issued = server_connection.open_connection(before)
    clock.advance(HOUR - 60)
    with closing(Store(tmp_path / "board.sqlite", clock=clock)) as after:
        assert server_connection.verify(after, f"{issued['id']}.{issued['secret']}") == issued["id"]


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


# Client side: close never waits on an open in flight; a late open is released by its opener ----


class _OpenGate:
    """A fake board client whose open blocks until released and which records every close."""

    def __init__(self) -> None:
        self.opening = Event()
        self.release = Event()
        self.closed: list[str | None] = []
        self.requests: list[str] = []
        self.timeouts = 0
        self.close_fails = False

    def client_type(self) -> type:
        gate = self

        class FakeClient:
            def __init__(self, _path: Path, session: object = None, *, connection: str | None = None) -> None:
                self.connection = connection

            def open_connection(self) -> str:
                gate.opening.set()
                if not gate.release.wait(10):
                    raise TimeoutError()
                if gate.timeouts:
                    gate.timeouts -= 1
                    Event().wait(0.5)
                    raise Unreachable()
                return PROOF

            def request(self, method: str, path: str, **_fields: object) -> dict[str, object]:
                if (method, path) == ("POST", "/connections/close"):
                    gate.closed.append(self.connection)
                    if gate.close_fails:
                        raise Unreachable()
                    return {"closed": True}
                gate.requests.append(path)
                return {}

        return FakeClient


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _OpenGate:
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    opened = _OpenGate()
    monkeypatch.setattr(mcp_context, "Client", opened.client_type())
    return opened


@pytest.mark.parametrize("close_fails", [False, True])
def test_close_during_an_open_returns_within_its_budget_and_the_opener_releases_the_row(
        gate: _OpenGate, close_fails: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    gate.close_fails = close_fails
    adapter = StdioClient(Paths())
    with ThreadPoolExecutor(max_workers=2) as pool:
        call = pool.submit(adapter.request, None, "GET", "/whoami", {})
        assert gate.opening.wait(5)
        started = monotonic()
        closing_call = pool.submit(adapter.close)
        try:
            closing_call.result(timeout=1 + MARGIN)
            close_seconds = monotonic() - started
            # Close happens once: a second one never waits for the open, whatever its budget.
            monkeypatch.setattr(mcp_context, "_MCP_CLOSE_SECONDS", 2 * MARGIN)
            again = monotonic()
            adapter.close()
            assert monotonic() - again < MARGIN
        finally:
            gate.release.set()
        with pytest.raises(InvalidInput) as refused:
            call.result(timeout=10)
    assert close_seconds < 1 + MARGIN
    assert refused.value.details == {"reason": "connection_unknown"}
    assert gate.closed == [PROOF], "the late open was not released exactly once"
    assert gate.requests == [], "the refused call still reached the board"
    with pytest.raises(InvalidInput):
        adapter.connection_id()
    assert gate.closed == [PROOF]


def test_a_timed_out_open_leaves_no_proof_and_the_board_expiry_is_the_backstop(gate: _OpenGate) -> None:
    # The client cannot learn an id whose reply never arrived, so it cannot close that row: the
    # board deletes it an hour later (test_a_row_idle_over_an_hour_is_deleted_at_the_next_open).
    gate.timeouts = 1  # The first open times out on the socket, as a lost reply does.
    gate.release.set()
    adapter = StdioClient(Paths())
    with mcp_context.call_deadline(monotonic() + 0.3), pytest.raises(Busy) as late:
        adapter.request(None, "GET", "/whoami", {})
    assert late.value.details["reason"] == "deadline_exceeded"
    assert adapter.request(None, "GET", "/whoami", {}) == {}
    adapter.close()
    assert gate.closed == [PROOF]


# Process exit paths: a real ``board mcp`` child over a fake board client -----------------------


_CHILD = """
import os
from pathlib import Path
import sys
from threading import Event

from agent_board import cli, mcp_context

trace = Path(sys.argv[1])
mode = sys.argv[2]
proof = "c-" + "1" * 12 + "." + "2" * 64
pending = 0

class FakeClient:
    def __init__(self, path, session=None, *, connection=None):
        self.connection = connection

    def open_connection(self):
        return proof

    def request(self, method, path, *, deadline=None, **fields):
        global pending
        if path == "/join":
            return {"name": "builder", "handle": "a" * 12, "secret": "b" * 64}
        if path == "/whoami":
            return {"name": "builder", "channels": ["demo"]}
        if path == "/who":
            return {"agents": []}
        if path == "/pending":
            pending += 1
            if pending > 1 and mode != "idle":
                os.write(sys.stderr.fileno(), b"worker waiting\\n")
                Event().wait(30)
            return {"entries": []}
        if (method, path) == ("POST", "/connections/close"):
            with trace.open("a") as log:
                log.write("close\\n")
            if mode == "hung_close":
                Event().wait(30)
            return {}
        raise AssertionError(path)

mcp_context.Client = FakeClient
sys.argv = ["board", "mcp"]
raise SystemExit(cli.main())
"""


def _line(stream, timeout: float = 10) -> bytes:
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        assert selector.select(timeout=timeout), "timed out waiting for the child"
    return stream.readline()


def _child(tmp_path: Path, mode: str) -> tuple[subprocess.Popen[bytes], Path]:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    trace = tmp_path / "close-attempts"
    env = {**os.environ, "PYTHONPATH": str(SRC), "BOARD_HOME": str(tmp_path), "BOARD_STATE": str(tmp_path / "state"),
           "CLAUDECODE": "", "CURSOR_AGENT": "", "CODEX_THREAD_ID": "test-window"}
    process = subprocess.Popen([sys.executable, "-c", _CHILD, str(trace), mode], cwd=tmp_path, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    return process, trace


def _send(process: subprocess.Popen[bytes], request_id: int, method: str, params: dict[str, object]) -> None:
    assert process.stdin is not None
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}).encode() + b"\n")


def _start(process: subprocess.Popen[bytes]) -> None:
    assert process.stdout is not None
    _send(process, 1, "initialize", {"protocolVersion": "2025-11-25"})
    assert json.loads(_line(process.stdout))["id"] == 1
    _send(process, 2, "tools/call", {"name": "board_join", "arguments": {
        "mode": "new", "kind": "codex", "role": "builder", "channel": "demo"}})
    assert json.loads(_line(process.stdout))["result"]["isError"] is False


def _status(process: subprocess.Popen[bytes], request_id: int) -> None:
    _send(process, request_id, "tools/call", {"name": "board_status", "arguments": {"as": "builder"}})


@pytest.mark.parametrize("mode", ["idle", "running", "all_busy", "full_queue", "hung_close"])
def test_eof_closes_once_within_the_drain_bound(tmp_path: Path, mode: str) -> None:
    process, trace = _child(tmp_path, "idle" if mode == "idle" else "hung_close" if mode == "hung_close" else "running")
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        _start(process)
        if mode != "idle":
            _status(process, 3)
            assert _line(process.stderr) == b"worker waiting\n"
        if mode in ("all_busy", "full_queue"):
            # Every worker holds a call: the bound is shared, not one per worker.
            for request_id in (4, 5, 6):
                _status(process, request_id)
            for _ in range(3):
                assert _line(process.stderr) == b"worker waiting\n"
        if mode == "full_queue":
            for request_id in range(7, 7 + 32):
                _status(process, request_id)
            _status(process, 99)
            refused = json.loads(_line(process.stdout))
            assert (refused["id"], refused["error"]["message"]) == (99, "busy"), "the queue is not full"
        started = monotonic()
        process.stdin.close()
        bound = DRAIN + (CLOSE_GRACE if mode == "hung_close" else 0) + MARGIN
        assert process.wait(timeout=bound) == 0
        elapsed = monotonic() - started
        rest = process.stdout.read()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    assert trace.read_text().splitlines() == ["close"]
    if mode == "idle":
        assert elapsed < 1 + MARGIN
    else:
        assert elapsed >= DRAIN - 0.5, "the drain did not wait for the running call"
        assert b'"id":3' not in rest, "a call still running at the drain bound got a reply"


@pytest.mark.parametrize("signals", [1, 2])
def test_a_signal_during_the_drain_closes_once_and_exits_at_once(tmp_path: Path, signals: int) -> None:
    process, trace = _child(tmp_path, "running")
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        _start(process)
        _status(process, 3)
        assert _line(process.stderr) == b"worker waiting\n"
        process.stdin.close()
        Event().wait(0.5)  # Inside the drain.
        started = monotonic()
        for _ in range(signals):
            process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=CLOSE_GRACE + MARGIN) == 128 + signal.SIGTERM
        elapsed = monotonic() - started
        assert not process.stdout.read()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    assert elapsed < CLOSE_GRACE + MARGIN
    assert trace.read_text().splitlines() == ["close"]


# What the agent sees after its connection was idle for longer than the expiry ------------------

STALE_FIX = "The next board call can use a fresh connection. Use board_read to check the task before resending a write."


def _slept(mcp_board: McpBoard) -> tuple[object, str, str, str]:
    """A joined child that posted once, then a board clock moved past the one-hour expiry."""
    task = mcp_board.task()
    child = mcp_board.spawn()
    name = str(child.join()["as"])
    assert child.call("board_post", {"as": name, "task": task, "text": "before-sleep: one"}).ok
    old, = (row["connection"] for row in mcp_board.posts(prefix="before-sleep:"))
    mcp_board.http.clock.advance(HOUR + 120)
    return child, name, task, old


def test_after_a_sleep_reads_and_unkeyed_writes_reconnect_without_an_error(mcp_board: McpBoard) -> None:
    child, name, task, old = _slept(mcp_board)
    read = child.call("board_read", {"as": name, "target": task})
    assert read.ok, read.payload
    posted = child.call("board_post", {"as": name, "task": task, "text": "after-sleep: unkeyed"})
    assert posted.ok, posted.payload
    row, = mcp_board.posts(prefix="after-sleep:")
    # Same agent and session, new connection: the reopen does not touch identity.
    assert (row["author"], row["via"]) == (name, "mcp") and row["connection"] not in {None, old}
    assert child.call("board_status", {"as": name}).ok
    assert mcp_board.live_connections() == 1, "the expired row was not deleted by the reopen"


def test_after_a_sleep_a_write_with_its_own_key_is_refused_then_goes_through(mcp_board: McpBoard) -> None:
    child, name, task, _old = _slept(mcp_board)
    args = {"as": name, "task": task, "text": "after-sleep: keyed", "op_key": "after-sleep-1"}
    refused = child.call("board_post", args)
    assert (refused.error, refused.reason, refused.payload["fix"]) == ("invalid_input", "connection_unknown", STALE_FIX)
    assert mcp_board.posts(prefix="after-sleep:") == [], "the refused write ran"
    again = child.call("board_post", args)
    assert again.ok, again.payload
    assert len(mcp_board.posts(prefix="after-sleep:")) == 1


def _expire(mcp_board: McpBoard) -> Callable[[], None]:
    return lambda: mcp_board.http.clock.advance(HOUR + 120)


def test_a_post_that_landed_before_its_row_died_is_not_written_twice(mcp_board: McpBoard, proxy) -> None:
    # Attempt 1 lands and its reply is lost; the row dies; the transport retry is refused; the resend replays.
    task = mcp_board.task()
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    name = child.join()["as"]
    wire.drop("POST", f"/tasks/{task}/post", then=_expire(mcp_board))
    posted = child.call("board_post", {"as": name, "task": task, "text": "lost-reply: once"})
    assert posted.ok, posted.payload
    assert len(wire.dropped) == 1
    assert sum(line.startswith(f"POST /tasks/{task}/post") for line in wire.seen) == 3
    assert len(mcp_board.posts(prefix="lost-reply:")) == 1


def test_a_join_that_landed_before_its_row_died_makes_one_agent(mcp_board: McpBoard, proxy) -> None:
    wire: UnixProxy = proxy()
    child = mcp_board.spawn(state=wire.state)
    with closing(mcp_board.db()) as db:
        before = {row[0] for row in db.execute("SELECT name FROM agents")}
    wire.drop("POST", "/join", then=_expire(mcp_board))
    joined = child.call("board_join", {"mode": "new", "kind": "codex", "role": "reviewer", "channel": "#ctx-fix"})
    assert sum(line.startswith("POST /join") for line in wire.seen) == 3
    with closing(mcp_board.db()) as db:
        created = {row[0] for row in db.execute("SELECT name FROM agents")} - before
    assert len(created) == 1, created
    assert (joined.error, joined.reason) == ("identity_conflict", "join_reply_lost"), joined.payload
    assert created.pop() in str(joined.payload["fix"])


def test_parallel_unkeyed_posts_after_the_row_died_each_land_once(mcp_board: McpBoard) -> None:
    child, name, task, _old = _slept(mcp_board)
    texts = {f"parallel: {index}" for index in range(12)}
    calls = [child.start_call("board_post", {"as": name, "task": task, "text": text}) for text in sorted(texts)]
    for call in calls:
        reply = child.finish_call(call, timeout=30)
        assert reply.ok, reply.payload
    rows = mcp_board.posts(prefix="parallel:")
    assert len(rows) == 12 and {row["text"] for row in rows} == texts
    assert len({row["connection"] for row in rows}) == 1 and mcp_board.live_connections() == 1


class _RefusingBoard:
    """A fake board that refuses every proof as unknown, counting opens and sends."""

    def __init__(self) -> None:
        self.opens = 0
        self.sent: list[object] = []
        self.refusal: BoardError = InvalidInput(reason="connection_unknown")

    def client_type(self) -> type:
        board = self

        class FakeClient:
            def __init__(self, _path: Path, session: object = None, *, connection: str | None = None) -> None:
                self.connection = connection

            def open_connection(self) -> str:
                board.opens += 1
                return f"c-{board.opens:012x}." + "2" * 64

            def request(self, _method: str, _path: str, **fields: object) -> dict[str, object]:
                board.sent.append(fields.get("op_key"))
                raise board.refusal

        return FakeClient


@pytest.fixture
def refusing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _RefusingBoard:
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    board = _RefusingBoard()
    monkeypatch.setattr(mcp_context, "Client", board.client_type())
    return board


def _context(adapter: StdioClient) -> mcp_context.ToolContext:
    return mcp_context.ToolContext(adapter, "", "", "", None, connection_id=adapter.connection_id)


def test_a_keyless_request_reopens_once_and_a_second_refusal_is_returned(refusing: _RefusingBoard) -> None:
    adapter = StdioClient(Paths())
    with mcp_context.call_deadline(monotonic() + 5), pytest.raises(InvalidInput) as refused:
        adapter.request(None, "GET", "/whoami", {})
    assert refused.value.details == {"reason": "connection_unknown"}
    assert (refusing.opens, refusing.sent) == (2, [None, None])


def test_a_write_with_a_key_made_in_this_call_resends_once_under_the_same_key(refusing: _RefusingBoard) -> None:
    adapter = StdioClient(Paths())
    key = _context(adapter).operation_key({})
    with mcp_context.call_deadline(monotonic() + 5), pytest.raises(InvalidInput):
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=key)
    # The same key on a new connection: the board can still recognise an attempt that landed.
    assert (refusing.opens, refusing.sent) == (2, [key, key])


def test_a_key_other_than_the_made_one_is_not_resent_while_a_mark_is_set(refusing: _RefusingBoard) -> None:
    adapter = StdioClient(Paths())
    made = _context(adapter).operation_key({})
    other = made.partition(":")[0] + ":agent-key-1"
    with pytest.raises(InvalidInput):
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=other)
    assert refusing.sent == [other]


@pytest.mark.parametrize("first", ["same_key", "keyless"])
def test_a_made_key_mark_never_outlives_the_next_request(refusing: _RefusingBoard, first: str) -> None:
    adapter = StdioClient(Paths())
    key = _context(adapter).operation_key({})
    refusing.refusal = InvalidInput()  # The first request ends without touching the connection.
    with pytest.raises(InvalidInput):
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=key if first == "same_key" else None)
    refusing.sent.clear()
    refusing.refusal = InvalidInput(reason="connection_unknown")
    # A later request on this thread with the same key was not given a key made for it: never resent.
    with pytest.raises(InvalidInput):
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=key)
    assert refusing.sent == [key]


@pytest.mark.parametrize("made", [False, True])
@pytest.mark.parametrize("refusal", [
    InvalidInput(), InvalidInput(reason="op_key_reused"), InvalidInput(reason="invalid_cursor"),
    IdentityConflict(reason="connection_unknown"), Busy(reason="limit_reached"),
], ids=["no_reason", "op_key_reused", "invalid_cursor", "other_code", "busy"])
def test_only_the_exact_code_and_reason_is_resent(refusing: _RefusingBoard, refusal: BoardError, made: bool) -> None:
    refusing.refusal = refusal
    adapter = StdioClient(Paths())
    key = _context(adapter).operation_key({}) if made else None
    with pytest.raises(type(refusal)) as refused:
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=key)
    assert refused.value is refusal
    assert (refusing.opens, refusing.sent) == (1, [key])


def test_a_write_with_the_agents_own_key_is_never_resent(refusing: _RefusingBoard) -> None:
    adapter = StdioClient(Paths())
    context = _context(adapter)
    made = context.operation_key({})
    # Even the same text, supplied by the agent, may repeat an earlier call: it is never resent.
    key = context.operation_key({"op_key": made.partition(":")[2]})
    assert key == made
    with mcp_context.call_deadline(monotonic() + 5), pytest.raises(InvalidInput):
        adapter.request(None, "POST", "/tasks/T1/post", {"text": "x"}, op_key=key)
    assert refusing.sent == [key]


def test_the_resend_stays_inside_the_call_deadline(refusing: _RefusingBoard) -> None:
    adapter = StdioClient(Paths())
    adapter.connection_id()
    with mcp_context.call_deadline(monotonic() - 1), pytest.raises(Busy) as late:
        adapter.request(None, "GET", "/whoami", {})
    assert late.value.details["reason"] == "deadline_exceeded"
    assert refusing.sent == []


# A full connection table: the code and reason are unchanged, and the text says what to do -------

LIMIT_FIX = "Use an existing agent if joining, or wait for board capacity before trying again."


def test_limit_reached_tells_the_agent_what_to_do() -> None:
    assert fix_line(server_connection.limit_reached(), None) == LIMIT_FIX


def test_a_full_connection_table_refuses_a_new_process_with_a_next_step(mcp_board: McpBoard,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_LIVE", 0)
    child = mcp_board.spawn()
    refused = child.call("board_join", {"mode": "new", "kind": "codex", "role": "builder", "channel": "#ctx-fix"})
    assert (refused.error, refused.reason, refused.payload["fix"]) == ("busy", "limit_reached", LIMIT_FIX)
    assert mcp_board.live_connections() == 0
