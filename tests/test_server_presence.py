"""Presence hooks with isolated stores and deterministic clocks."""

from collections import Counter
from contextlib import closing
from http.client import HTTPConnection
import json
import logging
from threading import Event, Thread

import pytest

from agent_board import api, server
from agent_board.auth import RequestAuth
from agent_board.client import UnixConnection
from agent_board.clock import FakeClock
from agent_board.errors import Busy
from agent_board.presence import WaitEpisode, WaitTicket
from agent_board.server import _AsgiServer, _Handler, create_server
from agent_board.store import Store
from waits import MUST_HAPPEN


def _session_seen(store, session):
    return store._db.execute(
        "SELECT last_seen FROM sessions WHERE name=? AND handle=?", (session.name, session.handle),
    ).fetchone()[0]


def test_issue_stamps_new_helper_and_resumed_windows(tmp_path):
    clock = FakeClock(100)
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        first = store.join("first", "codex")
        assert _session_seen(store, first) == 100
        clock.advance(10)
        helper = store.join("helper", "codex", parent=first)
        assert _session_seen(store, helper) == 110
        assert _session_seen(store, first) == 100
        clock.advance(10)
        resumed = store.resume(first, "codex")
        assert _session_seen(store, resumed) == 120
        assert _session_seen(store, first) == 100


def test_seen_write_matches_exact_live_window_and_only_advances(tmp_path):
    clock = FakeClock(100)
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        old = store.join("first", "codex")
        clock.advance(10)
        current = store.resume(old, "codex")
        assert not store.touch_seen(old.name, old.handle, 150)
        assert store.touch_seen(current.name, current.handle, 145)
        assert not store.touch_seen(current.name, current.handle, 140)
        assert _session_seen(store, old) == 100
        assert _session_seen(store, current) == 145


def test_flush_cannot_persist_a_later_requests_unanswered_observation(tmp_path):
    clock = FakeClock(100)
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        auth = RequestAuth(store, store.bootstrap_owner())
        session = store.join("first", "codex")
        with _AsgiServer("127.0.0.1", 0, store, auth, clock=clock) as board:
            clock.advance(30)
            answered = board.capture_seen(session.name, session.handle)
            board.record_seen(answered)
            clock.advance(10)
            waiting = board.capture_seen(session.name, session.handle)
            board.record_seen(waiting)
            board.flush_seen(answered)
            assert _session_seen(store, session) == 130
            assert board._seen[session.name].observation.seen == 140


@pytest.fixture
def presence_board(tmp_path):
    clock = FakeClock(100)
    path = tmp_path / "board.db"
    with closing(Store(path, clock=clock)) as store:
        token = store.bootstrap_owner()
        session = store.join("first", "codex")
    with create_server(path, port=0, owner_token=token, clock=clock) as board:
        ready = Event()
        worker = Thread(target=board.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
        worker.start()
        try:
            assert ready.wait(MUST_HAPPEN)
            assert isinstance(board, _AsgiServer)
            yield board, board.store, clock, session
        finally:
            board.shutdown()
            worker.join(5)
            assert not worker.is_alive()


def _request(board, verb, path, session=None, *, owner=False):
    headers = {}
    if session is not None:
        headers["Authorization"] = f"Bearer {session.name}@{session.handle}.{session.secret}"
    connection = (
        HTTPConnection("127.0.0.1", board.port, timeout=5) if owner
        else UnixConnection(board.unix.server_address, timeout=5)
    )
    with closing(connection):
        connection.request(verb, path, headers=headers)
        response = connection.getresponse()
        result = (response.status, json.loads(response.read()))
    if not owner:
        with board._requests:
            assert board._requests.wait_for(lambda: board._active == 0, timeout=MUST_HAPPEN)
    return result


def _before_send(monkeypatch, capture):
    original_send = _Handler._send

    def send(handler, status, reply=None, **headers):
        capture()
        original_send(handler, status, reply, **headers)

    monkeypatch.setattr(_Handler, "_send", send)


@pytest.mark.parametrize(("verb", "path", "status"), [
    ("GET", "/tasks", 200),
    ("GET", "/unsupported", 404),
    ("POST", "/claim", 400),
    ("POST", "/tasks/T1/takeover", 400),
    ("GET", "/wait?timeout=0", 200),
])
def test_authenticated_route_edge_flushes_after_response(presence_board, monkeypatch, verb, path, status):
    board, store, clock, session = presence_board
    clock.advance(30)
    when_sending = []
    _before_send(monkeypatch, lambda: when_sending.append(_session_seen(store, session)))
    actual_status, _ = _request(board, verb, path, session)
    assert actual_status == status
    assert when_sending == [100]
    assert _session_seen(store, session) == 130


def test_pre_auth_and_owner_paths_do_not_track_agent_presence(presence_board):
    board, store, clock, session = presence_board
    clock.advance(30)
    assert _request(board, "GET", "/wait?timeout=0&type=bad", session)[0] == 400
    assert _request(board, "GET", "/tasks", session, owner=True)[0] == 403
    assert _request(board, "GET", "/tasks")[0] == 401
    assert _request(board, "POST", "/up")[0] == 200
    assert _request(board, "POST", "/down", session)[0] == 403
    assert not board._seen
    assert _session_seen(store, session) == 100


def test_successful_proof_backed_up_records_presence(presence_board, monkeypatch):
    board, store, clock, session = presence_board
    clock.advance(30)
    monkeypatch.setattr(api, "prepare_up", lambda _values: None)
    monkeypatch.setattr(api, "up", lambda _store, _values, proof, **_options: {"name": proof.name})
    assert _request(board, "POST", "/up", session)[0] == 200
    assert _session_seen(store, session) == 130


def test_busy_flush_does_not_replace_sent_response(presence_board, monkeypatch, caplog):
    board, store, clock, session = presence_board
    clock.advance(30)
    actions = []

    def refuse(*_args):
        actions.append("flush")
        raise Busy()

    monkeypatch.setattr(store, "touch_seen", refuse)
    _before_send(monkeypatch, lambda: actions.append("response"))
    with caplog.at_level(logging.DEBUG):
        assert _request(board, "GET", "/tasks", session)[0] == 200
    assert actions == ["response", "flush"]
    assert _session_seen(store, session) == 100
    assert board._seen[session.name].observation.persisted == 100
    assert "presence_touch_skipped" in caplog.messages


def test_delayed_old_observation_cannot_override_resumed_window(presence_board):
    board, store, clock, session = presence_board
    clock.advance(30)
    stale = board.capture_seen(session.name, session.handle)
    resumed = store.resume(session, "codex")
    current = board.capture_seen(resumed.name, resumed.handle)
    board.record_seen(current)
    board.record_seen(stale)
    board.flush_seen(stale)
    assert board._seen[resumed.name].observation == current
    assert _session_seen(store, session) == 100
    assert _session_seen(store, resumed) == 130


def test_flush_throttles_20_windows_over_60_simulated_seconds(presence_board):
    board, store, clock, _ = presence_board
    sessions = [store.join(f"window-{i}", "codex") for i in range(20)]
    updates = []
    store._db.set_trace_callback(
        lambda sql: updates.append(clock.now()) if sql.lstrip().startswith("UPDATE sessions SET last_seen") else None,
    )
    for _ in range(60):
        clock.advance(1)
        for session in sessions:
            seen = board.capture_seen(session.name, session.handle)
            board.record_seen(seen)
            board.flush_seen(seen)
    assert Counter(updates) == {130: 20, 160: 20}


def test_wait_marks_only_first_check_and_replacement_preserves_episode(presence_board, monkeypatch):
    board, store, clock, session = presence_board
    real_checks = store.inbox
    checks = []

    def inbox(*args, **kwargs):
        checks.append(clock.now())
        return real_checks(*args, **kwargs)

    def replaced(_timeout):
        assert board._waits[session.name].blocked_since == 100
        clock.advance(1)
        monkeypatch.setattr(board._changed, "wait", clock.advance)
        assert board.wait(session, 1) == {"timeout": True}
        assert board._last_wait[session.name].since == 100

    monkeypatch.setattr(server, "monotonic", clock.now)
    monkeypatch.setattr(store, "inbox", inbox)
    monkeypatch.setattr(board._changed, "wait", replaced)
    assert _request(board, "GET", "/wait?timeout=2", session) == (200, {"replaced": True})
    assert checks == [100, 101, 102]
    assert board._last_wait[session.name] == WaitEpisode(session.handle, 102, 100)
    assert board._seen[session.name].observation.seen == 100


def test_wait_rechecks_do_not_repeat_observation_and_new_handle_starts_fresh(presence_board, monkeypatch):
    board, store, clock, original = presence_board
    monkeypatch.setattr(server, "monotonic", clock.now)
    monkeypatch.setattr(board._changed, "wait", clock.advance)
    assert _request(board, "GET", "/wait?timeout=3", original) == (200, {"timeout": True})
    assert board._seen[original.name].observation.seen == 100
    assert board._last_wait[original.name] == WaitEpisode(original.handle, 103, 100)
    clock.advance(1)
    resumed = store.resume(original, "codex")
    assert _request(board, "GET", "/wait?timeout=1", resumed) == (200, {"timeout": True})
    assert board._last_wait[resumed.name] == WaitEpisode(resumed.handle, 105, 104)
    assert board._seen[resumed.name].observation.seen == 104


def test_close_clears_pending_and_recent_presence(tmp_path):
    clock = FakeClock(100)
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        auth = RequestAuth(store, store.bootstrap_owner())
        session = store.join("first", "codex")
        with _AsgiServer("127.0.0.1", 0, store, auth, clock=clock) as board:
            observation = board.capture_seen(session.name, session.handle)
            board.record_seen(observation)
            board._waits[session.name] = WaitTicket(session.handle, 100)
            board._last_wait[session.name] = WaitEpisode(session.handle, 101, 100)
        board.record_seen(observation)
        assert board._seen == board._waits == board._last_wait == {}
        with _AsgiServer("127.0.0.1", 0, store, auth, clock=clock) as restarted:
            assert restarted._seen == restarted._waits == restarted._last_wait == {}
            assert _session_seen(store, session) == 100


def test_first_check_delivery_does_not_start_wait_episode(presence_board, monkeypatch):
    board, store, _clock, session = presence_board
    author = store.join("author", "claude")
    store.coordinator_take(author.name, "general")
    task = store.create_task(author.name, "general", "Share a result")
    event = store.post(author.name, task.subject, "@first Ready")

    def must_not_block(_timeout):
        pytest.fail("first-check delivery unexpectedly entered the condition wait")

    monkeypatch.setattr(board._changed, "wait", must_not_block)
    status, payload = _request(board, "GET", "/wait?timeout=3", session)
    assert status == 200
    assert event.id in {delivery["id"] for delivery in payload["entries"]}
    assert session.name not in board._last_wait


def test_owner_batch_flags_agent_with_pending_action_and_no_wait(presence_board):
    from agent_board import server_presence
    board, store, clock, session = presence_board
    channel = store._agent(session.name).channels[0]
    store.join("second", "codex", channels=[channel])
    store.post("first", "R1", "@second please look")
    assert server_presence.snapshot_activity(board).started_at == board._started_at
    clock.advance(30)
    quiet = server_presence.who_owner(board, [channel])[channel]
    assert all(row.not_listening is None for row in quiet.agents)
    clock.advance(600)
    flagged = {row.name: row for row in server_presence.who_owner(board, [channel])[channel].agents}
    assert flagged["second"].not_listening is not None
    assert flagged["first"].not_listening is None


def _flagged(board, channel):
    from agent_board import server_presence
    page = server_presence.who_owner(board, [channel])[channel]
    return {alert.name for alert in page.alerts}


def test_wait_that_returns_at_once_records_its_end(presence_board):
    from agent_board import server_presence
    board, store, clock, session = presence_board
    channel = store._agent(session.name).channels[0]
    second = store.join("second", "codex", channels=[channel])
    store.post("first", "R1", "@second please look")
    clock.advance(700)
    assert "second" in _flagged(board, channel)
    reply = board.wait(second, 1)
    assert reply.get("entries") or reply.get("actions") or reply.get("timeout") is not None
    assert "second" in server_presence.snapshot_activity(board).listened
    assert "second" not in _flagged(board, channel)


def test_resumed_window_does_not_inherit_idle_time_from_before_it_existed(presence_board):
    board, store, clock, session = presence_board
    channel = store._agent(session.name).channels[0]
    second = store.join("second", "codex", channels=[channel])
    store.post("first", "R1", "@second please look")
    board.record_seen(board.capture_seen("second", second.handle))
    clock.advance(700)
    assert "second" in _flagged(board, channel)
    resumed = store.resume(second, "codex")
    board.record_seen(board.capture_seen("second", resumed.handle))
    assert "second" not in _flagged(board, channel)
    clock.advance(601)
    assert "second" in _flagged(board, channel)


def test_resume_after_an_accepted_wait_is_not_flagged_until_the_threshold_after_issue(presence_board):
    board, store, clock, session = presence_board
    channel = store._agent(session.name).channels[0]
    second = store.join("second", "codex", channels=[channel])
    store.post("first", "R1", "@second please look")
    clock.advance(700)
    board.wait(second, 1)  # accepted, returns at once with the pending action
    assert "second" not in _flagged(board, channel)
    clock.advance(1)
    store.resume(second, "codex")  # the new window makes no request of its own yet
    assert "second" not in _flagged(board, channel)
    clock.advance(599)
    assert "second" not in _flagged(board, channel)
    clock.advance(1)
    assert "second" in _flagged(board, channel)


def test_restart_preserves_the_issue_time_of_a_resumed_window(tmp_path):
    from agent_board import server_presence
    clock = FakeClock(100)
    path = tmp_path / "board.db"
    with closing(Store(path, clock=clock)) as store:
        token = store.bootstrap_owner()
    with create_server(path, port=0, owner_token=token, clock=clock) as board:
        board.store.join("author", "codex")
        board.store.join("first", "codex")
        session = board.store.join("resumed", "codex")
        board.store.post("author", "R1", "@resumed @first please look")
        clock.advance(100)
        board.store.resume(session, "codex")
        clock.advance(700)
        assert _flagged(board, "general") == {"resumed", "first"}

    with create_server(path, port=0, owner_token=token, clock=clock) as restarted:
        page = server_presence.who_owner(restarted, ["general"])["general"]
        assert [(entry.name, entry.alert.idle_seconds) for entry in page.alerts] == [("resumed", 700)]
        rows = {row.name: row for row in page.agents}
        assert rows["resumed"].not_listening == page.alerts[0].alert
        assert rows["first"].not_listening is None
