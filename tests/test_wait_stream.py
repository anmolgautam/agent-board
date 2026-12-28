from contextlib import closing
import json
from typing import Any

import pytest

from agent_board.server_wait import StreamPage
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board  # noqa: F401
from waits import MUST_HAPPEN


def page(board, actor, after=None, size=16):
    path = f"/wait/stream?timeout=0&limit={size}"
    if after is not None:
        path += f"&after={after}"
    return board.ok("GET", path, as_agent=actor)


def test_start_at_tail_then_seek_durable_deliveries_including_late_handover(http_board):
    board = http_board
    task = board.create()["task_id"]
    route = f"/tasks/{task}/post"
    old = board.ok("POST", route, as_agent=COORDINATOR, body={"text": "before subscription"})
    initial = page(board, OBSERVER)
    assert initial["entries"] == []
    new = board.ok("POST", route, as_agent=COORDINATOR, body={"text": f"@{OBSERVER} first"})
    board.ack(OBSERVER, new["id"])
    # An old question or verdict can acquire a new recipient through role handover.
    with closing(Store(board.database)) as store, store._write():
        store._db.execute("INSERT INTO inbox(agent,event_id,handover) VALUES(?,?,1)", (OBSERVER, int(old["id"][2:])))

    first = page(board, OBSERVER, initial["cursor"], 1)
    assert [e["id"] for e in first["entries"]] == [new["id"]]
    assert first["entries"][0]["data"] == new["data"]
    assert page(board, OBSERVER, initial["cursor"], 1) == first
    second = page(board, OBSERVER, first["cursor"], 1)
    assert [e["id"] for e in second["entries"]] == [old["id"]]
    assert second["cursor"] > first["cursor"]
    assert page(board, OBSERVER, second["cursor"]) == {"timeout": True}
    assert board.ack(OBSERVER, old["id"]) == 1


def test_read_visibility_overrides_stale_inbox_address(http_board):
    board = http_board
    task = board.create()["task_id"]
    secret = "private-thread-sentinel"
    event = board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": secret})
    with closing(Store(board.database)) as store, store._write():
        store._db.execute("DELETE FROM team_members WHERE agent=?", (REVIEWER,))
    assert board.call("GET", f"/tasks/{task}/thread", as_agent=REVIEWER).status == 403
    assert secret in json.dumps(page(board, BUILDER, 0))
    denied = page(board, REVIEWER, 0)
    assert secret not in json.dumps(denied)
    assert event["id"] not in json.dumps(denied)


@pytest.mark.parametrize("query", [
    "after=-1", "after=9223372036854775808", "after=NaN", "limit=0", "limit=51",
    "limit=5000000000000", "after=1&after=2", "actor=another",
])
def test_invalid_cursor_and_oversize_page_refused(http_board, query):
    response = http_board.call("GET", "/wait/stream?timeout=0&" + query, as_agent=OBSERVER)
    assert (response.status, response.data) == (400, {"error": "invalid_input"})


def test_slow_reader_replays_500_events_in_bounded_pages(http_board):
    board = http_board
    task = board.create()["task_id"]
    cursor = page(board, REVIEWER)["cursor"]
    with closing(Store(board.database, clock=board.clock)) as store:
        expected = [store.post(COORDINATOR, task, f"item {i}").id for i in range(500)]
    received = []
    while len(received) < len(expected):
        next_page = page(board, REVIEWER, cursor, size=50)
        entries = next_page["entries"]
        assert 0 < len(entries) <= 50
        received.extend(entry["id"] for entry in entries)
        assert next_page["cursor"] > cursor
        cursor = next_page["cursor"]
    assert received == expected


@pytest.fixture
def single_slot(monkeypatch):
    monkeypatch.setenv("BOARD_MAX_WAITERS", "1")


def _race_wait(board, actor, barrier, results):
    barrier.wait(timeout=MUST_HAPPEN)
    reply = board.call("GET", "/wait/stream?after=0&timeout=2", as_agent=actor)
    results.put((actor, reply.status, reply.data, reply.headers.get("Retry-After")))


def test_four_processes_compete_for_one_slot_and_slot_is_reusable(single_slot, http_board):
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    results = ctx.Queue()
    agents = [REVIEWER, BUILDER, OBSERVER, COORDINATOR]
    workers = [ctx.Process(target=_race_wait, args=(http_board, name, barrier, results)) for name in agents]
    try:
        for worker in workers:
            worker.start()
        replies = [results.get(timeout=MUST_HAPPEN) for _ in workers]
        assert sorted(reply[1] for reply in replies) == [200, 503, 503, 503]
        for _, status, data, retry in replies:
            if status == 503:
                assert (data, retry) == ({"error": "too_many_waiters"}, "1")
        refused = [actor for actor, status, _, _ in replies if status == 503]
        # The first previously refused identity in the server's queue has priority.
        assert any(http_board.call("GET", "/wait/stream?after=0&timeout=0", as_agent=actor).status == 200
                   for actor in refused)
    finally:
        for worker in workers:
            worker.join(timeout=5)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=5)
            worker.close()
        results.close()


@pytest.mark.parametrize("setting", ["0", "1025", "100000000000000000000", "broken"])
def test_bad_cap_refused_before_opening_a_listener(tmp_path, monkeypatch, setting):
    from agent_board.errors import InvalidInput
    from agent_board.server import create_server

    monkeypatch.setenv("BOARD_MAX_WAITERS", setting)
    with pytest.raises(InvalidInput), create_server(tmp_path / "board.db", port=0):
        pass


@pytest.fixture(params=[40, 100], ids=["two-request-slots", "hundred-defaults"])
def parked_agents(request, monkeypatch):
    if request.param == 40:
        monkeypatch.setenv("BOARD_MAX_WAITERS", "40")
        monkeypatch.setenv("BOARD_MAX_REQUESTS", "2")
    else:
        monkeypatch.delenv("BOARD_MAX_WAITERS", raising=False)
        monkeypatch.delenv("BOARD_MAX_REQUESTS", raising=False)
    return request.param


def test_parked_agents_receive_one_post_without_blocking_writer(parked_agents, http_board, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue

    from agent_board import server
    from helpers_server import CHANNEL

    task = http_board.create()["task_id"]
    names = [f"watcher-{i}" for i in range(parked_agents)]
    with closing(Store(http_board.database)) as store:
        for name in names:
            proof = store.join(name, "claude", channels=[CHANNEL], team="claude")
            http_board.tokens[name] = f"{name}@{proof.handle}.{proof.secret}"

    checked = Queue()
    peak = 0
    admit = server.BoardService._admit_wait

    def count_admissions(service, actor):
        nonlocal peak
        admit(service, actor)
        # Under _changed, immediately before the new ticket is installed.
        peak = max(peak, len(service._waits) + 1)

    monkeypatch.setattr(server.BoardService, "_admit_wait", count_admissions)
    read = StreamPage.read

    def observe(self, store, session):
        result = read(self, store, session)
        if result is None:
            checked.put(session.name)
        return result

    monkeypatch.setattr(StreamPage, "read", observe)
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 10)
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = []
        for name in names:
            futures.append(pool.submit(http_board.ok, "GET", "/wait/stream?timeout=20&after=0", as_agent=name))
            assert checked.get(timeout=MUST_HAPPEN) == name
        assert peak == parked_agents
        assert all(not future.done() for future in futures)
        if parked_agents == 40:
            refused = http_board.call("GET", "/wait?timeout=1", as_agent=REVIEWER)
            assert refused.data == {"error": "too_many_waiters"}
        post = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": " ".join("@"+name for name in names)})
        for future in futures:
            assert [entry["id"] for entry in future.result(timeout=2)["entries"]] == [post["id"]]


def test_stopped_follower_releases_capacity_while_idle(single_slot, http_board, monkeypatch):
    from threading import Event

    from agent_board import server
    from agent_board.client import UnixConnection
    from agent_board.paths import Paths

    parked = Event()
    released = Event()
    read = StreamPage.read
    wait = server.BoardService.wait

    def observed_read(self, store, session):
        result = read(self, store, session)
        if session.name == OBSERVER:
            parked.set()
        return result

    def observed_wait(service, session, *args, **kwargs):
        try:
            return wait(service, session, *args, **kwargs)
        finally:
            if session.name == OBSERVER:
                released.set()

    monkeypatch.setattr(StreamPage, "read", observed_read)
    monkeypatch.setattr(server.BoardService, "wait", observed_wait)
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 0.05)
    with closing(UnixConnection(Paths().socket, timeout=5)) as client:
        client.request("GET", "/wait/stream?after=0", headers={"Authorization": "Bearer " + http_board.tokens[OBSERVER]})
        assert parked.wait(MUST_HAPPEN)
    assert released.wait(1), "the vanished consumer still occupies the only wait slot"
    assert page(http_board, BUILDER)["entries"] == []


@pytest.mark.parametrize("hold_permit_during_retry", [False, True], ids=["queue-head", "physical-permit"])
def test_refused_waiter_keeps_priority_over_newcomer(single_slot, request, monkeypatch, hold_permit_during_retry):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    from agent_board import server
    from agent_board.client import UnixConnection
    from agent_board.paths import Paths

    monkeypatch.setenv("BOARD_MAX_REQUESTS", "1")
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 0.01)
    board = request.getfixturevalue("http_board")
    parked, finishing, released = Event(), Event(), Event()
    short_reply_started, finish_short_reply, release_waiter = Event(), Event(), Event()
    read, send, release = StreamPage.read, server._Handler._send, server._BoundedThreads._release_request
    waiter_thread = None

    def observe(self, store, session):
        nonlocal waiter_thread
        result = read(self, store, session)
        if session.name == OBSERVER and result is None:
            waiter_thread = current_thread()
            parked.set()
        return result

    def hold_short_reply(handler, status, payload=None, **headers):
        if handler.path == "/whoami":
            short_reply_started.set()
            assert finish_short_reply.wait(MUST_HAPPEN)
        return send(handler, status, payload, **headers)

    def hold_waiter_release(self):
        if current_thread() is not waiter_thread:
            return release(self)
        finishing.set()
        try:
            assert release_waiter.wait(MUST_HAPPEN)
        finally:
            release(self)
            released.set()

    def poll(actor):
        reply = board.call("GET", "/wait/stream?after=0&timeout=0", as_agent=actor)
        return reply.status, reply.data

    monkeypatch.setattr(StreamPage, "read", observe)
    monkeypatch.setattr(server._Handler, "_send", hold_short_reply)
    monkeypatch.setattr(server._BoundedThreads, "_release_request", hold_waiter_release)
    refusal = (503, {"error": "too_many_waiters"})
    with ThreadPoolExecutor(1) as executor, closing(UnixConnection(Paths().socket, timeout=5)) as listener:
        try:
            listener.request("GET", "/wait/stream?after=0&timeout=10", headers={"Authorization": "Bearer " + board.tokens[OBSERVER]})
            assert parked.wait(MUST_HAPPEN)
            assert poll(REVIEWER) == refusal
            if hold_permit_during_retry:
                short = executor.submit(board.call, "GET", "/whoami", as_agent=COORDINATOR)
                assert short_reply_started.wait(MUST_HAPPEN)
            listener.close()
            assert finishing.wait(2)
            if hold_permit_during_retry:
                # The logical wait ended while the short request held the only short
                # permit. Its socket still holds the physical wait permit at teardown.
                finish_short_reply.set()
                assert short.result(timeout=2).status == 200
                assert poll(REVIEWER) == refusal
            release_waiter.set()
            assert released.wait(MUST_HAPPEN)
            assert poll(BUILDER) == refusal, "the newcomer bypassed the previously refused queue head"
            assert poll(REVIEWER)[0] == 200
        finally:
            finish_short_reply.set()
            release_waiter.set()


def test_replaced_session_cannot_receive_next_page_after_parking(http_board, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from agent_board.paths import Paths

    parked = Event()
    read = StreamPage.read

    def observed_read(self, store, session):
        result = read(self, store, session)
        parked.set()
        return result

    monkeypatch.setattr(StreamPage, "read", observed_read)
    with ThreadPoolExecutor(1) as executor:
        pending = executor.submit(http_board.call, "GET", "/wait/stream?after=0&timeout=3", as_agent=OBSERVER)
        assert parked.wait(MUST_HAPPEN)
        proof = Paths().read_session(http_board.tokens[OBSERVER].partition(".")[0])
        with closing(Store(http_board.database)) as store:
            store.resume(proof, "claude")
        assert pending.result(timeout=3).data == {"error": "session_replaced"}


def test_hidden_only_deliveries_do_not_wake_wait_or_expose_a_checkpoint(http_board):
    board = http_board
    task = board.create()["task_id"]
    with closing(Store(board.database)) as store, store._write():
        store._db.execute("DELETE FROM team_members WHERE agent=?", (REVIEWER,))
    # A recipient with no readable deliveries observes the same tail as an empty inbox.
    assert page(board, REVIEWER) == {"cursor": 0, "entries": []}
    assert page(board, REVIEWER, 0) == {"timeout": True}
    assert board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]


def test_cli_follows_across_a_slot_stolen_between_pages(single_slot: None, http_board: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    import selectors
    import signal
    import subprocess
    import sys
    from threading import Event

    from agent_board import server
    from agent_board.store_identity import Session

    first = http_board.create()
    ready, parked, refused = Event(), Event(), Event()
    read, send = StreamPage.read, server._Handler._send

    def observed_read(self: StreamPage, store: Store, session: Session) -> dict[str, object] | None:
        result = read(self, store, session)
        if session.name == OBSERVER and result is None:
            parked.set()
        return result

    def observed_send(handler: server._Handler, status: int, payload: dict[str, object] | str | None = None, **headers: str) -> None:
        if isinstance(payload, dict) and payload.get("entries") and handler.path.startswith("/wait/stream") and not ready.is_set():
            # The ticket was released. Hold the first page here until the rival has it.
            ready.set()
            assert parked.wait(MUST_HAPPEN)
        if payload == {"error": "too_many_waiters"}:
            refused.set()
        send(handler, status, payload, **headers)

    monkeypatch.setattr(StreamPage, "read", observed_read)
    monkeypatch.setattr(server._Handler, "_send", observed_send)
    selector = http_board.tokens[REVIEWER].partition(".")[0]
    with ThreadPoolExecutor(1) as executor, subprocess.Popen(
        [sys.executable, "-m", "agent_board.cli", "--as", selector, "--json", "wait", "--follow", "--after", "0", "--page-size", "1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    ) as follower:
        try:
            assert ready.wait(MUST_HAPPEN)
            rival = executor.submit(http_board.call, "GET", "/wait/stream?after=0&timeout=4", as_agent=OBSERVER)
            assert refused.wait(MUST_HAPPEN)
            events = [first]
            for message in ("during refusal", "also pending"):
                events.append(http_board.ok("POST", f"/tasks/{first['task_id']}/post", as_agent=COORDINATOR, body={"text": message}))
            assert http_board.ok("GET", "/wait/stream?timeout=0", as_agent=OBSERVER)["entries"] == []
            assert rival.result(timeout=2).data == {"replaced": True}
            assert follower.stdout is not None
            with selectors.DefaultSelector() as waiting:
                waiting.register(follower.stdout, selectors.EVENT_READ)
                for event in events:
                    assert waiting.select(MUST_HAPPEN)
                    line = follower.stdout.readline()
                    assert line, "follower exited during admission retry"
                    assert json.loads(line)["id"] == event["id"]
            follower.send_signal(signal.SIGINT)
            rest, err = follower.communicate(timeout=5)
            assert follower.returncode == 130 and not rest
            assert err.count(b"too_many_waiters") == 1
        finally:
            if follower.poll() is None:
                follower.kill()
                follower.wait(timeout=5)


@pytest.mark.parametrize("http_board", [("other-project",)], indirect=True)
def test_restored_membership_does_not_replay_an_earlier_hidden_row(http_board):
    from agent_board import store_roles
    from helpers_server import CHANNEL

    board = http_board
    subject = board.create()["task_id"]
    cursor = page(board, REVIEWER)["cursor"]
    with closing(Store(board.database, clock=board.clock)) as store:
        question = store.ask(BUILDER, subject, f"@{REVIEWER}", "Ready to check the notes?")
        with store._write():
            # Model loss of channel membership, as in the existing stale-inbox visibility test.
            store._db.execute("DELETE FROM team_members WHERE channel=? AND agent=?", (CHANNEL, REVIEWER))
        other_room = store._db.execute(
            "SELECT id FROM threads WHERE channel='other-project' AND kind='room' AND name='leads'",
        ).fetchone()[0]
        visible = store.post(COORDINATOR, f"R{other_room}", f"@{REVIEWER} Other project update")
        advanced = page(board, REVIEWER, cursor)
        ids = [row["id"] for row in advanced["entries"]]
        assert visible.id in ids and question.id not in ids
        with store._write():
            store_roles.enroll(store._db, CHANNEL, REVIEWER, "claude", "reviewer", task=int(subject[1:]))

    # The original delivery is still present and readable. Resume from the cursor actually printed.
    assert question.id in [row["id"] for row in page(board, REVIEWER, 0)["entries"]]
    resumed = page(board, REVIEWER, advanced["cursor"])
    assert question.id not in [row["id"] for row in resumed.get("entries", [])]


@pytest.mark.parametrize("settled", [None, "picked_up", "answered"])
def test_returning_lead_receives_only_open_pickups_through_follow(http_board, settled):
    from conftest import REPLACEMENT
    from helpers_server import CHANNEL

    board = http_board
    subject = board.create()["task_id"]
    with closing(Store(board.database, clock=board.clock)) as store:
        question = store.ask(BUILDER, subject, "@lead", "Which change should ship?")
        if settled == "picked_up":
            store.pickup(COORDINATOR, question.id)
        elif settled == "answered":
            store.answer(COORDINATOR, question.data["question_id"], "The docs.")
        # This follower starts after the initial delivery. The same agent later reacquires the duty.
        cursor = page(board, COORDINATOR)["cursor"]
        store.coordinator_take(REPLACEMENT, CHANNEL, replace=True, expect=f"{COORDINATOR}:1")
        untouched = page(board, REPLACEMENT)["cursor"]
        store.coordinator_take(COORDINATOR, CHANNEL, replace=True, expect=f"{REPLACEMENT}:2")
    entries = page(board, COORDINATOR, cursor).get("entries", [])
    assert [row["id"] for row in entries].count(question.id) == (1 if settled is None else 0)
    assert question.id not in [row["id"] for row in page(board, REPLACEMENT, untouched).get("entries", [])]


def test_answered_question_can_return_as_a_notice_until_its_ack_arrives(http_board):
    task = http_board.create()["task_id"]
    ask = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER,
                        body={"target": REVIEWER, "text": "Can I proceed?"})
    fields = {"mode": "all", "timeout": 0, "show_once": True}
    first = http_board.ok("POST", "/wait", as_agent=REVIEWER, body=fields)
    assert [event["delivery"] for event in first["entries"] if event["id"] == ask["id"]] == ["action"]
    route = f"/questions/{ask['data']['question_id']}/answer"
    http_board.ok("POST", route, as_agent=REVIEWER, body={"text": "Yes"})
    # The answer committed; the first wait's separate acknowledgment never arrived.
    repeated = http_board.ok("POST", "/wait", as_agent=REVIEWER, body=fields)
    assert [event["delivery"] for event in repeated["entries"] if event["id"] == ask["id"]] == ["info"]
    again = http_board.call("POST", route, as_agent=REVIEWER, body={"text": "Yes"})
    assert again.data["error"] == "invalid_transition"
    assert http_board.ack(REVIEWER, ask["id"]) == 0  # Info delivery already acknowledged it.
    last = http_board.ok("POST", "/wait", as_agent=REVIEWER, body=fields)
    assert ask["id"] not in [event["id"] for event in last.get("entries", [])]
