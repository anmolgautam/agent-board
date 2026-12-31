"""Approved wake routes on a disposable board with a synthetic queue."""

from contextlib import closing
import sqlite3

import pytest

from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from waits import MUST_HAPPEN

_THREAD = "11111111-2222-3333-4444-5555555589ab"
_PENDING = {"agent": BUILDER, "state": "pending", "thread": "…89ab", "handshake": None}
_APPROVAL_ROUTE = {"control_channel": CHANNEL, "approval_lead": COORDINATOR}
_UNVERIFIED = {"binding_state": "awaiting_verification", "delivery_state": None,
               "expires_at": None, "received_at": None, "sent_at": None}


def _setup(board):
    with closing(sqlite3.connect(board.database)) as db, db:
        db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES(1,?)", (CHANNEL,))


def _post(board, op, caller=BUILDER, **values):
    return board.ok("POST", f"/wake/{op}", as_agent=caller, body=values)


def _show(board):
    return board.ok("GET", "/wake", as_agent=BUILDER)


def _queue(monkeypatch, callback):
    from agent_board.pickup_runtime import PickupRuntime

    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", lambda _, reservation: callback(reservation), raising=False)


def test_show_intent_and_enable_do_not_schedule_before_approval(http_board, monkeypatch):
    queued = []
    _queue(monkeypatch, queued.append)
    assert _show(http_board) == {
        "agent": BUILDER, "wake": None, "thread": None, "handshake": None, "parent_route": None,
    }
    assert _post(http_board, "enable", codex_thread=_THREAD) == _PENDING
    assert _show(http_board) == {
        "agent": BUILDER, "wake": "pending", "thread": "…89ab", "handshake": None, "parent_route": None,
        **_UNVERIFIED,
    }
    assert not queued


@pytest.mark.parametrize("outcome", ["queued", "refused", "raised", "limited"])
def test_approval_reply_distinguishes_delivery_and_observes_commit(http_board, monkeypatch, caplog, outcome):
    _setup(http_board)
    _post(http_board, "enable", codex_thread=_THREAD)
    seen = []

    def enqueue(job):
        with closing(sqlite3.connect(http_board.database)) as db:
            seen.append(db.execute("SELECT state FROM wake_targets WHERE agent=?", (BUILDER,)).fetchone()[0])
        if outcome == "raised":
            raise sqlite3.OperationalError("private callback detail")
        if outcome == "limited":
            with closing(sqlite3.connect(http_board.database)) as db, db:
                db.execute("UPDATE wake_attempts SET state='rate_limited' WHERE id=?", (job.attempt_id,))
        return outcome == "queued"

    _queue(monkeypatch, enqueue)
    result = _post(http_board, "approve", COORDINATOR, agent=BUILDER.upper())
    assert seen == ["approved"]
    assert result == {"agent": BUILDER, "state": "approved", "handshake": "queued" if outcome == "queued" else None}
    assert _show(http_board)["wake"] == "approved"
    if outcome != "queued":
        assert _show(http_board)["handshake"] == ("rate_limited" if outcome == "limited" else "failed")
    if outcome == "raised":
        assert "wake_enqueue_failed" in caplog.text
    assert "private callback detail" not in caplog.text
    repeat = http_board.call("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})
    assert repeat.status == 403 and repeat.data == {"error": "not_allowed", "reason": "wake_not_pending"}


@pytest.mark.parametrize("age,expected", [(0, "verified"), (600, "expired")])
def test_confirmation_reports_committed_outcome(http_board, monkeypatch, age, expected):
    _setup(http_board)
    queued = []
    _queue(monkeypatch, lambda job: queued.append(job) or True)
    _post(http_board, "enable", codex_thread=_THREAD)
    _post(http_board, "approve", COORDINATOR, agent=BUILDER)
    http_board.clock.advance(age)
    result = _post(http_board, "confirm", nonce=queued[0].nonce)
    assert result == {"agent": BUILDER, "state": expected}


def test_self_and_lead_disable_have_distinct_reenable_behavior(http_board, monkeypatch):
    _setup(http_board)
    queued = []
    _queue(monkeypatch, lambda job: queued.append(job) or True)
    _post(http_board, "enable", codex_thread=_THREAD)
    _post(http_board, "approve", COORDINATOR, agent=BUILDER)
    assert _post(http_board, "confirm", nonce=queued[0].nonce)["state"] == "verified"
    assert _post(http_board, "disable") == {"agent": BUILDER, "state": "off", "approval": "kept"}
    http_board.clock.advance(301)
    result = _post(http_board, "enable", codex_thread=_THREAD)
    assert result == {**_PENDING, "state": "approved", "handshake": "queued"}
    assert _post(http_board, "disable", COORDINATOR, agent=BUILDER) == {
        "agent": BUILDER, "state": "off", "approval": "revoked"
    }
    assert _post(http_board, "enable", codex_thread=_THREAD) == {**_PENDING, **_APPROVAL_ROUTE}


def test_self_disable_before_confirmation_requires_new_approval(http_board, monkeypatch):
    _setup(http_board)
    _queue(monkeypatch, lambda _: True)
    _post(http_board, "enable", codex_thread=_THREAD)
    _post(http_board, "approve", COORDINATOR, agent=BUILDER)
    assert _post(http_board, "disable") == {"agent": BUILDER, "state": "off", "approval": "revoked"}
    assert _post(http_board, "enable", codex_thread=_THREAD) == {**_PENDING, **_APPROVAL_ROUTE}


def test_parent_route_switch_agrees_with_show(http_board):
    http_board.ok("POST", "/join", as_agent=REVIEWER, body={
        "kind": "claude", "name": "claude-helper-docs", "helper": True,
        "repo": str(http_board.repo), "git_dir": str(http_board.repo / ".git"),
    })
    off = _post(http_board, "parent-route", REVIEWER, route="off", agent="claude-helper-docs")
    assert off == {"agent": "claude-helper-docs", "parent_route": "off"}
    on = _post(http_board, "parent-route", REVIEWER, route="on", agent="claude-helper-docs")
    assert on == {"agent": "claude-helper-docs", "parent_route": "on", "parent": REVIEWER}
    assert http_board.ok("GET", "/wake?agent=claude-helper-docs", as_agent=COORDINATOR)["parent_route"] == "on"


@pytest.mark.parametrize("path,body", [
    ("/wake/enable", {}), ("/wake/enable", {"codex_thread": "sample"}),
    ("/wake/approve", {"agent": 42}), ("/wake/confirm", {"nonce": ""}),
    ("/wake/disable", {"extra": "field"}), ("/wake/parent-route", {"route": "auto"}),
])
def test_invalid_wake_request_matches_contract(http_board, path, body):
    result = http_board.call("POST", path, as_agent=BUILDER, body=body)
    assert result.status == 400 and result.data == {"error": "invalid_input"}


def test_public_read_is_unix_only_and_requires_exact_query(http_board):
    assert http_board.call("GET", "/wake", unix=False).status == 403
    assert http_board.call("GET", "/wake?extra=1", as_agent=BUILDER).status == 400
    assert http_board.call("GET", "/wake?agent=unknown", as_agent=BUILDER).status == 403


@pytest.fixture
def stepped_board(monkeypatch, request):
    from threading import Event
    ready = Event()
    from agent_board.pickup_scheduler import PickupScheduler

    schedulers = []

    def start(scheduler):
        schedulers.append(scheduler)
        ready.set()
        return True

    monkeypatch.setattr(PickupScheduler, "start", start)
    board = request.getfixturevalue("http_board")
    assert ready.wait(MUST_HAPPEN) and len(schedulers) == 1
    return board, schedulers[0]


def test_review_reminder_and_receipt_through_actual_server_runtime(stepped_board):
    board, scheduler = stepped_board
    task, claim = board.start()
    commit = board.make_commit("Change awaiting review")
    review = board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                      body={"commit": commit, "claim_id": claim})
    board.ok("POST", "/ack", as_agent=REVIEWER, body={"event_ids": [review["id"]]})
    board.clock.advance(600)
    route = "/wait?timeout=0&type=pickup.nudge"
    assert board.ok("GET", route, as_agent=REVIEWER) == {"timeout": True}
    scheduler.tick()
    nudge, = board.ok("GET", route, as_agent=REVIEWER)["entries"]
    assert nudge["cause"] == review["id"] and nudge["data"]["stage"] == 1
    board.ok("POST", "/ack", as_agent=REVIEWER, body={"event_ids": [nudge["id"]]})
    receipt = board.ok("POST", f'/events/{review["id"]}/pickup', as_agent=REVIEWER, body={"commit": commit})
    assert receipt["request"]["id"] == review["id"]
    seen, = board.ok("GET", "/wait?timeout=0&type=pickup", as_agent=BUILDER)["entries"]
    assert seen["id"] == receipt["receipt"]["id"]
    board.clock.advance(7200)
    scheduler.tick()
    assert board.ok("GET", route, as_agent=REVIEWER) == {"timeout": True}


def test_legacy_verified_assignment_wakes_at_deadline_and_pickup_stops_retry(monkeypatch, request):
    from queue import Queue

    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.wake_codex import WakeJob, WakeResult

    deliveries = Queue()

    def runner(job, *, timeout):
        deliveries.put(job)
        return WakeResult("sent", "zero", 0.0)

    def runtime(store, paths, notify_waiters):
        return PickupRuntime(store, paths, notify_waiters, runner=runner, version_probe=lambda *_: "supported")

    monkeypatch.setattr("agent_board.server._make_runtime", runtime)
    board, scheduler = request.getfixturevalue("stepped_board")
    _setup(board)
    # A verified pre-v15 target keeps legacy delivery until explicitly reverified.
    with closing(sqlite3.connect(board.database)) as db, db:
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at)
               SELECT name,'codex_queue',?,'verified',handle,?,? FROM sessions
               WHERE name=? AND ended_at IS NULL""", (_THREAD, COORDINATOR, board.clock.now(), BUILDER),
        )
        assert db.execute("SELECT generation,repo_id FROM wake_targets WHERE agent=?", (BUILDER,)).fetchone() == (0, None)
    board.clock.advance(301)
    assignment = board.create()
    event_id = assignment["id"]
    board.ack(BUILDER, event_id)

    def attempts():
        with closing(sqlite3.connect(board.database)) as db:
            return db.execute(
                "SELECT a.stage FROM pickups p JOIN wake_attempts a ON a.pickup_id=p.id "
                "WHERE p.request_id=? ORDER BY a.id", (int(event_id[2:]),),
            ).fetchall()

    board.clock.advance(119)
    scheduler.tick()
    assert attempts() == []
    board.clock.advance(1)
    scheduler.tick()
    assert attempts() == [("W",)]
    job = deliveries.get(timeout=MUST_HAPPEN)
    assert isinstance(job, WakeJob)
    assert job.thread_id == _THREAD and f"e-{job.event_number}" == event_id
    receipt = board.ok("POST", f"/events/{event_id}/pickup", as_agent=BUILDER, body={})
    assert receipt["request"]["id"] == event_id
    board.clock.advance(480)
    scheduler.tick()
    assert attempts() == [("W",)]


@pytest.mark.parametrize("kind,reason", [("claude", "wake_other_tool"), ("codex", "helper_uses_parent")])
def test_enable_for_routed_helper_preserves_route_and_checks_kind_first(http_board, kind, reason):
    from agent_board import store_wake
    from agent_board.errors import NotAllowed
    from agent_board.store import Store

    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        parent = store.join("review-parent", kind, channels=[CHANNEL], team="claude")
        helper = store.join("review-helper", kind, parent=parent)
    http_board.tokens[helper.name] = f"{helper.name}@{helper.handle}.{helper.secret}"
    _post(http_board, "parent-route", helper.name, route="on")
    result = http_board.call("POST", "/wake/enable", as_agent=helper.name, body={"codex_thread": _THREAD})
    assert (result.status, result.data) == (403, {"error": "not_allowed", "reason": reason})
    view = http_board.ok("GET", "/wake", as_agent=helper.name)
    assert (view["parent_route"], view["thread"]) == ("on", None)
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        with pytest.raises(NotAllowed) as rejected, store._write() as now:
            store_wake.enable(store._db, helper.name, helper.handle, _THREAD, now)
        assert rejected.value.details.get("reason") == reason
        assert store._db.execute("SELECT method,generation FROM wake_targets WHERE agent=?", (helper.name,)).fetchone()[:] == ("parent", 0)


def test_unavailable_runtime_preserves_approved_binding_and_history(http_board):
    _setup(http_board)
    assert _show(http_board)["wake"] is None
    _post(http_board, "enable", codex_thread=_THREAD)
    assert _show(http_board)["wake"] == "pending"
    result = _post(http_board, "approve", COORDINATOR, agent=BUILDER)
    assert result == {"agent": BUILDER, "state": "approved", "handshake": None}
    assert _show(http_board) == {
        "agent": BUILDER, "wake": "unavailable", "thread": "…89ab",
        "handshake": "unavailable", "parent_route": None, "unavailable_reason": "codex_not_set_up", **_UNVERIFIED,
    }
    _post(http_board, "disable")
    assert _show(http_board)["wake"] == "off"


def test_verified_binding_reports_runtime_availability_without_mutation(http_board, monkeypatch):
    from agent_board.pickup_runtime import PickupRuntime

    _setup(http_board)
    queued = []
    _queue(monkeypatch, lambda job: queued.append(job) or True)
    _post(http_board, "enable", codex_thread=_THREAD)
    _post(http_board, "approve", COORDINATOR, agent=BUILDER)
    _post(http_board, "confirm", nonce=queued[0].nonce)
    verified = _show(http_board)
    assert verified["wake"] == "verified"
    with monkeypatch.context() as unavailable:
        unavailable.setattr(PickupRuntime, "wake_available", property(lambda _: False))
        assert _show(http_board) == {**verified, "wake": "unavailable", "unavailable_reason": "codex_not_set_up"}
    assert _show(http_board) == verified


def test_handshake_completion_propagates_unexpected_callback_errors(tmp_path):
    from agent_board.api_wake import complete
    from agent_board.store import Store
    from agent_board.store_wake_delivery import HandshakeReservation

    def unexpected(_):
        raise TypeError("unexpected callback error")

    job = HandshakeReservation(1, BUILDER, "synthetic")
    with closing(Store(tmp_path / "board.db")) as store:
        with pytest.raises(TypeError, match="unexpected callback error"):
            complete(store, ({"handshake": None}, job), unexpected)


def test_terminal_registration_and_count_notice_receipt_on_migrated_binding(stepped_board, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from agent_board import store_wake_dispatch
    from agent_board.wake_channel_registry import ChannelRegistry
    from agent_board.wake_claude import _doorbell

    http_board, scheduler = stepped_board
    _setup(http_board)
    registered, accepted = Event(), Event()
    real = ChannelRegistry.register
    finish = store_wake_dispatch.finish

    def observe(self, *args, **kwargs):
        lease = real(self, *args, **kwargs)
        registered.set()
        return lease

    def observe_finish(db, attempt, outcome, now):
        settled = finish(db, attempt, outcome, now)
        if settled and outcome == "sent":
            accepted.set()
        return settled

    monkeypatch.setattr(ChannelRegistry, "register", observe)
    monkeypatch.setattr(store_wake_dispatch, "finish", observe_finish)
    fields = {"binding": _THREAD, "instance": "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"}
    def show():
        return http_board.ok("GET", "/wake", as_agent=REVIEWER)

    assert show()["unavailable_reason"] == "terminal_channel_required"
    assert http_board.call("POST", "/wake/enable", as_agent=REVIEWER, body={"claude_channel": _THREAD}).status == 409
    assert http_board.call("POST", "/wake/channel/next", as_agent=BUILDER, body=fields).status == 403
    with ThreadPoolExecutor(1) as workers:
        reader = workers.submit(_post, http_board, "channel/next", REVIEWER, **fields)
        assert registered.wait(MUST_HAPPEN)
        enabled = _post(http_board, "enable", REVIEWER, claude_channel=_THREAD)
        assert enabled == {
            "agent": REVIEWER, "state": "pending", "thread": None, "method": "claude_channel",
            "handshake": None, **_APPROVAL_ROUTE,
        }
        assert http_board.call("POST", "/wake/channel/next", as_agent=COORDINATOR, body=fields).status == 409
        assert _post(http_board, "approve", COORDINATOR, agent=REVIEWER)["handshake"] == "queued"
        notification = reader.result(4)["notification"]
    assert set(notification) == {"confirm"}
    assert _post(http_board, "confirm", REVIEWER, nonce=notification["confirm"])["state"] == "verified"
    assert show()["wake"] == "verified"
    assert show()["binding_state"] == "ready"
    assert show()["thread"] is None
    http_board.clock.advance(301)
    assignment = http_board.ok("POST", "/tasks", as_agent=COORDINATOR,
                               body={**http_board.task_body(), "builder": REVIEWER, "reviewer": BUILDER,
                                     "brief": "private task text must stay on the board"})
    request_id = assignment["id"]
    with ThreadPoolExecutor(1) as workers:
        registered.clear()
        reader = workers.submit(_post, http_board, "channel/next", REVIEWER, **fields)
        assert registered.wait(MUST_HAPPEN)
        http_board.clock.advance(store_wake_dispatch.COALESCE_SECONDS)
        notice = reader.result(4)
    assert notice == {"notification": {"count": 1}}
    assert _doorbell(notice, "fixture-agent@fixture-window") == "[Agent Board] 1 items waiting."
    assert accepted.wait(MUST_HAPPEN)
    assert show()["delivery_state"] == "sent (pickup unconfirmed)"
    assert show()["received_at"] is None

    http_board.ok("GET", "/pending", as_agent=REVIEWER)
    assert show()["received_at"] is None
    page = http_board.ok("GET", "/pending?mode=wake", as_agent=REVIEWER)
    assert [entry["id"] for entry in page["entries"]] == [request_id]
    assert show()["delivery_state"] == "received"
    assert show()["received_at"] == http_board.clock.now()

    pickup = http_board.ok("POST", f"/events/{request_id}/pickup", as_agent=REVIEWER, body={})
    assert pickup["request"]["id"] == request_id
    assert http_board.ok("POST", f"/events/{request_id}/pickup", as_agent=REVIEWER, body={})["receipt"]["id"] == pickup["receipt"]["id"]
    http_board.clock.advance(480)
    scheduler.tick()
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT generation,state,notified_event_id,received_event_id FROM wake_dispatch WHERE agent=?",
                          (REVIEWER,)).fetchall() == [(1, "idle", int(request_id[2:]), int(request_id[2:]))]
        assert db.execute("SELECT stage FROM wake_attempts WHERE agent=? ORDER BY id", (REVIEWER,)).fetchall() == [("H",)]


def test_terminal_polls_share_wait_budget_and_release_it_on_completion(monkeypatch, request):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event
    from uuid import uuid4
    from agent_board import server
    from agent_board.wake_channel_registry import ChannelRegistry
    from conftest import OBSERVER

    monkeypatch.setenv("BOARD_MAX_WAITERS", "3")
    monkeypatch.setenv("BOARD_MAX_REQUESTS", "4")
    board = request.getfixturevalue("http_board")
    released = Event()
    release = server._BoundedThreads._release_request

    def signal_release(self):
        release(self)
        released.set()

    monkeypatch.setattr(server._BoundedThreads, "_release_request", signal_release)
    ready = Barrier(4)
    finish = Event()
    receive = ChannelRegistry.receive

    def paused(self, connector, **kwargs):
        if not finish.is_set():
            ready.wait(MUST_HAPPEN)
            finish.wait(MUST_HAPPEN)
        return receive(self, connector, timeout=0, **kwargs)

    monkeypatch.setattr(ChannelRegistry, "receive", paused)
    fields = {"binding": str(uuid4()), "instance": str(uuid4())}
    with ThreadPoolExecutor(3) as workers:
        polls = [workers.submit(_post, board, "channel/next", name, binding=str(uuid4()), instance=str(uuid4()))
                 for name in (COORDINATOR, REVIEWER, OBSERVER)]
        try:
            ready.wait(MUST_HAPPEN)
            released.clear()
            refused = board.call("POST", "/wake/channel/next", as_agent=REVIEWER, body=fields)
            assert refused.data["error"] == "too_many_waiters"
            assert released.wait(MUST_HAPPEN)
            released.clear()
            wait = board.call("GET", "/wait?timeout=1", as_agent=BUILDER)
            assert wait.data["error"] == "too_many_waiters"
            assert released.wait(MUST_HAPPEN)
            released.clear()
            assert board.call("GET", "/wake", as_agent=REVIEWER).status == 200
            assert released.wait(MUST_HAPPEN)
            assert board.login().status in (200, 303)
        finally:
            finish.set()
        assert all(poll.result(3) == {"notification": None} for poll in polls)
    assert board.call("GET", "/wait?timeout=0", as_agent=BUILDER).status == 200


def test_disconnected_terminal_poll_releases_wait_permit_with_short_pool_full(monkeypatch, request):
    from concurrent.futures import ThreadPoolExecutor
    import json
    from threading import Event, current_thread

    from agent_board import server
    from agent_board.client import UnixConnection
    from agent_board.paths import Paths
    from agent_board.wake_channel_registry import ChannelRegistry

    monkeypatch.setenv("BOARD_MAX_WAITERS", "1")
    monkeypatch.setenv("BOARD_MAX_REQUESTS", "1")
    board = request.getfixturevalue("http_board")
    parked, released, short_reply_started, finish_short_reply = Event(), Event(), Event(), Event()
    receive, send, release = ChannelRegistry.receive, server._Handler._send, server._BoundedThreads._release_request
    poll_thread = None

    def observe(self, connector, **kwargs):
        nonlocal poll_thread
        poll_thread = current_thread()
        parked.set()
        return receive(self, connector, timeout=4, **kwargs)

    def hold_short_reply(handler, status, payload=None, **headers):
        if handler.path == "/whoami":
            short_reply_started.set()
            assert finish_short_reply.wait(MUST_HAPPEN)
        return send(handler, status, payload, **headers)

    def observe_release(self):
        release(self)
        if current_thread() is poll_thread:
            released.set()

    monkeypatch.setattr(ChannelRegistry, "receive", observe)
    monkeypatch.setattr(server._Handler, "_send", hold_short_reply)
    monkeypatch.setattr(server._BoundedThreads, "_release_request", observe_release)
    fields = {"binding": _THREAD, "instance": "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"}
    headers = {"Authorization": "Bearer " + board.tokens[REVIEWER], "Content-Type": "application/json"}
    with ThreadPoolExecutor(1) as executor, closing(UnixConnection(Paths().socket, timeout=5)) as client:
        try:
            client.request("POST", "/wake/channel/next", body=json.dumps(fields), headers=headers)
            assert parked.wait(MUST_HAPPEN)
            short = executor.submit(board.call, "GET", "/whoami", as_agent=COORDINATOR)
            assert short_reply_started.wait(MUST_HAPPEN)
            client.close()
            assert released.wait(2), "the disconnected poll did not exit while the short request was held"
        finally:
            finish_short_reply.set()
        assert short.result(timeout=2).status == 200
    reply = board.call("GET", "/wait/stream?timeout=0", as_agent=BUILDER)
    assert reply.status == 200, "the disconnected terminal poll leaked the only wait permit"


def test_persisted_claude_holder_refused_after_volatile_registry_is_empty(http_board, monkeypatch):
    from agent_board.store import Store
    from agent_board.wake_channel_registry import ChannelRegistry

    with closing(Store(http_board.database)) as store, store._write():
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at)
               SELECT ?, 'claude_channel', ?, 'verified', handle, ?, 100
               FROM sessions WHERE name=? AND ended_at IS NULL""", (REVIEWER, _THREAD, COORDINATOR, REVIEWER),
        )
    # If the persistent owner check is removed, a different Claude identity would get a successful empty poll.
    monkeypatch.setattr(ChannelRegistry, "receive", lambda *args, **kwargs: None)
    result = http_board.call("POST", "/wake/channel/next", as_agent=COORDINATOR,
                             body={"binding": _THREAD, "instance": "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"})
    assert (result.status, result.data) == (409, {"error": "invalid_transition", "reason": "chat_in_use"})


@pytest.mark.parametrize("scenario", ["settled", "validation_error", "failed_write", "broken_pipe"])
def test_last_connector_check_and_slot_release_on_response_paths(tmp_path, monkeypatch, scenario):
    from hashlib import sha256
    from threading import Condition
    from types import SimpleNamespace
    from agent_board import api_wake, server_wait, store_wake_budget
    from agent_board.clock import FakeClock
    from agent_board.store import Store
    from agent_board.wake_channel_registry import ChannelNotice, ChannelRegistry, Offer

    registry = ChannelRegistry()
    fields = {"binding": _THREAD, "instance": "bbbbbbbb-cccc-4ddd-8eee-eeeeeeeeeeee"}
    nonce = "w-0123456789abcdef"
    with closing(Store(tmp_path / "checks.sqlite", clock=FakeClock(100))) as store:
        lead = store.join("lead-worker", "claude", channels=["board"])
        worker = store.join("worker", "claude", channels=["board"])
        with store._write():
            store._db.execute(
                """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,nonce_hash,nonce_until,set_at)
                   VALUES (?,'claude_channel',?,'approved',?,?,?,200,100)""",
                (worker.name, _THREAD, worker.handle, lead.name, sha256(nonce.encode()).hexdigest()),
            )
            attempt = store._db.execute(
                "INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,100,?)",
                (worker.name, "cancelled" if scenario == "settled" else "dispatching"),
            ).lastrowid
            if scenario != "settled":
                assert store_wake_budget.acquire(store._db, worker.name, "legacy_attempt_id", attempt, 100)
        service = SimpleNamespace(store=store, pickup_runtime=SimpleNamespace(channels=registry),
                                  _changed=Condition(), _channel_waits=0, _waits={}, _max_waiters=1, _closing=False,
                                  _admit_wait=lambda actor: None, _park_connection=lambda: None, _finish_wait=lambda: None)
        offer = Offer(ChannelNotice(attempt, nonce=nonce), taken=True)
        monkeypatch.setattr(registry, "receive", lambda *args, **kwargs: offer)
        replies = []

        def write(payload):
            assert service._channel_waits == 1
            replies.append(payload)
            if scenario == "broken_pipe":
                raise BrokenPipeError
            return scenario != "failed_write"

        def fail_check(*args):
            raise sqlite3.OperationalError("injected read failure")

        if scenario == "validation_error":
            monkeypatch.setattr(api_wake, "current_notice", fail_check)
        if scenario in ("validation_error", "broken_pipe"):
            with pytest.raises(sqlite3.OperationalError if scenario == "validation_error" else BrokenPipeError):
                server_wait.channel_poll(service, worker, fields, write, disconnected=lambda: False)
        else:
            server_wait.channel_poll(service, worker, fields, write, disconnected=lambda: False)
        assert service._channel_waits == 0
        if scenario == "settled":
            assert replies == [{"notification": None}]
        if scenario == "validation_error":
            assert not replies
        assert offer.outcome == ("ambiguous" if scenario in ("failed_write", "broken_pipe") else "cancelled")
