from contextlib import contextmanager
import json
import os
from select import select
import signal
import subprocess
import sys
from threading import Event, Thread

import pytest

from agent_board.client import Client, InvalidResponse
from agent_board.errors import SessionReplaced
from agent_board.paths import Paths
from agent_board.server import create_server
from conftest import COORDINATOR


@contextmanager
def running(db):
    with create_server(db, port=0) as service:
        ready = Event()
        thread = Thread(target=service.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
        thread.start()
        try:
            assert ready.wait(5)
            yield service
        finally:
            service.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def read_event(proc):
    assert select([proc.stdout], [], [], 8)[0], "no flushed stream event"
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
                assert truncated.wait(timeout=5)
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
