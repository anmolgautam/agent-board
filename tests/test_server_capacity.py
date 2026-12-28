"""Bounded Unix connection admission and transient connect retries."""

from argparse import Namespace
from errno import EAGAIN, ECONNREFUSED, EINPROGRESS, ENOENT
from pathlib import Path

import pytest

from agent_board import client, server
from agent_board.cli_errors import fix_line
from agent_board.errors import Busy
from helpers_server import http_board  # noqa: F401
from waits import MUST_HAPPEN


def test_listener_backlog_absorbs_a_hundred_normal_joins():
    assert server._UnixServer.request_queue_size == 128


@pytest.mark.parametrize("error_number", [ECONNREFUSED, EAGAIN], ids=["refused", "eagain"])
def test_connect_retries_only_before_a_request_has_been_sent(monkeypatch, error_number):
    attempts = []
    delays = []
    clock = [0.0]
    original = client.socket.socket

    class Socket(original):
        def connect(self, address):
            attempts.append(self)
            if len(attempts) < 4:
                raise OSError(error_number, "connect unavailable")

    def advance(seconds):
        delays.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(client.socket, "socket", Socket)
    monkeypatch.setattr(client, "monotonic", lambda: clock[0])
    monkeypatch.setattr(client, "sleep", advance)
    connection = client.UnixConnection(Path("test.sock"), timeout=8)
    try:
        connection.connect()
        assert len(attempts) == 4
        assert all(sock.fileno() == -1 for sock in attempts[:-1])
        assert len(delays) == 3
        assert 0 < sum(delays) < 2
        assert connection.sock.gettimeout() == 8
    finally:
        connection.close()


@pytest.mark.parametrize("timeout", [0.35, 12.0])
@pytest.mark.parametrize("error_number", [ECONNREFUSED, EAGAIN], ids=["refused", "eagain"])
def test_connect_retry_respects_caller_and_two_second_budget(monkeypatch, timeout, error_number):
    clock = [0.0]
    attempts = []

    def refuse(sock, address):
        attempts.append(sock)
        raise OSError(error_number, "connect unavailable")

    monkeypatch.setattr(client.socket.socket, "connect", refuse)
    monkeypatch.setattr(client, "monotonic", lambda: clock[0])
    monkeypatch.setattr(client, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    with pytest.raises(OSError) as failure:
        client.UnixConnection(Path("test.sock"), timeout=timeout).connect()
    assert failure.value.errno == error_number
    assert 1 < len(attempts) <= 24
    assert all(sock.fileno() == -1 for sock in attempts)
    assert clock[0] == pytest.approx(min(timeout, 2.0))


def test_connect_does_not_retry_other_blocking_errors(monkeypatch):
    attempts = []

    def cannot_connect(sock, address):
        attempts.append(sock)
        raise BlockingIOError(EINPROGRESS, "connect in progress")

    monkeypatch.setattr(client.socket.socket, "connect", cannot_connect)
    with pytest.raises(BlockingIOError) as failure:
        client.UnixConnection(Path("test.sock"), timeout=1).connect()
    assert failure.value.errno == EINPROGRESS
    attempt, = attempts
    assert attempt.fileno() == -1


def test_eagain_before_unkeyed_post_does_not_allow_a_replay_after_send(monkeypatch):
    attempts = []
    sent = []
    original = client.socket.socket

    class Socket(original):
        def connect(self, address):
            attempts.append(self)
            if len(attempts) == 1:
                raise BlockingIOError(EAGAIN, "connect unavailable")

        def sendall(self, data):
            sent.append((self, bytes(data)))

        def makefile(self, *args, **kwargs):
            raise ConnectionResetError()

    monkeypatch.setattr(client.socket, "socket", Socket)
    monkeypatch.setattr(client, "monotonic", lambda: 0.0)
    monkeypatch.setattr(client, "sleep", lambda seconds: None)
    with pytest.raises(Busy) as failure:
        client.Client(Path("test.sock")).request("POST", "/tasks/T1/post", text="progress")

    assert failure.value.details == {"ambiguous_write": True}
    refused, connected = attempts
    assert refused.fileno() == connected.fileno() == -1
    assert {peer for peer, _ in sent} == {connected}
    request = b"".join(data for _, data in sent)
    assert request.count(b"POST /tasks/T1/post HTTP/1.1") == 1
    assert request.endswith(b'{"text": "progress"}')


def test_missing_socket_and_refused_connect_have_different_messages():
    absent = client._unreachable(FileNotFoundError(ENOENT, "missing"))
    refused = client._unreachable(ConnectionRefusedError(ECONNREFUSED, "refused"))
    assert fix_line(absent, Namespace(command="wait")) != fix_line(refused, Namespace(command="wait"))


def test_waiters_reserve_free_slots_in_order_and_retries_keep_position():
    from agent_board.errors import TooManyWaiters
    from agent_board.server_wait import WaitAdmission

    queue = WaitAdmission(2)
    for actor in ("first", "second", "third", "first"):
        with pytest.raises(TooManyWaiters):
            queue.admit(actor, available=0, now=0.0)
    for actor in ("newcomer", "second"):
        with pytest.raises(TooManyWaiters):
            queue.admit(actor, available=1, now=1.0)
    queue.admit("first", available=1, now=1.0)
    queue.admit("second", available=1, now=1.0)
    queue.admit("newcomer", available=1, now=1.0)


def test_abandoned_wait_reservation_expires_after_eight_seconds():
    from agent_board.errors import TooManyWaiters
    from agent_board.server_wait import WaitAdmission

    queue = WaitAdmission(1)
    with pytest.raises(TooManyWaiters):
        queue.admit("gone", available=0, now=0.0)
    with pytest.raises(TooManyWaiters):
        queue.admit("active", available=1, now=7.9)
    queue.admit("active", available=1, now=8.0)


def test_short_burst_waits_for_next_released_request_slot(request, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from conftest import BUILDER

    pools = []
    unix_slots = server.BoardService._unix_slots

    def capture_pool(board):
        pool = unix_slots(board)
        pools.append(pool)
        return pool

    monkeypatch.setenv("BOARD_MAX_REQUESTS", "1")
    monkeypatch.setattr(server.BoardService, "_unix_slots", capture_pool)
    board = request.getfixturevalue("http_board")
    pool, = pools
    acquire = pool.acquire
    at_capacity = Event()

    def observe_acquire(blocking=True, timeout=None):
        if acquire(blocking=False):
            return True
        at_capacity.set()
        return blocking and acquire(timeout=timeout)

    monkeypatch.setattr(pool, "acquire", observe_acquire)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with pool:
            response = executor.submit(board.call, "GET", "/whoami", as_agent=BUILDER)
            assert at_capacity.wait(MUST_HAPPEN)
        reply = response.result(timeout=3)
    assert reply.status == 200
