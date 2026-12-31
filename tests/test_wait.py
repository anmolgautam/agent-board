from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
import multiprocessing
from multiprocessing.connection import Connection
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic

import pytest

from agent_board.auth import RequestAuth
from agent_board.clock import FakeClock
from agent_board.server import _AsgiServer
from agent_board.store import Store
from agent_board.store_common import MAX_PAGE_SIZE
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER, init_git
from helpers_server import CHANNEL, BoardHTTP, http_board  # noqa: F401
from waits import MUST_HAPPEN


def watch_inbox(monkeypatch, actor):
    checks = Queue()
    original = Store.inbox

    def checked(store, who, **kwargs):
        entries = original(store, who, **kwargs)
        if who == actor:
            checks.put(entries)
        return entries

    monkeypatch.setattr(Store, "inbox", checked)
    return checks


def receive_then_pause(board: BoardHTTP, pipe: Connection):
    pipe.send(board.ok("GET", "/wait?timeout=3", as_agent=BUILDER))
    pipe.close()
    Event().wait(10)


def test_reply_before_wait_returns_immediately_and_only_once_in_thread(http_board):
    task, claim = http_board.start()
    ask = http_board.question(task, claim)
    http_board.drain(BUILDER)
    decision = ask["data"]["decision_id"]
    answer = http_board.relay(decision, "overall")
    before = monotonic()
    assert http_board.ok("GET", "/wait?timeout=3", as_agent=BUILDER) == {"entries": [answer]}
    assert monotonic() - before < 1
    assert http_board.relay(decision, "overall") == answer
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    assert [event for event in events if event["type"] == "decision.answer"] == [answer]


def test_client_crash_replays_delivery_and_action_until_acked(http_board, monkeypatch):
    task, claim = http_board.start()
    commit = http_board.make_commit("Initial change")
    request_path = f"/tasks/{task}/review/request"
    request = http_board.ok("POST", request_path, as_agent=BUILDER,
                            body={"claim_id": claim, "commit": commit})
    http_board.drain(BUILDER)
    checks = watch_inbox(monkeypatch, BUILDER)
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    client = context.Process(target=receive_then_pause, args=(http_board, writer))
    client.start()
    writer.close()
    try:
        assert checks.get(timeout=MUST_HAPPEN) == []
        verdict = http_board.ok("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER, body={
            "commit": commit, "cause": request["id"], "text": "Fix clear", "result": "findings",
        })
        assert reader.poll(MUST_HAPPEN)
        assert reader.recv() == {"entries": [verdict]}
        client.kill()
        client.join(timeout=5)
        assert client.exitcode is not None and client.exitcode < 0
    finally:
        if client.is_alive():
            client.kill()
            client.join(timeout=5)
        client.close()
        reader.close()

    assert http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER) == {"entries": [verdict]}
    fixed_commit = http_board.make_commit("Fix clear", parent=commit)
    body = {"claim_id": claim, "commit": fixed_commit, "cause": verdict["id"]}
    fixed = http_board.ok("POST", request_path, as_agent=BUILDER, body=body)
    assert http_board.ok("POST", request_path, as_agent=BUILDER, body=body) == fixed
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    assert [event for event in events if event["cause"] == verdict["id"]] == [fixed]
    assert http_board.ack(BUILDER, verdict["id"]) == 1
    assert http_board.ack(BUILDER, verdict["id"]) == 0
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER) == {"timeout": True}


def test_committed_post_wakes_only_with_deliveries(http_board, monkeypatch):
    from agent_board import server

    task, _ = http_board.start()
    checks = watch_inbox(monkeypatch, OBSERVER)
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 10.0)
    waiting = http_board.background_wait(OBSERVER)
    assert checks.get(timeout=MUST_HAPPEN) == []

    route = f"/tasks/{task}/post"
    http_board.ok("POST", route, as_agent=COORDINATOR, body={"text": "Unrelated"})
    assert checks.get(timeout=MUST_HAPPEN) == []
    assert waiting.empty()
    before = monotonic()
    post = http_board.ok("POST", route, as_agent=COORDINATOR, body={"text": f"@{OBSERVER} heads up"})
    assert waiting.get(timeout=MUST_HAPPEN) == {"entries": [post]}
    assert monotonic() - before < 1


def test_filtered_wait_rechecks_after_unrelated_delivery_and_wakes_for_match(http_board, monkeypatch):
    from agent_board import server

    task, _ = http_board.start()
    checks = watch_inbox(monkeypatch, OBSERVER)
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 10.0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(http_board.ok, "GET", "/wait?timeout=3&type=question.ask,review.request",
                              as_agent=OBSERVER)
        assert checks.get(timeout=MUST_HAPPEN) == []

        post = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR,
                             body={"text": f"@{OBSERVER} progress update"})
        assert checks.get(timeout=MUST_HAPPEN) == []
        assert not waiting.done()

        question = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=COORDINATOR,
                                 body={"target": f"@{OBSERVER}", "text": "Ready to review?"})
        assert waiting.result(timeout=1) == {"entries": [question]}

    assert http_board.ok("GET", "/wait?timeout=0&type=question.ask", as_agent=OBSERVER) == {"entries": [question]}
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=OBSERVER) == {"entries": [post, question]}


@pytest.mark.parametrize(("query", "status", "code"), [
    ("type=", 400, "invalid_input"),
    ("type=post,", 400, "invalid_input"),
    ("type=post,%20", 400, "invalid_input"),
    ("type=question_ask", 400, "invalid_input"),
    ("type=claim.stale", 400, "invalid_input"),
    ("type=claim.taken_over", 400, "invalid_input"),
    ("type=post,question_ask", 400, "invalid_input"),
    ("type=post&type=question.ask", 400, "invalid_input"),
    ("type=" + ",".join(["post"] * (MAX_PAGE_SIZE + 1)), 413, "too_large"),
])
def test_wait_rejects_invalid_type_queries(http_board, query, status, code):
    reply = http_board.call("GET", f"/wait?timeout=0&{query}", as_agent=BUILDER)
    assert (reply.status, reply.data) == (status, {"error": code})


@pytest.mark.parametrize(("types", "status", "code"), [
    ("question_ask", 400, "invalid_input"),
    ("post,", 400, "invalid_input"),
    (",".join(["post"] * (MAX_PAGE_SIZE + 1)), 413, "too_large"),
])
def test_invalid_filter_keeps_the_callers_open_wait(http_board, monkeypatch, types, status, code):
    task, _ = http_board.start()
    checks = watch_inbox(monkeypatch, OBSERVER)

    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(http_board.ok, "GET", "/wait?timeout=3&type=question.ask", as_agent=OBSERVER)
        assert checks.get(timeout=MUST_HAPPEN) == []

        rejected = http_board.call("GET", f"/wait?timeout=0&type={types}", as_agent=OBSERVER)
        assert (rejected.status, rejected.data) == (status, {"error": code})

        question = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=COORDINATOR,
                                 body={"target": f"@{OBSERVER}", "text": "Ready to review?"})
        assert waiting.result(timeout=1) == {"entries": [question]}


@pytest.mark.parametrize("query", ["", "&type=state.stale"])
def test_idle_expiry_reaches_waiter(http_board, monkeypatch, query):
    task, _ = http_board.start()
    http_board.drain(COORDINATOR)
    checks = watch_inbox(monkeypatch, COORDINATOR)
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(http_board.ok, "GET", f"/wait?timeout=3{query}", as_agent=COORDINATOR)
        assert checks.get(timeout=MUST_HAPPEN) == []
        http_board.clock.advance(601)
        entries = waiting.result(timeout=2)["entries"]
    assert [(event["task_id"], event["type"], event["state"]) for event in entries] == [
        (task, "state.stale", "stale"),
    ]


def test_refused_decision_still_wakes_waiters_on_expiry(http_board, monkeypatch):
    from agent_board import server

    created = http_board.create()
    task = created["task_id"]
    http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))
    http_board.drain(BUILDER)
    checks = watch_inbox(monkeypatch, BUILDER)
    monkeypatch.setattr(server, "_WAIT_RECHECK_SECONDS", 10.0)
    waiting = http_board.background_wait(BUILDER)
    assert checks.get(timeout=MUST_HAPPEN) == []

    http_board.clock.advance(600)
    response = http_board.call("POST", f"/tasks/{task}/decision/ask", as_agent=COORDINATOR, body={
        "cause": created["id"], "question": "Choose?", "recommendation": "A", "options": ["A", "B"],
    })
    assert (response.status, response.data) == (409, {"error": "invalid_transition"})
    entries = waiting.get(timeout=MUST_HAPPEN)["entries"]
    assert [(event["task_id"], event["type"], event["state"]) for event in entries] == [
        (task, "state.stale", "stale"),
    ]


def test_second_wait_replaces_first_and_empty_wait_times_out(http_board, monkeypatch):
    checks = watch_inbox(monkeypatch, OBSERVER)
    first = http_board.background_wait(OBSERVER)
    assert checks.get(timeout=MUST_HAPPEN) == []
    before = monotonic()
    second = http_board.background_wait(OBSERVER, timeout=0.2)
    assert first.get(timeout=MUST_HAPPEN) == {"replaced": True}
    assert second.get(timeout=MUST_HAPPEN) == {"timeout": True}
    assert monotonic() - before >= 0.18


def test_wait_returns_oldest_fifty_then_remainder(http_board):
    task = http_board.create()
    for index in range(54):
        http_board.ok("POST", f"/tasks/{task['task_id']}/post", as_agent=COORDINATOR,
                      body={"text": f"Post {index}"})
    first = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)["entries"]
    assert len(first) == 50
    assert first[0]["id"] == task["id"]
    assert http_board.ack(REVIEWER, *(entry["id"] for entry in first)) == 50
    remainder = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)["entries"]
    assert len(remainder) == 5
    ids = [int(event["id"][2:]) for event in first + remainder]
    assert ids == sorted(set(ids))


def test_wait_timeout_defaults_to_cap_and_clamps_larger_requests(http_board, monkeypatch):
    from agent_board import server_wait

    assert server_wait._MAX_WAIT_SECONDS == 30.0
    monkeypatch.setattr(server_wait, "_MAX_WAIT_SECONDS", 0.2)
    for path in ("/wait", "/wait?timeout=300"):
        before = monotonic()
        assert http_board.ok("GET", path, as_agent=OBSERVER) == {"timeout": True}
        assert 0.18 <= monotonic() - before < 1


# Classified waits remember completed writes and accept legacy client reports.

@dataclass
class Waits:
    service: object
    store: Store
    clock: FakeClock
    sessions: dict
    serve: object
    root: Path

    def task(self):
        return self.store.create_task(
            COORDINATOR, CHANNEL, "Clear old tool results", builder=BUILDER, reviewer=REVIEWER,
            owned_files=["context/clear.py"],
        ).task_id

    def ask(self, task, text="Which file?", target=REVIEWER):
        return self.store.ask(COORDINATOR, task, "@" + target, text)

    def page(self, actor=REVIEWER, *, mode="all", timeout=0, seen=(), service=None, session=None, written=False):
        """Read a page, optionally simulating the transport completing its write."""
        result = (service or self.service).wait(
            session or self.sessions[actor], timeout, mode=mode, seen=seen,
            write_page=(lambda _: True) if written else None, show_once=True,
        )
        if "entries" not in result:
            return result
        return [(entry["delivery"], entry["id"]) for entry in result["entries"]]

    def claim(self, task):
        checkout = self.root / "checkout"
        init_git(checkout)
        return self.store.claim(BUILDER, task, worktree=checkout)


@pytest.fixture
def waits(tmp_path):
    clock = FakeClock(100)
    store = Store(tmp_path / "board.sqlite", clock=clock)
    with closing(store):
        token = store.bootstrap_owner("claude", channels=[CHANNEL])
        sessions = {
            name: store.join(name, kind, channels=[CHANNEL], team=None if name == COORDINATOR else "claude")
            for name, kind in [(COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude")]
        }
        store.coordinator_take(COORDINATOR, CHANNEL)
        auth = RequestAuth(store, token)

        def serve():
            return _AsgiServer("127.0.0.1", 0, store, auth, clock=clock)

        with serve() as service:
            yield Waits(service, store, clock, sessions, serve, tmp_path)


def _pending(waits, actor=REVIEWER):
    return [event.id for event in waits.store.pending_actions(actor)]


def test_reported_action_is_hidden_from_that_window_and_peek_still_lists_it(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    first = waits.ask(task)
    # Read without a server write receipt so the legacy report establishes suppression.
    assert waits.page() == [("action", first.id)]
    assert waits.page(seen=[first.id]) == {"timeout": True, "backlog": 1}
    assert waits.page() == {"timeout": True, "backlog": 1}
    assert waits.page(mode="needs_me") == {"timeout": True, "backlog": 1}
    assert _pending(waits) == [first.id]
    second = waits.ask(task, "And the test?")
    assert waits.page() == [("action", second.id)]
    assert _pending(waits) == [first.id, second.id]


def test_lost_response_without_seen_delivers_the_action_again(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    ask = waits.ask(task)
    for _ in range(3):
        assert waits.page(mode="needs_me") == [("action", ask.id)]


def test_changed_review_request_is_returned_again(waits):
    task = waits.task()
    claim = waits.claim(task)
    waits.store.ack_all(REVIEWER)
    commit = "a" * 40
    request = waits.store.review_request(BUILDER, task, claim.id, commit)
    assert ("action", request.id) in waits.page(written=True)
    assert waits.page(mode="needs_me") == {"timeout": True, "backlog": 1}
    waits.store.verdict(REVIEWER, task, commit, "findings", "Fix it", cause=request.id)
    again = waits.store.review_request(BUILDER, task, claim.id, "b" * 40)
    assert waits.page(mode="needs_me") == [("action", again.id)]


def test_reported_action_returns_after_thirty_minutes(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    ask = waits.ask(task)
    assert waits.page(mode="needs_me", written=True) == [("action", ask.id)]
    assert waits.page(mode="needs_me") == {"timeout": True, "backlog": 1}
    waits.clock.advance(30 * 60 - 1)
    assert waits.page(mode="needs_me", seen=[ask.id]) == {"timeout": True, "backlog": 1}
    waits.clock.advance(1)
    assert waits.page(mode="needs_me") == [("action", ask.id)]


def test_session_replace_and_restart_show_reported_actions_again(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    ask = waits.ask(task)
    assert waits.page(mode="needs_me", seen=[ask.id]) == {"timeout": True, "backlog": 1}
    resumed = waits.store.resume(waits.sessions[REVIEWER], "claude")
    assert waits.page(mode="needs_me", session=resumed, written=True) == [("action", ask.id)]
    assert waits.page(mode="needs_me", session=resumed) == {"timeout": True, "backlog": 1}
    with waits.serve() as restarted:
        assert waits.page(mode="needs_me", session=resumed, service=restarted) == [("action", ask.id)]


def test_info_is_still_acked_on_delivery_while_actions_are_hidden(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    ask = waits.ask(task)
    note = waits.store.post(COORDINATOR, task, "progress")
    assert waits.page(seen=[ask.id, note.id]) == [("info", note.id)]
    assert note not in waits.store.inbox(REVIEWER)
    assert waits.page() == {"timeout": True, "backlog": 1}
    assert _pending(waits) == [ask.id]


def test_foreign_and_unknown_seen_ids_hide_nothing(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    waits.store.ack_all(BUILDER)
    mine = waits.ask(task)
    theirs = waits.ask(task, "Builder question?", target=BUILDER)
    assert waits.page(seen=[theirs.id, "e-999999"]) == [("action", mine.id)]
    builder_page = waits.page(BUILDER, mode="needs_me", seen=[mine.id])
    assert ("action", theirs.id) in builder_page and ("action", mine.id) not in builder_page


def test_own_stale_claim_action_does_not_hot_loop(waits):
    task = waits.task()
    waits.claim(task)
    waits.store.ack_all(BUILDER)
    waits.clock.advance(700)
    ((kind, stale),) = waits.page(BUILDER, mode="needs_me", written=True)
    assert kind == "action"
    assert waits.page(BUILDER, mode="needs_me") == {"timeout": True, "backlog": 1}
    assert waits.page(BUILDER) == {"timeout": True, "backlog": 1}
    assert _pending(waits, BUILDER) == [stale]


def test_blocked_wait_returns_on_the_first_new_action_only(waits):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    old = waits.ask(task)
    with ThreadPoolExecutor(1) as pool:
        blocked = pool.submit(waits.page, timeout=5, seen=[old.id])
        _until(lambda: waits.service._waits.get(REVIEWER) is not None)
        assert not blocked.done()
        new = waits.ask(task, "One more?")
        before = monotonic()
        waits.service.notify_waiters()
        assert blocked.result(timeout=3) == [("action", new.id)]
        assert monotonic() - before < 1


def test_second_wait_for_one_identity_replaces_the_first_and_shares_seen(waits, monkeypatch):
    task = waits.task()
    waits.store.ack_all(REVIEWER)
    ask = waits.ask(task)
    parked = Event()
    condition_wait = waits.service._changed.wait

    def mark_parked(timeout):
        parked.set()
        return condition_wait(timeout)

    monkeypatch.setattr(waits.service._changed, "wait", mark_parked)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(waits.page, timeout=5, seen=[ask.id])
        assert parked.wait(MUST_HAPPEN)
        assert waits.page(timeout=0.05) == {"timeout": True, "backlog": 1}
        assert first.result(timeout=3) == {"replaced": True}
    later = waits.ask(task, "Later?")
    assert waits.page() == [("action", later.id)]


def test_seen_over_http_hides_the_action_and_bad_lists_keep_the_open_wait(http_board, monkeypatch):
    from agent_board import server_wait

    task = http_board.create()["task_id"]
    http_board.drain(REVIEWER)
    mention = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR,
                            body={"text": "@" + REVIEWER + " please look"})["id"]

    def wait(**body):
        return http_board.call("POST", "/wait", as_agent=REVIEWER, body={"mode": "all", "timeout": 0, "show_once": True, **body})

    # A raw read gives the client the id without creating classified display history.
    raw = http_board.ok("GET", "/wait?timeout=0", as_agent=REVIEWER)
    assert [e["id"] for e in raw["entries"]] == [mention]
    checked = Event()
    original = server_wait.action_page

    def track(*args, **kwargs):
        result = original(*args, **kwargs)
        if result.reported == [mention]:
            checked.set()
        return result

    monkeypatch.setattr(server_wait, "action_page", track)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(lambda: wait(timeout=3, seen=[mention]).data)
        assert checked.wait(MUST_HAPPEN)
        for bad in ("e-1", ["T1"], [1], [None], [f"e-{n}" for n in range(1, 52)]):
            reply = wait(seen=bad)
            assert (reply.status, reply.data["error"]) == (400, "invalid_input")
        assert not pending.done()
        assert wait(timeout=0.05, seen=[]).data == {"timeout": True, "backlog": 1}
        assert pending.result(timeout=3) == {"replaced": True}


def test_seen_ids_are_validated_before_the_wait():
    from agent_board.errors import InvalidInput
    from agent_board.server_wait import seen_ids

    assert seen_ids({"mode": "all"}) == ((), {"mode": "all"})
    assert seen_ids({"mode": "all", "seen": ["e-3", "e-3", "e-4"]}) == (("e-3", "e-4"), {"mode": "all"})
    assert len(seen_ids({"seen": [f"e-{n}" for n in range(1, 51)]})[0]) == 50
    for bad in ("e-1", ["e-01"], ["e-"], [True], [f"e-{n}" for n in range(1, 52)]):
        with pytest.raises(InvalidInput):
            seen_ids({"seen": bad})


def test_shown_set_is_bounded_per_window_and_expires():
    from agent_board.server_wait import ShownActions

    clock = FakeClock(0)
    shown = ShownActions(clock.now)
    shown.record("a", "h1", [f"e-{n}" for n in range(1, 502)])
    assert shown.hidden("a", "h1") == {f"e-{n}" for n in range(2, 502)}
    clock.advance(10)
    shown.record("a", "h1", ["e-501", "e-502"])
    clock.advance(30 * 60 - 11)
    assert shown.hidden("a", "h1") == {f"e-{n}" for n in range(3, 503)}
    clock.advance(1)
    assert shown.hidden("a", "h1") == {"e-502"}
    clock.advance(10)
    assert shown.hidden("a", "h1") == frozenset()
    shown.record("a", "h1", ["e-7"])
    shown.record("b", "h9", ["e-8"])
    assert shown.hidden("a", "h2") == frozenset()
    assert shown.hidden("a", "h1") == frozenset()
    assert shown.hidden("b", "h9") == frozenset({"e-8"})
    shown.clear()
    assert shown.hidden("b", "h9") == frozenset()


def _until(check, seconds=3):
    deadline = monotonic() + seconds
    while not check():
        assert monotonic() < deadline, "condition not reached"
        Event().wait(0.01)
