"""Exercise the owner event stream over the real temporary listener."""

from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection
import json
from urllib.parse import urlencode, urlsplit

from helpers_server import CHANNEL, http_board  # noqa: F401
from waits import MUST_HAPPEN


@contextmanager
def stream(board, headers, **params):
    url = urlsplit(board.origin)
    conn = HTTPConnection(url.hostname, url.port, timeout=4)
    try:
        conn.request("GET", "/api/v1/events/live?" + urlencode(params), headers=headers)
        response = conn.getresponse()
        try:
            assert response.status == 200
            assert response.getheader("Content-Type").startswith("text/event-stream")
            assert response.getheader("Cache-Control") == "no-store"
            yield response
        finally:
            response.close()
    finally:
        conn.close()


def frame(response):
    fields = {}
    for _ in range(12):
        line = response.readline(2048).decode().rstrip("\r\n")
        if not line:
            if fields:
                return fields
            continue
        if line.startswith(":"):
            continue
        name, value = line.split(": ", 1)
        fields[name] = json.loads(value) if name == "data" else value
    raise AssertionError("expected an SSE frame")


def bootstrap(board, headers):
    overview = board.ok("GET", "/api/v1/overview?live_bootstrap=true", headers=headers)
    return dict(generation=overview["generation"], bootstrap=overview["bootstrap_cursor"])


def test_bootstrap_replays_then_tails_without_exposing_event_text(http_board):  # noqa: F811
    headers = http_board.owner_headers()
    cursor = bootstrap(http_board, headers)
    first = http_board.create()["task_id"]
    with stream(http_board, headers, **cursor) as response:
        replay = frame(response)
        second = http_board.create()["task_id"]
        live = frame(response)
        for item, task in ((replay, first), (live, second)):
            assert set(item) == {"id", "data", "event"}
            assert item["event"] == "invalidate"
            assert set(item["data"]) == {"v", "board", "task", "kinds"}
            assert item["data"]["board"] == CHANNEL
            assert item["data"]["task"] == task
            assert "tasks" in item["data"]["kinds"]
        assert int(replay["id"][2:]) < int(live["id"][2:])


def test_stream_admission_errors_and_generation_change(http_board):  # noqa: F811
    endpoint = "/api/v1/events/live"
    headers = http_board.owner_headers()
    assert http_board.call("GET", endpoint).status == 401
    assert http_board.call("GET", endpoint, headers={**headers, "Origin": "null"}).status == 403
    assert http_board.call("GET", endpoint, headers={**headers, "Accept": "application/json"}).status == 406
    cursor = bootstrap(http_board, headers)
    for params in ({**cursor, "generation": "previous"}, {**cursor, "bootstrap": "expired"}):
        with stream(http_board, headers, **params) as response:
            assert frame(response)["event"] == "reset"
            assert response.read() == b""


def test_owner_stream_cap_returns_idless_limit_and_rest_stays_available(http_board):  # noqa: F811
    headers = http_board.owner_headers()
    cursor = bootstrap(http_board, headers)
    with ExitStack() as tabs:
        for _ in range(4):
            tabs.enter_context(stream(http_board, headers, **cursor))
        with stream(http_board, headers, **cursor) as excess:
            assert frame(excess) == {"event": "limit", "data": {"v": 1, "retry_after_s": 30}}
        assert http_board.call("GET", "/api/v1/session", headers=headers).status == 200


def test_reconnect_prefers_last_event_id_and_rejects_invisible_cursor(http_board, monkeypatch):  # noqa: F811
    from agent_board.store_threads import Boards
    from agent_board.web_api.context import ApiState

    headers = http_board.owner_headers()
    cursor = bootstrap(http_board, headers)
    with stream(http_board, headers, **cursor) as response:
        http_board.create()
        first = frame(response)["id"]
        http_board.create()
        second = frame(response)["id"]
    with stream(http_board, {**headers, "Last-Event-ID": first}, after="invalid", **cursor) as resumed:
        assert frame(resumed)["id"] == second
    monkeypatch.setattr(ApiState, "_visibility", lambda self: Boards(frozenset({"elsewhere"})))
    with stream(http_board, headers, after=first, generation=cursor["generation"]) as hidden:
        assert frame(hidden) == {"event": "reset", "data": {"v": 1, "reason": "cursor"}}


def test_idle_stream_closes_when_cookie_expires(http_board, monkeypatch):  # noqa: F811
    monkeypatch.setattr("agent_board.web_api.live._HEARTBEAT", 0.05)
    headers = http_board.owner_headers()
    with stream(http_board, headers, **bootstrap(http_board, headers)) as response:
        assert response.readline().startswith(b":")
        http_board.clock.advance(31 * 86400)
        assert b"id:" not in response.read()
    assert http_board.call("GET", "/api/v1/session", headers=headers).status == 401


def test_openapi_describes_stream_payload_and_json_errors():
    from agent_board.web_api import create_api_app

    schema = create_api_app().openapi()
    responses = schema["paths"]["/api/v1/events/live"]["get"]["responses"]
    stream_type = responses["200"]["content"]
    assert set(stream_type) == {"text/event-stream"}
    assert stream_type["text/event-stream"]["x-event-data-schema"]["$ref"] == "#/components/schemas/StreamPayload"
    assert len(schema["components"]["schemas"]["StreamPayload"]["anyOf"]) == 3
    assert all("application/json" in response["content"] for code, response in responses.items() if code != "200")


def test_live_queue_overflow_discards_only_slow_visible_subscription(tmp_path):
    from agent_board.store_threads import Boards
    from agent_board.web_api.live_feed import EventKey, LiveFeed

    feed = LiveFeed(tmp_path / "unused")
    scope = Boards(frozenset({"here"}))
    subscriptions = [feed.subscribe(scope, str(i // 4)) for i in range(16)]
    assert all(subscriptions)
    assert feed.subscribe(scope, "fifth") is None
    slow, healthy = subscriptions[:2]
    slow.fence = 10
    slow.push(EventKey(10, "here", None, 0))
    slow.push(EventKey(11, "hidden", None, 0))
    assert not slow.pending
    for number in range(11, 75):
        event = EventKey(number, "here", None, 0)
        slow.push(event)
        healthy.push(event)
        assert healthy.pending.popleft() == event
    assert len(slow.pending) == 64 and not slow.reset
    slow.push(EventKey(75, "here", None, 0))
    assert slow.reset and not slow.pending
    assert not healthy.reset
    feed.release(slow)
    assert feed.subscribe(scope, "fifth") is not None


def test_replay_checks_age_raw_span_and_visible_row_limit(board):
    from types import SimpleNamespace
    from agent_board.store_threads import AllBoards, Boards
    from agent_board.web_api.live import _replay

    task = board.create()
    db = board.store._db
    for _ in range(501):
        board.store.post("ctx-lead", task, "sample")
    last = db.execute("SELECT max(id) FROM events").fetchone()[0]
    visible = SimpleNamespace(scope=AllBoards(), now=board.clock.now())
    hidden = SimpleNamespace(scope=Boards(frozenset({"other"})), now=visible.now)
    assert len(_replay(db, visible, last - 500, last, False)) == 500
    assert _replay(db, visible, last - 501, last, False) is None
    assert _replay(db, hidden, last - 1, last, False) is None
    assert _replay(db, hidden, last, last + 2000, True) == []
    assert _replay(db, hidden, last, last + 2001, True) is None
    visible.now += 901
    assert _replay(db, visible, last, last, False) is None
    assert _replay(db, visible, last, last, True) == []


def test_oversized_invalidation_resets_without_leaking_a_partial_board_key():
    import asyncio
    from types import SimpleNamespace
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.live import _frames
    from agent_board.web_api.live_feed import EventKey, Subscription

    async def drain():
        sub = Subscription(AllBoards(), "owner", 1)
        frames = _frames(SimpleNamespace(validate=lambda: None), SimpleNamespace(closing=asyncio.Event(), unavailable=False),
                         sub, [EventKey(1, "x" * 1024, None, 0)])
        await anext(frames)
        value = await anext(frames)
        await frames.aclose()
        return value

    frame_bytes = asyncio.run(drain())
    assert len(frame_bytes) <= 1024
    assert b"event: reset" in frame_bytes and b"id:" not in frame_bytes


def test_restart_wakes_idle_stream_and_rejects_previous_bootstrap(tmp_path):
    from contextlib import closing
    from threading import Event, Thread
    from helpers_server import BoardHTTP
    from agent_board.clock import FakeClock
    from agent_board.server import create_server
    from agent_board.store import Store

    db = tmp_path / "restart.sqlite"
    clock = FakeClock(100)
    with closing(Store(db, clock=clock)) as store:
        owner = store.bootstrap_owner(channels=["studio"])
    prior = None
    for _ in range(2):
        with create_server(db, port=0, clock=clock, owner_token=owner) as service:
            ready = Event()
            worker = Thread(target=service.serve_forever, kwargs={"on_ready": ready.set})
            worker.start()
            try:
                assert ready.wait(MUST_HAPPEN)
                board = BoardHTTP(service.origin, {"owner": owner}, clock, tmp_path, db, tmp_path)
                headers = board.owner_headers()
                fresh = bootstrap(board, headers)
                if prior is not None:
                    assert prior["generation"] != fresh["generation"]
                    with stream(board, headers, **prior) as response:
                        assert frame(response) == {"event": "reset", "data": {"v": 1, "reason": "cursor"}}
                with stream(board, headers, **fresh) as idle:
                    assert idle.readline().startswith(b":")
                    service.request_stop()
                    assert b"id:" not in idle.read()
                prior = fresh
            finally:
                service.request_stop()
                worker.join(MUST_HAPPEN)
                assert not worker.is_alive()
