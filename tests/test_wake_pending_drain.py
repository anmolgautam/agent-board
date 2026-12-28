"""A wake receipt is scoped to the page the bound session actually received."""

import pytest

from agent_board import server_wait
from agent_board.errors import InvalidInput
from conftest import BUILDER
from helpers_server import CHANNEL, http_board  # noqa: F401
from waits import MUST_HAPPEN


def _setup(board):
    store = board.store
    session = store.join("drainer", "codex", channels=[CHANNEL])
    task = board.create()
    requests = [store.ask(BUILDER, task, session.name, f"Question {n}?") for n in range(3)]
    ids = [int(r.id[2:]) for r in requests]
    with store._write():
        store._db.execute("UPDATE channels SET git_dir='fixture' WHERE channel=?", (CHANNEL,))
        store._db.execute("""INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,
                          generation,generation_floor,channel,repo_id,expires_at) VALUES (?,'codex_queue','00000000-0000-0000-0000-000000000001','verified',
                          ?,100,1,1,?,(SELECT repo_id FROM channels WHERE channel=?),1000)""", (session.name, session.handle, CHANNEL, CHANNEL))
        store._db.execute("""INSERT INTO wake_dispatch(agent,generation,newest_event_id,notified_event_id,state)
                             VALUES (?,1,?,?,'sent')""", (session.name, ids[-1], ids[-1]))
    return session, ids


def test_receipt_follows_successful_write_and_contiguous_page(board):
    store = board.store
    session, ids = _setup(board)
    query = {"mode": "wake", "limit": "1"}
    def mark():
        return store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0]

    pages = []
    server_wait.drain_pending(store, session, query, lambda p: False)
    assert mark() is None
    def send(page):
        pages.append(page)
        return True
    with pytest.raises(InvalidInput):
        server_wait.drain_pending(store, session, {**query, "after": f"e-{ids[1]}"}, send)
    server_wait.drain_pending(store, session, query, send)
    assert [r["id"] for r in pages[-1]["entries"]] == [f"e-{ids[0]}"]
    assert mark() == ids[0]
    server_wait.drain_pending(store, session, {**query, "after": pages[-1]["next_after"]}, send)
    assert mark() == ids[1]


def test_revocation_during_write_does_not_receipt_new_generation(board):
    store = board.store
    session, _ = _setup(board)
    def revoke(_):
        with store._write():
            store._db.execute("UPDATE wake_targets SET state='off'")
        return True
    server_wait.drain_pending(store, session, {"mode": "wake"}, revoke)
    assert store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None


def test_omitted_cursor_resumes_from_last_receipted_page(board):
    store = board.store
    session, ids = _setup(board)
    seen = []
    def send(payload):
        seen.extend(r["id"] for r in payload["entries"])
        return True
    for _ in ids:
        server_wait.drain_pending(store, session, {"mode": "wake", "limit": "1"}, send)
    assert seen == [f"e-{n}" for n in ids]


def test_unavailable_binding_reads_without_receipt(board):
    store = board.store
    session, ids = _setup(board)
    with store._write():
        store._db.execute("UPDATE wake_targets SET expires_at=100")
    pages = []
    def send(payload):
        pages.append(payload)
        return True
    server_wait.drain_pending(store, session, {"mode": "wake", "limit": "999"}, send)
    assert pages[0]["receipt_status"] == "binding_unavailable"
    assert [r["id"] for r in pages[0]["entries"]] == [f"e-{n}" for n in ids]
    assert store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None


def test_full_fifty_item_page_advertises_continuation(board):
    session, ids = _setup(board)
    for batch in range(5):
        task = board.create()
        for index in range(10):
            latest = board.store.ask(BUILDER, task, session.name, f"Item {batch}/{index}?")
    with board.store._write():
        board.store._db.execute("UPDATE wake_dispatch SET newest_event_id=?", (int(latest.id[2:]),))
    pages = []
    def send(payload):
        pages.append(payload)
        return True
    server_wait.drain_pending(board.store, session, {"mode": "wake", "limit": "501"}, send)
    assert len(pages[0]["entries"]) == 50
    from agent_board.store_wake_drains import is_continuation

    assert is_continuation(pages[0]["next_after"])
    server_wait.drain_pending(board.store, session, {"mode": "wake", "after": pages[0]["next_after"]}, send)
    assert pages[1]["entries"][0]["id"] != pages[0]["entries"][-1]["id"]


def test_cli_pending_passes_the_cursor_without_registering_a_wait():
    from argparse import Namespace
    from types import SimpleNamespace
    from agent_board import cli_wait

    calls = []
    shown = []
    class Client:
        def request(self, method, path, **fields):
            calls.append((method, path, fields))
            return {"entries": [], "next_after": None, "receipt_status": "unbound"}

    cli_wait.dispatch(Namespace(command="pending", limit=21, after="e-7"), SimpleNamespace(client=Client()),
                      SimpleNamespace(show=lambda payload, text: shown.append((payload, text)), actor=None))
    assert calls == [("GET", "/pending", {"mode": "wake", "after": "e-7", "limit": 21})]
    assert "unbound" in shown[0][1]


def test_seven_day_lease_renews_only_for_the_live_window_before_expiry(board):
    from agent_board import store_wake
    from agent_board.store_wake_controls import binding_generation

    store = board.store
    session, _ = _setup(board)
    with store._write():
        store_wake.renew_binding_lease(store._db, session.name, "old", 999)
        assert binding_generation(store._db, session.name, CHANNEL, 1001) is None
        store_wake.renew_binding_lease(store._db, session.name, session.handle, 999)
        assert binding_generation(store._db, session.name, CHANNEL, 999 + 7 * 86400 - 1) == 1
        assert binding_generation(store._db, session.name, CHANNEL, 999 + 7 * 86400 + 1) is None
        store_wake.renew_binding_lease(store._db, session.name, session.handle, 999 + 7 * 86400 + 1)
        assert binding_generation(store._db, session.name, CHANNEL, 999 + 7 * 86400 + 2) is None


def test_owner_resume_changes_only_named_pair_on_one_task(board):
    from agent_board import store_wake_resume
    from agent_board.errors import NotAllowed, InvalidTransition
    from conftest import COORDINATOR, REVIEWER

    store = board.store
    task = board.create()
    tid = int(task[1:])
    with store._write():
        for peer in (COORDINATOR, REVIEWER):
            lo, hi = sorted((peer, BUILDER))
            store._db.execute("""INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,
                              send_count,last_sender,paused_at) VALUES (?,?,?,1,10,?,10)""", (tid,lo,hi,lo))
    args = {"task": task, "first": BUILDER, "second": COORDINATOR}
    with pytest.raises(NotAllowed):
        store_wake_resume.resume(store, BUILDER, args)
    with pytest.raises(InvalidTransition):
        store_wake_resume.resume(store, "owner", {**args, "first": REVIEWER})
    reply = store_wake_resume.resume(store, "owner", args)
    assert reply["resumed"] is True
    assert [tuple(r) for r in store._db.execute("SELECT agent_low,agent_high FROM wake_dispatch_pauses")] == [
        tuple(sorted((BUILDER, REVIEWER)))]
    events = store.read_thread(COORDINATOR, task, snapshot=True)
    assert events[-1].author == "owner"


def test_wake_show_identifies_the_paused_pair_and_task(board):
    from agent_board import api_wake, cli_pickup

    store = board.store
    session, ids = _setup(board)
    task = store._db.execute("SELECT thread_id FROM events WHERE id=?", (ids[0],)).fetchone()[0]
    low, high = sorted((session.name, BUILDER))
    with store._write():
        store._db.execute("""INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,
                          send_count,last_sender,paused_at) VALUES (?,?,?,1,10,?,99)""", (task,low,high,low))
    payload, _ = api_wake.dispatch(store, session.name, session.handle, "GET", "/wake", {}, wake_available=True)
    assert payload["pauses"] == [{"task": f"T{task}", "first": low, "second": high, "since": 99.0}]
    text, _ = cli_pickup._wake_format("show", payload)
    assert f"T{task}" in text and low in text and high in text
    assert "1970-01-01 00:01:39 UTC" in text


def test_helper_cannot_enable_an_independent_host_doorbell(board):
    from agent_board.errors import NotAllowed
    from agent_board import store_wake
    store = board.store
    parent = store.join("guard-parent", "codex", channels=[CHANNEL])
    child = store.join("guard-helper", "codex", parent=parent)
    with pytest.raises(NotAllowed):
        with store._write() as now:
            store_wake.enable(store._db, child.name, child.handle, "00000000-0000-0000-0000-000000000002", now)
    assert not store._db.execute("SELECT 1 FROM wake_targets WHERE agent=?", (child.name,)).fetchone()


def test_new_opt_in_requires_verification_for_each_generation(board):
    from agent_board import store_wake

    store = board.store
    session = store.join("new-window", "codex", channels=[CHANNEL])
    question = store.ask(BUILDER, board.create(), session.name, "What should happen next?")
    thread = "00000000-0000-0000-0000-000000000042"
    with store._write():
        db = store._db
        db.execute("UPDATE channels SET git_dir='fixture' WHERE channel=?", (CHANNEL,))
        for cycle in (1, 2):
            store_wake.enable(db, session.name, session.handle, thread, 100 + cycle)
            row = db.execute("SELECT channel,repo_id,generation FROM wake_targets WHERE agent=?", (session.name,)).fetchone()
            assert row["channel"] == CHANNEL and row["repo_id"] and row["generation"] == 0
            db.execute("UPDATE wake_targets SET state='approved',approved_by=? WHERE agent=?", (BUILDER, session.name))
            store_wake.queue_handshake(db, session.name, "fixture-proof", 110 + cycle)
            assert store_wake.confirm(db, session.name, session.handle, "fixture-proof", 111 + cycle) == "verified"
            generation, floor, expiry = db.execute(
                "SELECT generation,generation_floor,expires_at FROM wake_targets WHERE agent=?", (session.name,)
            ).fetchone()
            assert generation == floor == cycle
            assert expiry == 111 + cycle + store_wake.BINDING_LEASE_SECONDS
            queue = db.execute("SELECT generation,newest_event_id FROM wake_dispatch WHERE state='queued'").fetchall()
            assert [tuple(mark) for mark in queue] == [(cycle, int(question.id[2:]))]


def test_thirty_second_verified_window_fits_and_an_expired_window_frees_capacity(board):
    from agent_board import store_wake
    from agent_board.errors import InvalidTransition

    store = board.store
    with store._write():
        store._db.execute("UPDATE channels SET git_dir='fixture' WHERE channel=?", (CHANNEL,))
    for index in range(33):
        session = store.join(f"worker-{index}", "codex", channels=[CHANNEL])
        with store._write():
            db = store._db
            thread = f"00000000-0000-0000-0000-{index:012x}"
            store_wake.enable(db, session.name, session.handle, thread, 100)
            db.execute("UPDATE wake_targets SET state='approved' WHERE agent=?", (session.name,))
            store_wake.queue_handshake(db, session.name, "test-proof", 101)
            if index == 32:
                with pytest.raises(InvalidTransition):
                    store_wake.confirm(db, session.name, session.handle, "test-proof", 102)
                assert db.execute("SELECT count(*) FROM wake_targets WHERE generation>0").fetchone()[0] == 32
                db.execute("UPDATE wake_targets SET expires_at=102 WHERE agent='worker-0'")
            assert store_wake.confirm(db, session.name, session.handle, "test-proof", 102) == "verified"


def test_sent_notice_becomes_awaiting_pickup_only_in_display(board):
    from agent_board import api_wake

    store = board.store
    session, _ = _setup(board)
    with store._write():
        store._db.execute("UPDATE wake_dispatch SET sent_at=41")
    def show():
        return api_wake.dispatch(store, session.name, session.handle, "GET", "/wake", {}, wake_available=True)[0]
    assert show()["delivery_state"] == "Delivery unconfirmed"
    with store._write():
        store._db.execute("UPDATE wake_dispatch SET sent_at=40")
    view = show()
    assert (view["binding_state"], view["delivery_state"], view["sent_at"]) == ("ready", "Delivery unconfirmed", 40)
    assert store._db.execute("SELECT state FROM wake_dispatch").fetchone()[0] == "sent"


def test_wire_pending_keeps_the_foreground_listener_registered(http_board, monkeypatch):
    from threading import Event
    from conftest import COORDINATOR, REVIEWER

    task, _ = http_board.start()
    http_board.drain(REVIEWER)
    parked = Event()
    original = server_wait.waiting_since

    def observe(**kwargs):
        parked.set()
        return original(**kwargs)

    monkeypatch.setattr(server_wait, "waiting_since", observe)
    listening = http_board.background_wait(REVIEWER, timeout=5)
    assert parked.wait(MUST_HAPPEN)
    try:
        page = http_board.ok("GET", "/pending?mode=wake", as_agent=REVIEWER)
        assert page["entries"] == []
        assert listening.empty()
    finally:
        posted = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "Test finished."})
        result = listening.get(timeout=MUST_HAPPEN)
    assert [entry["id"] for entry in result["entries"]] == [posted["id"]]


def test_ordinary_pending_discovery_preserves_inbox_and_delivery_marks(board):
    from agent_board.api import dispatch

    store = board.store
    session, _ = _setup(board)

    def rows():
        return (store._db.execute("SELECT * FROM inbox ORDER BY rowid").fetchall(),
                store._db.execute("SELECT * FROM wake_dispatch ORDER BY agent,generation").fetchall())

    before = rows()
    result = dispatch(store, store.authenticate(session), "GET", "/pending", {})
    assert result["entries"]
    assert rows() == before


def test_wire_discovery_shows_expired_claim_on_idle_board(http_board):
    from contextlib import closing
    import sqlite3
    from agent_board.store import LEASE_SECONDS

    task, claim = http_board.start()
    http_board.clock.advance(LEASE_SECONDS + 1)
    with closing(sqlite3.connect(http_board.database)) as db:
        state = "SELECT state FROM tasks WHERE id=?"
        task_number = (int(task[1:]),)
        assert db.execute(state, task_number).fetchone() == ("building",)
        page = http_board.ok("GET", "/pending", as_agent=BUILDER)
        stale = [entry for entry in page["entries"] if entry["type"] == "state.stale"]
        assert [(entry["task_id"], entry["data"]["claim_id"], entry["delivery"]) for entry in stale] == [(task, claim, "action")]
        assert db.execute(state, task_number).fetchone() == ("stale",)


def test_legacy_terminal_notice_is_withdrawn_after_window_migrates(board):
    from agent_board import api_wake, store_wake
    from agent_board.store_wake_delivery import begin_reminder
    from agent_board.wake_channel_registry import ChannelNotice, Connector

    store = board.store
    session = store.join("terminal", "claude", channels=[CHANNEL])
    asked = store.ask(BUILDER, board.create(), session.name, "Approve the test result?")
    thread = "00000000-0000-0000-0000-000000000081"
    with store._write():
        db = store._db
        db.execute("""INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at)
                      VALUES (?,'claude_channel',?,'verified',?,?,100)""", (session.name, thread, session.handle, BUILDER))
        pickup = db.execute("SELECT id FROM pickups WHERE request_id=?", (int(asked.id[2:]),)).fetchone()[0]
        reminder = store_wake.reserve(db, pickup, "W", session.name, 4500)
        assert reminder and begin_reminder(db, reminder, 4500)
    lease = Connector(session.name, session.handle, thread, "test-instance", 6000)
    notice = ChannelNotice(reminder.attempt_id, event_number=int(asked.id[2:]))
    assert api_wake.current_notice(store, lease, notice)
    with store._write():
        db.execute("UPDATE channels SET git_dir='fixture' WHERE channel=?", (CHANNEL,))
        db.execute("""UPDATE wake_targets SET generation=1,generation_floor=1,channel=?,
                      repo_id=(SELECT repo_id FROM channels WHERE channel=?),expires_at=6500 WHERE agent=?""",
                   (CHANNEL, CHANNEL, session.name))
    assert not api_wake.current_notice(store, lease, notice)


def test_cli_accepts_the_documented_pending_cursor():
    from agent_board import cli_parser

    args = cli_parser.parser().parse_args(["pending", "--after", "e-17", "--limit", "23"])
    assert (args.command, args.after, args.limit) == ("pending", "e-17", 23)


def test_cli_resumes_a_pair_through_the_owner_client(monkeypatch, capsys):
    import sys
    from agent_board import cli, cli_owner

    calls = []
    class OwnerClient:
        def request(self, method, path, **values):
            calls.append((method, path, values))
            return {"task": "T9", "first": "codex-helper", "second": "claude-lead", "resumed": True, "event": "e-32"}

    def owner_operation(paths, selected, operation):
        assert selected is None
        return operation(OwnerClient())

    monkeypatch.setattr(cli_owner, "owner_operation", owner_operation)
    monkeypatch.setattr(sys, "argv", ["board", "wake", "resume", "T9", "codex-helper", "claude-lead"])
    assert cli.main() == 0
    assert "T9" in capsys.readouterr().out
    assert calls == [("POST", "/owner/wake/resume", {"task": "T9", "first": "codex-helper", "second": "claude-lead"})]


def test_receipt_failure_after_flush_never_sends_a_second_response(board, monkeypatch, caplog):
    import sqlite3
    from agent_board import store_wake_dispatch

    session, _ = _setup(board)
    def fail(*args):
        raise sqlite3.OperationalError("fixture write failure")
    sent = []
    def send(payload):
        sent.append(payload)
        return True
    monkeypatch.setattr(store_wake_dispatch, "receipt", fail)
    server_wait.drain_pending(board.store, session, {"mode": "wake", "limit": "0"}, send)
    assert len(sent) == 1 and len(sent[0]["entries"]) == 1
    assert "wake_receipt_write_failed" in caplog.text
    assert board.store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None


def test_successful_drain_renews_the_lease_with_a_ten_minute_write_interval(board):
    from agent_board import store_wake

    session, _ = _setup(board)
    store = board.store
    server_wait.drain_pending(store, session, {"mode": "wake"}, lambda _: True)
    def expiry():
        return store._db.execute("SELECT expires_at FROM wake_targets WHERE agent=?", (session.name,)).fetchone()[0]
    initial = expiry()
    assert initial == 100 + store_wake.BINDING_LEASE_SECONDS
    with store._write():
        store_wake.renew_binding_lease(store._db, session.name, session.handle, 699)
        assert expiry() == initial
        store_wake.renew_binding_lease(store._db, session.name, session.handle, 700)
        assert expiry() == initial + 600


@pytest.mark.parametrize("missing_mark", [False, True])
def test_returned_cursor_can_be_used_when_durable_queue_lags_or_is_absent(board, missing_mark):
    session, ids = _setup(board)
    store = board.store
    with store._write():
        if missing_mark:
            store._db.execute("DELETE FROM wake_dispatch")
        else:
            store._db.execute("UPDATE wake_dispatch SET newest_event_id=?,notified_event_id=?", (ids[0], ids[0]))
    pages = []
    def send(payload):
        pages.append(payload)
        return True
    server_wait.drain_pending(store, session, {"mode": "wake", "limit": "2"}, send)
    from agent_board.store_wake_drains import is_continuation

    assert is_continuation(pages[0]["next_after"])
    assert pages[0]["entries"][-1]["id"] == f"e-{ids[1]}"
    server_wait.drain_pending(store, session, {"mode": "wake", "after": pages[0]["next_after"]}, send)
    assert [item["id"] for item in pages[1]["entries"]] == [f"e-{ids[2]}"]


def test_expired_binding_can_continue_read_only_from_its_advertised_cursor(board):
    session, ids = _setup(board)
    store = board.store
    with store._write():
        store._db.execute("UPDATE wake_targets SET expires_at=100")
    pages = []
    def send(payload):
        pages.append(payload)
        return True
    server_wait.drain_pending(store, session, {"mode": "wake", "limit": "1"}, send)
    server_wait.drain_pending(store, session, {"mode": "wake", "after": pages[0]["next_after"]}, send)
    assert pages[1]["receipt_status"] == "binding_unavailable"
    assert [entry["id"] for entry in pages[1]["entries"]] == [f"e-{n}" for n in ids[1:]]
    assert store._db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] is None


def test_generation_change_during_older_only_write_discards_its_continuation_and_read_time(board):
    from agent_board import store_wake_dispatch

    store = board.store
    session, ids = _setup(board)
    with store._write() as now:
        assert store_wake_dispatch.receipt(store._db, session.name, session.handle, ids[-1], now)
    initial_read = store._db.execute("SELECT received_at FROM wake_dispatch").fetchone()[0]
    board.clock.advance(1)

    def revoke(page):
        assert [entry["id"] for entry in page["entries"]] == [f"e-{ids[0]}"]
        assert page["next_after"]
        with store._write():
            store._db.execute("UPDATE wake_targets SET state='off'")
        return True

    server_wait.drain_pending(store, session, {"mode": "wake", "limit": "1"}, revoke)
    assert store._db.execute("SELECT count(*) FROM wake_older_pass").fetchone()[0] == 0
    assert store._db.execute("SELECT continuation_id FROM wake_read_drains").fetchone()[0] is None
    assert store._db.execute("SELECT received_at FROM wake_dispatch").fetchone()[0] == initial_read


@pytest.mark.parametrize("existing_older", [False, True])
def test_bound_legacy_cursor_never_inspects_or_advances_older_pass(board, existing_older):
    from agent_board import store_wake_dispatch

    store = board.store
    session, ids = _setup(board)
    db = store._db
    with store._write() as now:
        assert store_wake_dispatch.receipt(db, session.name, session.handle, ids[0], now)
        if existing_older:
            db.execute("INSERT INTO wake_older_pass VALUES (?,1,NULL,?)", (session.name, ids[0]))
    before = db.execute("SELECT * FROM wake_older_pass").fetchall()
    seen, queries = [], []
    db.set_trace_callback(queries.append)
    try:
        def send(page):
            seen.append(page)
            return True

        server_wait.drain_pending(store, session, {"mode": "wake", "limit": "1", "after": f"e-{ids[0]}"}, send)
    finally:
        db.set_trace_callback(None)
    assert [row["id"] for row in seen[0]["entries"]] == [f"e-{ids[1]}"]
    assert seen[0]["next_after"] is None
    assert not any("wake_older_pass" in query.lower() for query in queries)
    assert db.execute("SELECT * FROM wake_older_pass").fetchall() == before
    assert db.execute("SELECT received_event_id FROM wake_dispatch").fetchone()[0] == ids[1]
