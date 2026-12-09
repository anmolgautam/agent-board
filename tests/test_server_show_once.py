"""Classified wait delivery through the Unix handler, with an explicitly driven clock."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Event

import pytest

from agent_board.client import UnixConnection
from agent_board.clock import FakeClock
from agent_board.server import _Handler, create_server
from agent_board.server_wait import ShownActions
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REVIEWER


@pytest.fixture
def windows(tmp_path):
    clock = FakeClock(100)
    database = tmp_path / "board.sqlite"
    with closing(Store(database, clock=clock)) as store:
        owner = store.bootstrap_owner()
        store.join(COORDINATOR, "claude")
        session = store.join(REVIEWER, "claude")
        store.join(BUILDER, "codex", team="claude")
        store.coordinator_take(COORDINATOR, "general")
        task = store.create_task(COORDINATOR, "general", "Review", builder=BUILDER, reviewer=REVIEWER).task_id

    def start():
        return create_server(database, port=0, clock=clock, owner_token=owner)

    return start, session, clock, task


def request(board, session, method, path, body=None, *, status=200):
    """Drive one real HTTP handler to completion before inspecting its response."""
    headers = {"Authorization": f"Bearer {session.name}@{session.handle}.{session.secret}"}
    with closing(UnixConnection(board.unix.server_address, timeout=5)) as client:
        client.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        connection, address = board.unix.get_request()

        def read_reply():
            reply = client.getresponse()
            assert reply.status == status
            return json.loads(reply.read())

        with ThreadPoolExecutor(1) as reader:
            response = reader.submit(read_reply)
            with connection:
                board.unix.finish_request(connection, address)
            return response.result(timeout=5)


def poll(board, session, **options):
    return request(board, session, "POST", "/wait", {"mode": "needs_me", "timeout": 0, **options})


def mention(board, task):
    return board.store.post(COORDINATOR, task, f"@{REVIEWER} please review").id


def ids(reply):
    return [e["id"] for e in reply.get("entries", [])]


def test_written_actions_stay_pending_and_age_from_first_display(windows):
    start, session, clock, task = windows
    with start() as board:
        first = mention(board, task)
        assert ids(poll(board, session)) == [first]
        assert ids(poll(board, session)) == []
        assert ids(request(board, session, "GET", "/pending")) == [first]
        clock.advance(1799)
        second = mention(board, task)
        assert ids(poll(board, session, seen=[first])) == [second]
        clock.advance(1)
        assert ids(poll(board, session)) == [first]


def test_new_window_and_restarted_server_show_pending_actions(windows):
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll(board, session)) == [action]
        assert ids(poll(board, session)) == []
        resumed = board.store.resume(session, "claude")
        assert ids(poll(board, resumed)) == [action]
        assert ids(poll(board, resumed)) == []
    with start() as restarted:
        assert ids(poll(restarted, resumed)) == [action]


def test_failed_write_records_nothing_and_successful_retry_records_page(windows, monkeypatch):
    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        send = _Handler._send

        def partial(handler, status, payload, **headers):
            handler.wfile.write(b"HTTP/1.0 200 OK\r\n")
            raise BrokenPipeError()

        def slow_write(handler, *args, **kwargs):
            clock.advance(1799)
            return send(handler, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(_Handler, "_send", partial)
            with pytest.raises(BrokenPipeError):
                poll(board, session)
        with monkeypatch.context() as patch:
            patch.setattr(_Handler, "_send", slow_write)
            assert ids(poll(board, session)) == [action]
        clock.advance(1)
        assert ids(poll(board, session)) == []


@pytest.mark.parametrize("count", [0, 50, 120])
def test_backlog_counts_hidden_and_off_page_actions(windows, count):
    start, session, _, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(count)]
        for offset in range(0, count + 50, 50):
            reply = poll(board, session)
            page = actions[offset:offset + 50]
            assert ids(reply) == page
            assert reply["backlog"] == count - len(page)


def test_oldest_shown_id_drops_after_501_deliveries(windows):
    start, session, _, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(501)]
        for offset in range(0, len(actions), 50):
            assert ids(poll(board, session)) == actions[offset:offset + 50]
        assert ids(poll(board, session)) == actions[:1]


def test_window_history_has_a_finite_capacity(monkeypatch):
    from agent_board import server_wait

    monkeypatch.setattr(server_wait, "_WINDOW_LIMIT", 2)
    shown = ShownActions(FakeClock().now)
    for actor in ("first", "second", "third"):
        shown.record(actor, "handle", ["e-1"])
    assert not shown.hidden("first", "handle")
    assert shown.hidden("second", "handle") == shown.hidden("third", "handle") == {"e-1"}


@pytest.mark.parametrize("replacement", ["classified", "raw"])
def test_replacement_during_write_prevents_late_record(windows, monkeypatch, replacement):
    start, session, _, task = windows
    started, release = Event(), Event()
    with start() as board, ThreadPoolExecutor(1) as pool:
        action = mention(board, task)
        send = _Handler._send

        def stall(handler, *args, **kwargs):
            if handler.path == "/wait" and not started.is_set():
                started.set()
                assert release.wait(5)
            elif handler.path == "/wait" and not release.is_set():
                raise BrokenPipeError()
            return send(handler, *args, **kwargs)

        monkeypatch.setattr(_Handler, "_send", stall)
        first = pool.submit(poll, board, session)
        try:
            assert started.wait(5)
            if replacement == "classified":
                with pytest.raises(BrokenPipeError):
                    poll(board, session)
            else:
                assert action in ids(request(board, session, "GET", "/wait?timeout=0"))
        finally:
            release.set()
        assert ids(first.result(timeout=5)) == [action]
        assert ids(poll(board, session)) == [action]
        assert ids(poll(board, session)) == []


def test_legacy_report_only_hides_current_duties(windows):
    start, session, _, task = windows
    with start() as board:
        first = mention(board, task)
        future_id = f"e-{int(first[2:]) + 1}"
        assert ids(poll(board, session, seen=[first, future_id])) == []
        assert mention(board, task) == future_id
        assert ids(poll(board, session)) == [future_id]
        assert ids(poll(board, session)) == []


def test_late_legacy_report_cannot_restart_an_expired_display(windows):
    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll(board, session)) == [action]
        clock.advance(1800)
        assert ids(poll(board, session, seen=[action])) == [action]
        assert ids(poll(board, session)) == []


def test_parked_wait_wakes_for_expiry(windows, monkeypatch):
    from agent_board import server

    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll(board, session)) == [action]
        clock.advance(1799)
        monkeypatch.setattr(server, "monotonic", clock.now)
        monkeypatch.setattr(board._changed, "wait", clock.advance)
        assert ids(poll(board, session, timeout=2)) == [action]
        assert clock.now() == 1900


def test_resume_retires_history_and_in_flight_writer(windows, monkeypatch, tmp_path):
    start, session, _, task = windows
    with start() as board:
        first = mention(board, task)
        assert ids(poll(board, session)) == [first]
        second = mention(board, task)
        send = _Handler._send

        def rotate(handler, *args, **kwargs):
            if handler.path == "/wait":
                request(board, session, "POST", "/join", {
                    "name": session.name, "resume": session.handle, "kind": "claude", "cwd": str(tmp_path),
                })
            return send(handler, *args, **kwargs)

        monkeypatch.setattr(_Handler, "_send", rotate)
        assert ids(poll(board, session)) == [second]
        with board._changed:
            assert not board._shown.hidden(session.name, session.handle)


def test_rotation_before_page_transaction_preserves_unread_info(windows, monkeypatch):
    from agent_board.errors import SessionReplaced

    start, session, _, task = windows
    with start() as board:
        note = board.store.post(COORDINATOR, task, "progress")
        expire = board.store.expire_due

        def rotate():
            expire()
            board.store.resume(session, "claude")

        with monkeypatch.context() as patch:
            patch.setattr(board.store, "expire_due", rotate)
            with pytest.raises(SessionReplaced):
                board.wait(session, 0, mode="all")
        assert note in board.store.inbox(REVIEWER)

def test_invalid_poll_preserves_ticket_and_replaced_wait_records_no_report(windows, monkeypatch):
    start, session, _, task = windows
    admitted, release = Event(), Event()
    with start() as board, ThreadPoolExecutor(1) as pool:
        action = mention(board, task)
        observe = _Handler._wait_seen

        def wait_for_replacement(handler, observation):
            observe(handler, observation)
            if handler.command == "POST" and not admitted.is_set():
                admitted.set()
                assert release.wait(5)

        monkeypatch.setattr(_Handler, "_wait_seen", wait_for_replacement)
        first = pool.submit(poll, board, session, seen=[action])
        try:
            assert admitted.wait(5)
            with board._changed:
                ticket = board._waits[session.name]
            request(board, session, "POST", "/wait", {"mode": "invalid"}, status=400)
            with board._changed:
                assert board._waits[session.name] is ticket
            assert action in ids(request(board, session, "GET", "/wait?timeout=0"))
        finally:
            release.set()
        assert first.result(timeout=5) == {"replaced": True}
        assert ids(poll(board, session)) == [action]
