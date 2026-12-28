from contextlib import contextmanager
from itertools import pairwise
import json
import os
import selectors
import signal
import subprocess
import sys
from threading import Event, Thread
from time import sleep
from urllib.request import Request

import pytest

from agent_board.client import Client, InvalidResponse
from agent_board.errors import SessionReplaced
from agent_board.paths import Paths
from agent_board.server import create_server
from conftest import COORDINATOR
from waits import MUST_HAPPEN


@contextmanager
def running(db):
    with create_server(db, port=0) as service:
        ready = Event()
        thread = Thread(target=service.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
        thread.start()
        try:
            assert ready.wait(MUST_HAPPEN)
            yield service
        finally:
            service.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def read_event(proc):
    with selectors.DefaultSelector() as ready:
        ready.register(proc.stdout, selectors.EVENT_READ)
        assert ready.select(MUST_HAPPEN), "no flushed stream event"
    line = proc.stdout.readline()
    assert line, "stream exited before the next event"
    return json.loads(line)


@pytest.fixture
def stream_store(tmp_path):
    from contextlib import closing

    from agent_board.store import Store

    db = tmp_path / "stream.sqlite"
    with closing(Store(db)) as store:
        Paths().save_owner_token(store.bootstrap_owner())
        store.join(COORDINATOR, "claude", channels=["#ctx-fix"])
        store.coordinator_take(COORDINATOR, "#ctx-fix")
        yield store, db


@pytest.mark.parametrize("interruption", ["body", "headers"])
def test_cli_survives_truncated_page_and_server_restart(stream_store, monkeypatch, interruption):
    from agent_board.server import _Handler

    store, db = stream_store
    session = store.join("follower", "claude", channels=["#ctx-fix"], team="claude")
    Paths().save_session(session)
    first = store.create_task(COORDINATOR, "#ctx-fix", "stream test", builder="follower")
    task = first.task_id

    def post(text):
        return store.post(COORDINATOR, task, "@follower " + text)

    cut = Event()
    send = _Handler._send

    def interrupt_reply(handler, status, payload=None, **headers):
        if handler.path.startswith("/wait/stream?") and isinstance(payload, dict) and payload.get("entries") and cut.is_set():
            if interruption == "headers":
                handler.wfile.write(b"HTTP/1.0 200 OK\r\n")
            else:
                handler.send_response(200)
                handler.send_header("Content-Length", "1000")
                handler.end_headers()
                handler.wfile.write(b'{"entries":[')
            truncated.set()
            return
        send(handler, status, payload, **headers)

    truncated = Event()
    monkeypatch.setattr(_Handler, "_send", interrupt_reply)
    with subprocess.Popen(
        [sys.executable, "-m", "agent_board.cli", "--json", "wait", "--follow", "--after", "0", "--page-size", "1"],
        env={**os.environ, "BOARD_AS": f"{session.name}@{session.handle}"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    ) as proc:
        try:
            with running(db) as server:
                event = read_event(proc)
                assert event["id"] == first.id
                cut.set()
                second = post("second")
                server.notify_waiters()
                assert truncated.wait(timeout=MUST_HAPPEN)
            third = post("during downtime")
            cut.clear()
            with running(db):
                events = [event, read_event(proc), read_event(proc)]
                assert [e["id"] for e in events] == [first.id, second.id, third.id]
                cursors = [e["cursor"] for e in events]
                assert cursors == sorted(set(cursors))
                proc.send_signal(signal.SIGINT)
                assert proc.wait(timeout=5) == 130
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


# Marks SIGINT as arrived without breaking into the read the main thread is blocked in: the state
# a real signal leaves behind when it lands just before that read.
_PENDING_INTERRUPT = """
import _thread, sys, threading
from agent_board.cli import main
threading.Thread(target=lambda: (sys.stdin.readline(), _thread.interrupt_main()), daemon=True).start()
sys.exit(main())
"""


def test_follow_interrupt_is_not_held_until_the_long_poll_returns(stream_store):
    store, db = stream_store
    session = store.join("follower", "claude", channels=["#ctx-fix"], team="claude")
    Paths().save_session(session)
    first = store.create_task(COORDINATOR, "#ctx-fix", "stream test", builder="follower")
    with running(db), subprocess.Popen(
        [sys.executable, "-c", _PENDING_INTERRUPT, "--json", "wait", "--follow", "--after", "0"],
        env={**os.environ, "BOARD_AS": f"{session.name}@{session.handle}"},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    ) as proc:
        try:
            assert read_event(proc)["id"] == first.id
            sleep(0.5)  # Let the next long poll reach its blocking read.
            proc.stdin.write(b"interrupt\n")
            assert proc.wait(timeout=5) == 130
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_client_pulls_only_after_consumer_finishes_page(monkeypatch):
    client = Client(Paths().socket)
    calls = []
    entries = [{"cursor": i, "id": f"e-{i}"} for i in (1, 2)]

    def request(method, path, **fields):
        calls.append(fields["after"])
        if len(calls) == 1:
            return {"entries": entries, "cursor": 2}
        raise SessionReplaced()

    monkeypatch.setattr(client, "request", request)
    stream = client.wait_stream(after=0, page_size=2)
    assert next(stream) == entries[0]
    assert next(stream) == entries[1]
    assert calls == [0]
    with pytest.raises(SessionReplaced):
        next(stream)
    assert calls == [0, 2]


@pytest.mark.parametrize("bad", [
    {"cursor": 5, "entries": [{"cursor": 4}, {"cursor": 4}]},
    {"cursor": 5, "entries": [{"cursor": 6}]},
    {"cursor": 5, "entries": [{"cursor": 1}, {"cursor": 2}, {"cursor": 3}]},
    {"cursor": 0, "entries": []},
    {"cursor": True, "entries": []},
])
def test_client_refuses_invalid_page_before_rendering_any_event(bad, monkeypatch):
    client = Client(Paths().socket)
    monkeypatch.setattr(client, "request", lambda *a, **kw: bad)
    with pytest.raises(InvalidResponse):
        next(client.wait_stream(after=0, page_size=2))


@pytest.mark.parametrize("args", [
    ["--follow", "--for-me"], ["--follow", "--needs-me"], ["--follow", "--timeout", "0"],
    ["--after", "1"], ["--follow", "--after", "-1"], ["--follow", "--page-size", "51"],
    ["--follow", "--retry-delay", "0"], ["--follow", "--retry-delay", "31"],
])
def test_invalid_follow_options_are_usage_errors(args):
    from agent_board.cli_parser import parser, validate

    command = parser()
    with pytest.raises(SystemExit) as error:
        validate(command, command.parse_args(["wait", *args]))
    assert error.value.code == 2


def test_follow_options_accept_resume_cursor_and_configured_limits():
    from agent_board.cli_parser import parser, validate

    command = parser()
    args = command.parse_args(["wait", "--follow", "--after", "115", "--page-size", "50", "--timeout", "3s", "--retry-delay", "10"])
    validate(command, args)
    assert (args.after, args.page_size, args.timeout, args.retry_delay) == (115, 50, 3.0, 10.0)


def test_ten_short_timeouts_and_ten_reconnects_keep_cursor_and_retry_pacing(monkeypatch):
    from agent_board import client as transport

    client = Client(Paths().socket)
    positions = []
    delays = []
    event = {"id": "e-6", "cursor": 8}

    def request(method, path, **fields):
        positions.append(fields["after"])
        if len(positions) <= 10:
            return {"timeout": True}
        if len(positions) <= 20:
            raise transport.Unreachable()
        return {"entries": [event], "cursor": 8}

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(transport, "monotonic", lambda: 10.0)
    monkeypatch.setattr(transport, "sleep", delays.append)
    assert next(client.wait_stream(after=7, retry_delay=2.0)) == event
    assert positions == [7] * 21
    assert delays == [2.0] * 20


@pytest.mark.parametrize("argv", [
    ["wait"], ["wait", "--needs-me"], ["wait", "--for-me"], ["listen"],
])
def test_legacy_wait_cli_retries_admission_once_per_streak(argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_board import cli, cli_wait, client
    from agent_board.clock import FakeClock
    from agent_board.errors import TooManyWaiters
    from agent_board.store_identity import Session

    clock = FakeClock()
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(cli_wait, "monotonic", clock.now)
    monkeypatch.setattr(client, "sleep", clock.advance)
    monkeypatch.setattr(Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    attempts: list[float] = []

    def send(self: Client, request: Request, *, timeout: float) -> dict[str, object]:
        attempts.append(clock.now())
        if len(attempts) <= 2:
            raise TooManyWaiters(retry_after=2)
        return {"entries": [{"id": "e-1", "task_id": "T1", "type": "post", "author": "worker", "data": {"text": "delivered"}}]}

    monkeypatch.setattr(client.Client, "_send", send)
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", *argv, "--timeout", "15s"])
    assert cli.main() == 0
    output = capsys.readouterr()
    assert "delivered" in output.out and output.err.count("too_many_waiters") == 1
    assert len(attempts) == 3
    assert all(2 <= end - start <= 2.5 for start, end in pairwise(attempts))


def test_wait_help_explains_ack_and_inbox_only_scope(capsys: pytest.CaptureFixture[str]) -> None:
    from agent_board.cli_parser import parser

    with pytest.raises(SystemExit) as done:
        parser().parse_args(["wait", "--help"])
    assert done.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    for phrase in ("board ack", "board wait --needs-me", "action/info", "routed", "inbox"):
        assert phrase in help_text


@pytest.mark.parametrize(("header", "minimum", "maximum"), [
    ("2", 2.0, 2.5), ("9" * 1000, 5.0, 5.0), ("invalid", 1.0, 1.5), (None, 1.0, 1.5),
])
def test_retry_after_wire_delay_and_new_streak(
    header: str | None, minimum: float, maximum: float, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from email.message import Message
    from io import BytesIO
    import random
    from urllib.error import HTTPError

    from agent_board import client
    from agent_board.clock import FakeClock

    clock = FakeClock()
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(client, "sleep", clock.advance)
    monkeypatch.setattr(random, "uniform", lambda low, high: high)
    window = Client(Paths().socket)
    headers = Message()
    if header is not None:
        headers["Retry-After"] = header
    times: list[float] = []

    def respond(request: Request, *, timeout: float) -> BytesIO:
        times.append(clock.now())
        if len(times) % 3:
            raise HTTPError(request.full_url, 503, "refused", headers, BytesIO(b'{"error":"too_many_waiters"}'))
        return BytesIO(b'{"entries":[]}')

    monkeypatch.setattr(window._opener, "open", respond)
    for _ in range(2):
        assert window.request("GET", "/wait", timeout=20) == {"entries": []}
    delays = [times[i + 1] - times[i] for i in (0, 1, 3, 4)]
    assert all(minimum <= seconds <= maximum for seconds in delays)
    if header == "2":
        assert all(seconds > 2 for seconds in delays)
    assert capsys.readouterr().err.count("too_many_waiters") == 2


@pytest.mark.parametrize(("poll_timeout", "deadline", "expected"), [(3, 1.25, 1.25), (1, None, 1.0), (0, None, 0.0), ("0.25", None, 0.25)])
def test_refusal_respects_remaining_wait_budget(
    poll_timeout: str | float, deadline: float | None, expected: float, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_board import client
    from agent_board.clock import FakeClock
    from agent_board.errors import TooManyWaiters

    clock = FakeClock()
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(client, "sleep", clock.advance)
    window = Client(Paths().socket)
    attempts: list[float] = []

    def refuse(request: Request, *, timeout: float) -> None:
        attempts.append(clock.now())
        assert len(attempts) == 1
        raise TooManyWaiters(retry_after=5)

    monkeypatch.setattr(window, "_send", refuse)
    assert window.request("GET", "/wait", timeout=poll_timeout, deadline=deadline) == {"timeout": True}
    assert clock.now() == expected and attempts == [0]
    assert capsys.readouterr().err.count("too_many_waiters") == 1


def test_listen_carries_retry_after_across_short_poll_boundary(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_board import client
    from agent_board.clock import FakeClock
    from agent_board.errors import TooManyWaiters

    clock = FakeClock()
    monkeypatch.setattr(client, "monotonic", clock.now)
    monkeypatch.setattr(client, "sleep", clock.advance)
    window = Client(Paths().socket)
    attempts: list[float] = []

    def send(request: Request, *, timeout: float) -> dict[str, object]:
        attempts.append(clock.now())
        if len(attempts) == 1:
            raise TooManyWaiters(retry_after=4)
        return {"entries": []}

    monkeypatch.setattr(window, "_send", send)
    assert window.request("GET", "/wait", timeout=1, deadline=10) == {"timeout": True}
    assert window.request("GET", "/wait", timeout=5, deadline=10) == {"entries": []}
    assert len(attempts) == 2 and 4 <= attempts[1] <= 4.5
    assert capsys.readouterr().err.count("too_many_waiters") == 1


def test_follow_exits_four_when_another_wait_replaces_it(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_board import cli
    from agent_board.store_identity import Session

    monkeypatch.setattr(Paths, "read_session", lambda *args: Session("worker", "abc", "unused"))
    events = [{"id": "e-1", "task_id": "T1", "type": "post", "author": "worker", "data": {"text": "x"}, "cursor": 3},
              {"replaced": True}]
    monkeypatch.setattr(Client, "wait_stream", lambda self, **kwargs: iter(events))
    monkeypatch.setattr(sys, "argv", ["board", "--as", "worker@abc", "wait", "--follow"])
    assert cli.main() == 4
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("e-1 T1 worker post x [cursor 3]")
    assert lines[1].startswith("replaced") and "stop this loop" in lines[1]
