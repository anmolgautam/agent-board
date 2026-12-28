"""`wait --timeout 0` only reads. It never ends, or stands in for, a running listener of the same agent."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from agent_board.client import Client
from conftest import COORDINATOR
from test_wait_stream_cli import running

CHANNEL = "#ctx-fix"
READS = {
    "all": ("POST", "/wait", {"mode": "all", "show_once": True, "timeout": 0}),
    "needs_me": ("POST", "/wait", {"mode": "needs_me", "show_once": True, "timeout": 0}),
    "directed": ("POST", "/wait", {"mode": "directed", "show_once": True, "timeout": 0}),
    "inbox": ("GET", "/wait", {"timeout": 0}),
}


@pytest.fixture
def listening(tmp_path, monkeypatch):
    """One agent with a parked listener on a running service."""
    from contextlib import closing

    from agent_board.paths import Paths
    from agent_board.store import Store

    db = tmp_path / "plain.sqlite"
    with closing(Store(db)) as store:
        Paths().save_owner_token(store.bootstrap_owner())
        store.join(COORDINATOR, "claude", channels=[CHANNEL])
        store.coordinator_take(COORDINATOR, CHANNEL)
        session = store.join("worker", "codex", channels=[CHANNEL], team="claude")
        Paths().save_session(session)
        with running(db) as board, ThreadPoolExecutor(max_workers=1) as pool:
            parked, wait = Event(), board._changed.wait
            monkeypatch.setattr(board._changed, "wait", lambda timeout=None: (parked.set(), wait(timeout))[1])
            client = Client(board.unix.server_address, session)

            def listen(timeout=15):
                parked.clear()
                pending = pool.submit(client.request, "POST", "/wait", mode="all", show_once=True, timeout=timeout)
                assert parked.wait(5)
                return pending

            yield store, board, session, client, listen


@pytest.mark.parametrize("read", READS)
def test_a_plain_read_leaves_the_listener_running(listening, read):
    store, board, session, client, listen = listening
    pending = listen()
    ticket = board._waits[session.name]
    method, path, fields = READS[read]
    assert client.request(method, path, **fields)["timeout"] is True
    assert not pending.done() and board._waits[session.name] is ticket
    task = store.create_task(COORDINATOR, CHANNEL, "after the read", builder=session.name)
    board.notify_waiters()
    assert [entry["id"] for entry in pending.result(timeout=5)["entries"]] == [task.id]


def test_a_plain_read_is_not_counted_as_listening(listening):
    _, board, session, client, listen = listening
    method, path, fields = READS["all"]
    client.request(method, path, **fields)
    assert session.name not in board._waits and session.name not in board._listened
    listen(0.2).result(timeout=5)
    assert session.name in board._listened


def test_what_a_plain_read_showed_is_not_shown_again_by_the_listener(listening):
    store, board, session, client, listen = listening
    task = store.create_task(COORDINATOR, CHANNEL, "seen by the read", builder=session.name)
    method, path, fields = READS["all"]
    assert [entry["id"] for entry in client.request(method, path, **fields)["entries"]] == [task.id]
    pending = listen(0.3)
    assert pending.result(timeout=5) == {"timeout": True, "backlog": 1}


def test_the_command_reads_beside_a_running_listener(listening):
    _, _, session, _, listen = listening
    pending = listen()
    for extra in ([], ["--for-me"], ["--needs-me"]):
        result = subprocess.run(
            [sys.executable, "-m", "agent_board.cli", "--json", "wait", *extra, "--timeout", "0"], capture_output=True, text=True,
            env={**os.environ, "BOARD_AS": f"{session.name}@{session.handle}"}, timeout=20, check=False,
        )
        assert result.returncode == 1 and json.loads(result.stdout)["timeout"] is True, result
        assert not pending.done()


def test_a_real_wait_still_replaces_the_older_listener(listening):
    _, board, session, client, listen = listening
    pending = listen()
    assert client.request("POST", "/wait", mode="all", show_once=True, timeout=0.2)["timeout"] is True
    assert pending.result(timeout=5) == {"replaced": True}
