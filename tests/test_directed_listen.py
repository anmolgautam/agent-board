"""Direct work reaches one listener while peer traffic remains unread."""

from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from threading import Event
from time import perf_counter

from agent_board import api, cli_wait, store_directed
from agent_board.server_wait import StreamPage
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import cli  # noqa: F401
from test_listen import board_wait  # noqa: F401
from test_wait import _until, waits  # noqa: F401
from waits import MUST_HAPPEN

CHANNEL = "#ctx-fix"


def directed(waits, actor=COORDINATOR, **kwargs):
    return waits.page(actor, mode="directed", **kwargs)


def test_cli_routes_directed_listen_only(board_wait):
    status, _, calls, _ = board_wait(["listen", "--directed", "--timeout", "0"], [{"timeout": True}])
    assert status == 1 and calls[0]["mode"] == "directed" and calls[0]["show_once"]
    assert api.wait_options({"mode": "directed", "timeout": 0}) == ("directed", 0)


def test_directed_skips_chatter_and_roster_preserving_raw_and_plain(waits):
    task = waits.task()
    s = waits.store
    s.ack_all(COORDINATOR)
    chatter = s.post(BUILDER, task, "A note for @" + REVIEWER)
    assert directed(waits) == {"timeout": True, "backlog": 0}
    assert chatter in s.inbox(COORDINATOR)
    stream = StreamPage(0, 50).read(s, waits.sessions[COORDINATOR])
    assert any(row["id"] == chatter.id for row in stream["entries"])
    assert ("info", chatter.id) in waits.page(COORDINATOR)
    assert chatter not in s.inbox(COORDINATOR)


def test_only_persisted_mentions_or_a_reply_to_my_ask_wake(waits):
    task = waits.task()
    s = waits.store
    legacy = s.post(BUILDER, task, "@lead")
    with s._write():
        s._db.execute("UPDATE events SET data=json_remove(data,'$.mentions') WHERE id=?", (int(legacy.id[2:]),))
    other = s.ask(BUILDER, task, REVIEWER, "For my peer")
    s.answer(REVIEWER, other.data["question_id"], "Peer response")
    s.post(BUILDER, task, "@everyone @team:unknown")
    name = s.post(BUILDER, task, "@" + COORDINATOR)
    role = s.post(REVIEWER, task, "@lead")
    q = s.ask(COORDINATOR, task, REVIEWER, "Need your result")
    a = s.answer(REVIEWER, q.data["question_id"], "Here")
    assert directed(waits) == [("action", e.id) for e in (name, role, a)]
    s.ack(COORDINATOR, [a.id, name.id, role.id])
    assert directed(waits) == {"timeout": True, "backlog": 0}


def test_directed_duties_change_with_the_work(waits):
    s = waits.store
    task = waits.task()
    created = next(e for e in s.inbox(BUILDER) if e.type == "task.create")
    assert directed(waits, BUILDER) == [("action", created.id)]
    claim = waits.claim(task)
    req = s.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    assert directed(waits, REVIEWER) == [("action", req.id)]
    s.pickup(REVIEWER, req.id, commit="abcdef0" + "0" * 33)
    assert directed(waits, REVIEWER) == [("action", req.id)]
    v = s.verdict(REVIEWER, task, "abcdef0" + "0" * 33, "pass", "OK", cause=req.id)
    assert directed(waits, BUILDER) == [("action", v.id)]
    assert directed(waits, REVIEWER) == {"timeout": True, "backlog": 0}


def test_park_arrival_failed_write_and_reconnect(waits):
    task = waits.task()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(directed, waits, timeout=4)
        _until(lambda: waits.service._waits.get(COORDINATOR) is not None)
        waits.store.post(BUILDER, task, "@" + REVIEWER)
        waits.service.notify_waiters()
        ask = waits.store.ask(BUILDER, task, "@lead", "Your decision?")
        waits.service.notify_waiters()
        assert pending.result(timeout=2) == [("action", ask.id)]
    assert directed(waits, written=True) == [("action", ask.id)]
    assert directed(waits, written=True) == {"timeout": True, "backlog": 1}
    waits.store.answer(COORDINATOR, ask.data["question_id"], "Done")
    assert directed(waits) == {"timeout": True, "backlog": 0}


def test_six_helpers_and_eight_direct_questions(waits, monkeypatch):
    s = waits.store
    task = waits.task()
    helpers = [s.join(f"peer-{n}", "claude", parent=waits.sessions[COORDINATOR]).name for n in range(6)]
    s.ack_all(COORDINATOR)
    checked = Event()
    checks = []
    read_page = store_directed.read

    def observed(*args, **kwargs):
        start = perf_counter()
        result = read_page(*args, **kwargs)
        checks.append(perf_counter() - start)
        checked.set()
        return result

    monkeypatch.setattr(store_directed, "read", observed)
    with ThreadPoolExecutor(1) as pool:
        parked = pool.submit(directed, waits, timeout=20, written=True)
        assert checked.wait(MUST_HAPPEN)
        for n in range(300):
            event = s.post(helpers[n % 6], task, "@" + helpers[(n + 1) % 6])
            assert COORDINATOR in event.recipients
            checked.clear()
            waits.service.notify_waiters()
            assert checked.wait(MUST_HAPPEN) and not parked.done()
        ask = s.ask(helpers[0], task, "@lead", "Confirm result")
        waits.service.notify_waiters()
        assert parked.result(timeout=3) == [("action", ask.id)]
    assert len(checks) >= 302
    print(f"Parked waiter: {len(checks)} checks, total {sum(checks):.3f}s; max {max(checks):.3f}s")
    for n in range(8):
        if n:
            ask = s.ask(helpers[n % 6], task, "@lead", "Confirm result")
            assert directed(waits, written=True) == [("action", ask.id)]
        assert directed(waits, written=True) == {"timeout": True, "backlog": 1}
        s.answer(COORDINATOR, ask.data["question_id"], "Confirmed")
    assert s._db.execute(
        "SELECT count(*) FROM inbox i JOIN events e ON e.id=i.event_id "
        "WHERE i.agent=? AND i.acked_at IS NULL AND e.type='post' AND e.thread_id=?",
        (COORDINATOR, int(task[1:])),
    ).fetchone()[0] == 300


@pytest.mark.parametrize("backlog", [0, 10000])
def test_unread_posts_cannot_bury_one_duty(waits, backlog, monkeypatch):
    s = waits.store
    task = waits.task()
    task_id = int(task[1:])
    s.ack_all(COORDINATOR)
    # Bulk seed regular task posts and their inbox deliveries in one fixture transaction.
    with s._write() as now:
        s._db.execute("""
            WITH RECURSIVE n(i) AS (SELECT 1 WHERE ?>0 UNION ALL SELECT i+1 FROM n WHERE i<?)
            INSERT INTO events(thread_id,type,author,created_at,state,data)
            SELECT ?, 'post', ?, ?, 'ready', ? FROM n
        """, (backlog, backlog, task_id, BUILDER, now, json.dumps({"text": "peer note", "mentions": [REVIEWER]})))
        s._db.execute("INSERT INTO inbox(agent,event_id) SELECT ?,id FROM events WHERE thread_id=? AND type='post'",
                      (COORDINATOR, task_id))
    ask = s.ask(REVIEWER, task, "@lead", "One direct ask")
    statements = []
    open_reader = store_directed.open_read_connection

    def traced(path):
        db = open_reader(path)
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(store_directed, "open_read_connection", traced)
    s._db.set_trace_callback(statements.append)
    try:
        assert directed(waits, written=True) == [("action", ask.id)]
    finally:
        s._db.set_trace_callback(None)
    assert len(statements) <= 32
    count = s._db.execute("""
        SELECT count(*) FROM inbox i JOIN events e ON e.id=i.event_id
        WHERE i.agent=? AND i.acked_at IS NULL AND e.type='post' AND e.thread_id=?
    """, (COORDINATOR, task_id)).fetchone()[0]
    assert count == backlog
    print(f"{backlog} peer posts: {len(statements)} traced SQL statements")


def test_parent_dispatches_copies_and_receives_only_its_child_escalation(waits):
    from agent_board.store_wake_controls import parent_route

    s = waits.store
    task = waits.task()
    child = s.join("my-helper", "claude", parent=waits.sessions[COORDINATOR])
    other = s.join("other-helper", "claude", parent=waits.sessions[REVIEWER])
    with s._write() as now:
        parent_route(s._db, COORDINATOR, child.name, "on", now)
    own = s.ask(BUILDER, task, child.name, "Handle this")
    peer = s.ask(BUILDER, task, other.name, "Another request")
    result = waits.service.wait(waits.sessions[COORDINATOR], 0, mode="directed", show_once=True)
    assert [e["id"] for e in result["entries"]] == [own.id]
    assert result["routed"] == {own.id: [child.name]}
    rendered, _ = cli_wait.render(result, directed=True)
    assert "dispatch" in rendered and "board answer" not in rendered
    s.ack(COORDINATOR, [own.id])
    with s._write() as now:
        nudges = [s._write_event(int(task[1:]), "pickup.nudge", None, "ready", now,
                                 {"target": helper.name, "request": question.id, "stage": 2},
                                 {COORDINATOR}, cause=int(question.id[2:]))
                  for helper, question in ((child, own), (other, peer))]
    assert directed(waits) == [("action", nudges[0].id)]
    assert nudges[1] in s.inbox(COORDINATOR)
    with s._write():
        s._db.execute("DELETE FROM team_members WHERE agent=? AND channel=?", (child.name, CHANNEL))
    assert directed(waits) == {"timeout": True, "backlog": 0}


def test_document_review_owner_answer_and_stale_claim(waits):
    from agent_board import store_docs

    s = waits.store
    task = waits.task()
    claim = waits.claim(task)
    doc = store_docs.create(s, BUILDER, CHANNEL, "Design", "V1", "First").data["doc_id"]
    review = store_docs.request_review(s, BUILDER, doc, 1, REVIEWER)
    assert directed(waits, REVIEWER) == [("action", review.id)]
    cause = s.post(BUILDER, task, "Need guidance")
    decision = s.decision_ask(COORDINATOR, task, "Which?", "overall", ["overall", "local"], cause=cause.id, claim_id=claim.id)
    answer = s.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    assert directed(waits, BUILDER) == [("action", answer.id)]
    s.post(BUILDER, task, "Acted", cause=answer.id)
    waits.clock.advance(600)
    result = waits.service.wait(waits.sessions[BUILDER], 0, mode="directed", show_once=True)
    assert [e["type"] for e in result["entries"]] == ["state.stale"]


def test_ungranted_channel_never_shows_a_direct_notice(waits):
    task = waits.task()
    s = waits.store
    s.post(BUILDER, task, "@lead")
    s.ask(BUILDER, task, "@lead", "Need input")
    with s._write():
        s._db.execute("DELETE FROM team_members WHERE agent=? AND channel=?", (COORDINATOR, CHANNEL))
    assert directed(waits) == {"timeout": True, "backlog": 0}


def test_post_and_notify_can_finish_during_directed_sql_scan(waits, monkeypatch):
    from agent_board import server, store_actions

    # A timer-based retry must be too late to satisfy the delivery assertion.
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 10.0)

    task = waits.task()
    started, release = Event(), Event()
    original = store_actions._actions

    def pause_once(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(MUST_HAPPEN)
        return original(*args, **kwargs)

    def post():
        ask = waits.store.ask(BUILDER, task, "@lead", "Arrived during a scan")
        waits.service.notify_waiters()
        return ask

    monkeypatch.setattr(store_actions, "_actions", pause_once)
    with ThreadPoolExecutor(2) as pool:
        listener = pool.submit(directed, waits, timeout=6, written=True)
        assert started.wait(MUST_HAPPEN)
        try:
            ask = pool.submit(post).result(timeout=2)
        finally:
            release.set()
        assert listener.result(timeout=3) == [("action", ask.id)]
    assert directed(waits, written=True) == {"timeout": True, "backlog": 1}


def test_post_just_before_reader_opens(waits, monkeypatch):
    task = waits.task()
    entered, release = Event(), Event()
    open_reader = store_directed.open_read_connection

    def pause(path):
        if not entered.is_set():
            entered.set()
            assert release.wait(MUST_HAPPEN)
        return open_reader(path)

    monkeypatch.setattr(store_directed, "open_read_connection", pause)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(directed, waits, timeout=4, written=True)
        assert entered.wait(MUST_HAPPEN)
        try:
            ask = waits.store.ask(BUILDER, task, "@lead", "Before open")
            waits.service.notify_waiters()
        finally:
            release.set()
        assert pending.result(timeout=3) == [("action", ask.id)]
    assert directed(waits, written=True) == {"timeout": True, "backlog": 1}


def test_twenty_parked_waiters_hold_no_read_connections(waits, monkeypatch):
    import sqlite3
    from threading import Lock

    peers = [waits.store.join(f"worker-{i}", "codex", channels=[CHANNEL]) for i in range(20)]
    connections = []
    lock = Lock()
    open_reader = store_directed.open_read_connection

    def track(path):
        db = open_reader(path)
        with lock:
            connections.append(db)
        return db

    monkeypatch.setattr(store_directed, "open_read_connection", track)
    with ThreadPoolExecutor(len(peers)) as pool:
        pending = [pool.submit(waits.service.wait, peer, 5, mode="directed", show_once=True) for peer in peers]

        def all_parked():
            with waits.service._changed:
                return all((ticket := waits.service._waits.get(peer.name)) and ticket.blocked_since is not None for peer in peers)

        _until(all_parked)
        with lock:
            assert len(connections) >= 20
            for db in connections:
                with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                    _ = db.in_transaction
        task = waits.task()
        for peer in peers:
            waits.store.ask(BUILDER, task, peer.name, "Done?")
        waits.service.notify_waiters()
        assert all(len(f.result(timeout=3)["entries"]) == 1 for f in pending)


def test_chatter_during_scan_cannot_hide_ready_question(waits, monkeypatch):
    task = waits.task()
    ask = waits.store.ask(BUILDER, task, "@lead", "Your turn")
    read = store_directed.read

    def active_room(*args, **kwargs):
        page = read(*args, **kwargs)
        waits.store.post(REVIEWER, task, "@" + BUILDER)
        waits.service.notify_waiters()
        return page

    monkeypatch.setattr(store_directed, "read", active_room)
    assert directed(waits, written=True) == [("action", ask.id)]


def test_membership_lost_during_snapshot_hides_selected_work(waits, monkeypatch):
    task = waits.task()
    waits.store.ask(BUILDER, task, REVIEWER, "Your turn")
    read = store_directed.read

    def revoke(*args, **kwargs):
        page = read(*args, **kwargs)
        with waits.store._write():
            waits.store._db.execute("DELETE FROM team_members WHERE agent=? AND channel=?", (REVIEWER, CHANNEL))
        waits.service.notify_waiters()
        return page

    monkeypatch.setattr(store_directed, "read", revoke)
    assert directed(waits, REVIEWER).get("timeout") is True

def test_cli_and_unix_server_keep_ambient_posts_for_raw_wait(cli, http_board):
    from test_wait_actions_cli import populate

    _, peer, mention = populate(http_board)
    args = ("listen", "--directed", "--timeout", "0")
    lines = cli.ok(REVIEWER, *args).splitlines()
    assert lines[0].startswith(f"{mention} action ") and all(peer not in row for row in lines)
    second = cli.call(REVIEWER, *args)
    assert second.returncode == 1 and "wait --for-me" in second.stdout
    assert peer in cli.ok(REVIEWER, "wait", "--for-me", "--timeout", "0")
