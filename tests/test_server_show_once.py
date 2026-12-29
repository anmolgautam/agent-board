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
from waits import MUST_HAPPEN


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


def request(board, session, method, path, body=None, *, status=200, raw=False):
    """Drive one real HTTP handler to completion before inspecting its response."""
    headers = {"Authorization": f"Bearer {session.name}@{session.handle}.{session.secret}"}
    with closing(UnixConnection(board.unix.server_address, timeout=5)) as client:
        client.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        connection, address = board.unix.get_request()

        def read_reply():
            reply = client.getresponse()
            assert reply.status == status
            body = reply.read()
            return body if raw else json.loads(body)

        with ThreadPoolExecutor(1) as reader:
            response = reader.submit(read_reply)
            with connection:
                board.unix.finish_request(connection, address)
            return response.result(timeout=5)


def poll(board, session, **options):
    return request(board, session, "POST", "/wait", {"mode": "needs_me", "timeout": 0, **options})


def poll_once(board, session, **options):
    return poll(board, session, show_once=True, **options)


def mention(board, task):
    return board.store.post(COORDINATOR, task, f"@{REVIEWER} please review").id


def ids(reply):
    return [e["id"] for e in reply.get("entries", [])]


def test_written_actions_stay_pending_and_age_from_first_display(windows):
    start, session, clock, task = windows
    with start() as board:
        first = mention(board, task)
        assert ids(poll_once(board, session)) == [first]
        assert ids(poll_once(board, session)) == []
        assert ids(request(board, session, "GET", "/pending")) == [first]
        clock.advance(1799)
        second = mention(board, task)
        assert ids(poll_once(board, session, seen=[first])) == [second]
        clock.advance(1)
        assert ids(poll_once(board, session)) == [first]


def test_new_window_and_restarted_server_show_pending_actions(windows):
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll_once(board, session)) == [action]
        assert ids(poll_once(board, session)) == []
        resumed = board.store.resume(session, "claude")
        assert ids(poll_once(board, resumed)) == [action]
        assert ids(poll_once(board, resumed)) == []
    with start() as restarted:
        assert ids(poll_once(restarted, resumed)) == [action]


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
                poll_once(board, session)
        with monkeypatch.context() as patch:
            patch.setattr(_Handler, "_send", slow_write)
            assert ids(poll_once(board, session)) == [action]
        clock.advance(1)
        assert ids(poll_once(board, session)) == []


@pytest.mark.parametrize("count", [0, 50, 120])
def test_backlog_counts_hidden_and_off_page_actions(windows, count):
    start, session, _, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(count)]
        for offset in range(0, count + 50, 50):
            reply = poll_once(board, session)
            page = actions[offset:offset + 50]
            assert ids(reply) == page
            assert reply["backlog"] == count - len(page)


def test_oldest_shown_id_drops_after_501_deliveries(windows):
    start, session, _, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(501)]
        for offset in range(0, len(actions), 50):
            assert ids(poll_once(board, session)) == actions[offset:offset + 50]
        assert ids(poll_once(board, session)) == actions[:1]


def test_window_history_has_a_finite_capacity(monkeypatch):
    from agent_board import server_wait

    monkeypatch.setattr(server_wait, "_WINDOW_LIMIT", 2)
    shown = ShownActions(FakeClock().now)
    for actor in ("first", "second", "third"):
        shown.record(actor, "handle", ["e-1"])
    assert not shown.hidden("first", "handle")
    assert shown.hidden("second", "handle") == shown.hidden("third", "handle") == {"e-1"}


@pytest.mark.parametrize("replacement", ["classified", "raw"])
def test_complete_write_survives_same_window_poll_during_write(windows, monkeypatch, replacement):
    start, session, _, task = windows
    started, release = Event(), Event()
    with start() as board, ThreadPoolExecutor(1) as pool:
        action = mention(board, task)
        send = _Handler._send

        def stall(handler, *args, **kwargs):
            if handler.path == "/wait" and not started.is_set():
                started.set()
                assert release.wait(MUST_HAPPEN)
            elif handler.path == "/wait" and not release.is_set():
                raise BrokenPipeError()
            return send(handler, *args, **kwargs)

        monkeypatch.setattr(_Handler, "_send", stall)
        first = pool.submit(poll_once, board, session)
        try:
            assert started.wait(MUST_HAPPEN)
            if replacement == "classified":
                with pytest.raises(BrokenPipeError):
                    poll_once(board, session)
            else:
                assert action in ids(request(board, session, "GET", "/wait?timeout=0"))
        finally:
            release.set()
        assert ids(first.result(timeout=5)) == [action]
        assert ids(poll_once(board, session)) == []


def test_legacy_report_only_hides_current_duties(windows):
    start, session, _, task = windows
    with start() as board:
        first = mention(board, task)
        future_id = f"e-{int(first[2:]) + 1}"
        assert ids(poll_once(board, session, seen=[first, future_id])) == []
        assert mention(board, task) == future_id
        assert ids(poll_once(board, session)) == [future_id]
        assert ids(poll_once(board, session)) == []


def test_late_legacy_report_cannot_restart_an_expired_display(windows):
    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll_once(board, session)) == [action]
        clock.advance(1800)
        assert ids(poll_once(board, session, seen=[action])) == [action]
        assert ids(poll_once(board, session)) == []


def test_parked_wait_wakes_for_expiry(windows, monkeypatch):
    from agent_board import server

    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        assert ids(poll_once(board, session)) == [action]
        clock.advance(1799)
        monkeypatch.setattr(server, "monotonic", clock.now)
        monkeypatch.setattr(board._changed, "wait", clock.advance)
        assert ids(poll_once(board, session, timeout=2)) == [action]
        assert clock.now() == 1900


def test_resume_retires_history_and_in_flight_writer(windows, monkeypatch, tmp_path):
    start, session, _, task = windows
    with start() as board:
        first = mention(board, task)
        assert ids(poll_once(board, session)) == [first]
        second = mention(board, task)
        send = _Handler._send

        def rotate(handler, *args, **kwargs):
            if handler.path == "/wait":
                request(board, session, "POST", "/join", {
                    "name": session.name, "resume": session.handle, "kind": "claude", "cwd": str(tmp_path),
                })
            return send(handler, *args, **kwargs)

        monkeypatch.setattr(_Handler, "_send", rotate)
        assert ids(poll_once(board, session)) == [second]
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
                board.wait(session, 0, mode="all", show_once=True)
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
                assert release.wait(MUST_HAPPEN)

        monkeypatch.setattr(_Handler, "_wait_seen", wait_for_replacement)
        first = pool.submit(poll_once, board, session, seen=[action], timeout=1)
        try:
            assert admitted.wait(MUST_HAPPEN)
            with board._changed:
                ticket = board._waits[session.name]
            request(board, session, "POST", "/wait", {"mode": "invalid"}, status=400)
            with board._changed:
                assert board._waits[session.name] is ticket
            assert action in ids(request(board, session, "GET", "/wait?timeout=1"))
        finally:
            release.set()
        assert first.result(timeout=5) == {"replaced": True}
        assert ids(poll_once(board, session)) == [action]


@pytest.mark.parametrize("options", [{}, {"show_once": False}])
def test_timeout_bytes_and_dev_cli_without_opt_in(windows, options, capsys):
    from agent_board import cli

    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        page = poll(board, session, **options)
        assert ids(page) == [action]
        assert poll(board, session, **options) == page
        timeout = request(board, session, "POST", "/wait", {"mode": "needs_me", "timeout": 0, "seen": [action], **options}, raw=True)
        assert timeout == b'{"timeout":true}'
        assert cli._show_wait(json.loads(timeout), cli._Output(False)) == 1
        assert capsys.readouterr().out == "timeout\n"
        assert "backlog" not in page


@pytest.mark.parametrize("invalid", [1, 0, "true", None, []])
def test_show_once_requires_json_boolean(windows, invalid):
    start, session, _, _ = windows
    with start() as board:
        reply = request(board, session, "POST", "/wait", {"mode": "all", "show_once": invalid}, status=400)
        assert reply["error"] == "invalid_input"


@pytest.mark.parametrize("opt_in", [False, True])
def test_full_pending_count_runs_only_on_requested_final_page(windows, monkeypatch, opt_in):
    from agent_board import server

    start, session, clock, task = windows
    with start() as board:
        statements = []
        wakes = []

        def wake(seconds):
            wakes.append(seconds)
            clock.advance(seconds)
            if len(wakes) == 3:
                for _ in range(120):
                    mention(board, task)

        board.store._db.set_trace_callback(statements.append)
        monkeypatch.setattr(server, "monotonic", clock.now)
        monkeypatch.setattr(board._changed, "wait", wake)
        opts = {"show_once": True} if opt_in else {}
        page = poll(board, session, timeout=5, **opts)
        assert len(wakes) == 3 and len(ids(page)) == 50
        assert page.get("backlog") == (70 if opt_in else None)
        full = [sql for sql in statements if "SELECT id FROM task_review UNION" in sql and "LIMIT -1" in sql]
        assert len(full) == int(opt_in)


@pytest.mark.parametrize("next_poll_finished", [True, False])
def test_next_same_window_poll_after_send_keeps_receipt(windows, monkeypatch, next_poll_finished):
    start, session, _, task = windows
    admitted, release = Event(), Event()
    with start() as board, ThreadPoolExecutor(1) as pool:
        action = mention(board, task)
        send = _Handler._send
        next_poll = None

        def hold_ticket(_observation):
            admitted.set()
            assert release.wait(MUST_HAPPEN)

        def poll_after_send(handler, *args, **kwargs):
            nonlocal next_poll
            written = send(handler, *args, **kwargs)
            next_poll = pool.submit(board.wait, session, 0, observe=hold_ticket)
            assert admitted.wait(MUST_HAPPEN)
            if next_poll_finished:
                release.set()
                assert action in ids(next_poll.result(timeout=5))
            return written

        try:
            with monkeypatch.context() as patch:
                patch.setattr(_Handler, "_send", poll_after_send)
                assert ids(poll_once(board, session)) == [action]
        finally:
            release.set()
        assert next_poll is not None and action in ids(next_poll.result(timeout=5))
        assert ids(poll_once(board, session)) == []


@pytest.mark.parametrize("access", ["read", "write"])
def test_window_capacity_evicts_least_recently_used(monkeypatch, access):
    from agent_board import server_wait

    assert server_wait._WINDOW_LIMIT == 256
    monkeypatch.setattr(server_wait, "_WINDOW_LIMIT", 2)
    shown = ShownActions(FakeClock().now)
    shown.record("active", "h1", ["e-1"])
    shown.record("idle", "h2", ["e-2"])
    if access == "read":
        assert shown.hidden("active", "h1") == {"e-1"}
    else:
        shown.record("active", "h1", ["e-1"])
    shown.record("third", "h3", ["e-3"])
    assert shown.hidden("active", "h1") == {"e-1"}
    assert not shown.hidden("idle", "h2")


def test_legacy_only_report_expires_from_its_first_report(windows):
    start, session, clock, task = windows
    with start() as board:
        action = mention(board, task)
        assert poll_once(board, session, seen=[action]) == {"timeout": True, "backlog": 1}
        clock.advance(1799)
        assert poll_once(board, session, seen=[action]) == {"timeout": True, "backlog": 1}
        clock.advance(1)
        assert ids(poll_once(board, session)) == [action]


def test_http_uses_store_classifier(windows, monkeypatch):
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        calls = []
        classify = board.store.classified_page

        def trace(actor, **kwargs):
            calls.append((actor, kwargs["proof"]))
            return classify(actor, **kwargs)

        monkeypatch.setattr(board.store, "classified_page", trace)
        assert ids(poll_once(board, session)) == [action]
        assert calls == [(session.name, session)]


@pytest.mark.parametrize("opt_in", [False, True])
def test_rechecking_hidden_duties_needs_no_full_count_on_timeout(windows, monkeypatch, opt_in):
    from agent_board import server

    start, session, clock, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(2)]
        opts = {"show_once": True} if opt_in else {}
        assert ids(poll(board, session, **opts)) == actions
        statements = []
        board.store._db.set_trace_callback(statements.append)
        monkeypatch.setattr(server, "monotonic", clock.now)
        monkeypatch.setattr(board._changed, "wait", clock.advance)
        reply = poll(board, session, timeout=3, **(opts if opt_in else {"seen": actions}))
        assert reply == ({"timeout": True, "backlog": 2} if opt_in else {"timeout": True})
        checks = [sql for sql in statements if "SELECT id FROM task_review UNION" in sql]
        assert len(checks) >= 3
        assert all("LIMIT -1" not in sql for sql in checks)


def test_legacy_report_can_name_duty_beyond_page_probe(windows):
    start, session, _, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(120)]
        assert ids(poll_once(board, session, seen=[actions[-1]])) == actions[:50]
        assert ids(poll_once(board, session)) == actions[50:100]
        assert ids(poll_once(board, session)) == actions[100:-1]


def test_receipts_published_out_of_order_use_first_completion():
    clock = FakeClock(20)
    shown = ShownActions(clock.now)
    shown.record("agent", "handle", ["e-1"], at=20)
    shown.record("agent", "handle", ["e-1", "e-2"], at=10)
    clock.advance(1790)
    assert not shown.hidden("agent", "handle")


def test_shutdown_timeout_opt_in_counts_without_consuming_info(windows, monkeypatch):
    start, session, _, task = windows
    with start() as board:
        mention(board, task)
        note = board.store.post(COORDINATOR, task, "progress")
        with monkeypatch.context() as patch:
            patch.setattr(board, "_closing", True)
            assert poll(board, session, mode="all") == {"timeout": True}
            assert poll(board, session, mode="all", show_once=True) == {"timeout": True, "backlog": 1, "closing": True}
        assert note in board.store.inbox(session.name)


@pytest.mark.parametrize("mode", ["all", "directed"])
def test_a_stopping_service_hands_over_what_the_window_was_shown(windows, monkeypatch, mode):
    """The history ends with the service. The next one hides the same actions once the client reports them."""
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        first = poll_once(board, session, mode=mode)
        assert action in ids(first)
        actions = {entry["id"] for entry in first["entries"] if entry["delivery"] == "action"}
        waiting, wait = Event(), board._changed.wait
        monkeypatch.setattr(board._changed, "wait", lambda timeout: (waiting.set(), wait(timeout)))
        with ThreadPoolExecutor(max_workers=1) as pool:
            parked = pool.submit(poll, board, session, mode=mode, timeout=20, show_once=True)
            assert waiting.wait(5)
            with board._changed:  # What a stop does first. This request bypasses the drain that keeps the store open.
                board._closing = True
                board._shown.clear()
                board._changed.notify_all()
            goodbye = parked.result(timeout=5)
            board._closing = False
    assert goodbye.pop("backlog", 1) == 1
    assert goodbye == {"timeout": True, "closing": True, "shown": sorted(actions)}
    with start() as board:
        assert poll_once(board, session, mode=mode, seen=goodbye["shown"])["timeout"] is True


@pytest.mark.parametrize("legacy_options", [{}, {"show_once": False}])
def test_legacy_wait_ignores_same_window_server_displays(windows, legacy_options):
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        first = poll_once(board, session)
        assert ids(first) == [action] and first["backlog"] == 0
        legacy_page = {"entries": first["entries"]}
        assert poll(board, session, **legacy_options) == legacy_page
        assert poll_once(board, session) == {"timeout": True, "backlog": 1}
        assert poll(board, session, **legacy_options) == legacy_page
        assert poll(board, session, seen=[action], **legacy_options) == {"timeout": True}


@pytest.mark.parametrize("report_seen", [False, True], ids=["legacy-page", "legacy-seen"])
def test_opt_in_wait_ignores_same_window_legacy_history(windows, report_seen):
    start, session, _, task = windows
    with start() as board:
        action = mention(board, task)
        if report_seen:
            assert poll(board, session, seen=[action]) == {"timeout": True}
        else:
            assert ids(poll(board, session)) == [action]

        assert ids(poll_once(board, session)) == [action]
        assert poll_once(board, session) == {"timeout": True, "backlog": 1}


def test_old_backlog_request_field_is_rejected(windows):
    start, session, _, _ = windows
    with start() as board:
        reply = request(board, session, "POST", "/wait", {"mode": "all", "backlog": True}, status=400)
        assert reply["error"] == "invalid_input"


def test_legacy_reports_refresh_and_keep_only_the_last_page(windows):
    start, session, clock, task = windows
    with start() as board:
        actions = [mention(board, task) for _ in range(51)]
        assert ids(poll(board, session, seen=actions[:50])) == actions[50:]
        clock.advance(1799)
        assert ids(poll(board, session, seen=[actions[0], actions[50]])) == [actions[1]]
        clock.advance(1)
        assert ids(poll(board, session)) == actions[1:50]
        clock.advance(1799)
        assert ids(poll(board, session)) == actions[:50]
