from pathlib import Path
import stat

import pytest

from agent_board.errors import BoardError
from agent_board.server import create_server
from helpers_server import http_board
from conftest import BUILDER
from waits import MUST_HAPPEN


@pytest.mark.parametrize("method,path", [
    ("POST", "/join"), ("GET", "/whoami"), ("GET", "/tasks/T1/handoff"),
    ("GET", "/tasks/T1/thread"), ("GET", "/wait?timeout=0"), ("POST", "/tasks"),
    ("POST", "/claim"), ("POST", "/tasks/T1/claim/check"), ("POST", "/tasks/T1/renew"),
    ("POST", "/tasks/T1/post"), ("POST", "/tasks/T1/review/request"),
    ("POST", "/tasks/T1/review/verdict"), ("POST", "/tasks/T1/decision/ask"),
    ("POST", "/decisions/D-1/answer"), ("POST", "/tasks/T1/takeover"),
    ("POST", "/tasks/T1/done"), ("POST", "/ack"),
])
def test_tcp_refuses_agent_api(http_board, method, path):
    reply = http_board.call(method, path, headers=http_board.owner_headers())
    assert (reply.status, reply.data) == (403, {"error": "not_allowed"})


def test_same_origin_owner_post_cannot_change_state(http_board):
    task = http_board.create()["task_id"]
    reply = http_board.call("POST", f"/tasks/{task}/post", headers=http_board.owner_headers(),
                            body={"text": "forbidden"})
    assert reply.status == 403
    assert len(http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]) == 1


def test_listener_has_private_modes(http_board):
    import os
    state = Path(os.environ["BOARD_STATE"])
    assert stat.S_IMODE((state / "board.sock").stat().st_mode) == 0o600
    assert stat.S_IMODE(state.stat().st_mode) == 0o700


def test_socket_path_bound(tmp_path, monkeypatch):
    from agent_board.store import Store

    db = tmp_path / "board.db"
    store = Store(db)
    owner = store.bootstrap_owner()
    store.close()
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / ("é" * 53)))
    with pytest.raises(BoardError) as refusal:
        with create_server(db, port=0, owner_token=owner):
            pass
    assert refusal.value.code == "socket_path_too_long"


def test_single_listener_per_database(http_board, tmp_path, monkeypatch):
    import os
    # A second state directory and ephemeral port isolate the per-database lock.
    monkeypatch.setenv("BOARD_STATE", str(Path(os.environ["BOARD_STATE"]) / "second"))
    with pytest.raises(BoardError) as refusal:
        with create_server(tmp_path / "board.sqlite", port=0, owner_token=http_board.tokens["owner"]):
            pass
    assert refusal.value.code == "board_running"


def test_tcp_only_advertises_page_reads(http_board):
    reply = http_board.call("OPTIONS", "/", headers=http_board.owner_headers())
    assert reply.status == 405 and reply.headers["Allow"] == "GET"


def test_owner_headers_recovers_from_busy_after_code_exchange(http_board, monkeypatch):
    from agent_board.errors import Busy
    from agent_board.web_workers import LegacyWorkers
    from helpers_server import BoardHTTP

    run = LegacyWorkers.run
    login = BoardHTTP.login
    statuses = []
    delays = []

    async def lose_first_result(self, render, **options):
        result = await run(self, render, **options)
        if not statuses:
            # This is the outcome of a late result: the one-time code was consumed.
            raise Busy()
        return result

    def observed_login(self):
        response = login(self)
        statuses.append(response.status)
        return response

    monkeypatch.setattr(LegacyWorkers, "run", lose_first_result)
    monkeypatch.setattr(BoardHTTP, "login", observed_login)
    monkeypatch.setattr("helpers_server.sleep", delays.append, raising=False)
    headers = http_board.owner_headers()
    assert statuses == [503, 303] and delays == [2]
    assert headers["Origin"] == http_board.origin


def test_admitted_login_delivers_cookie_after_render_deadline(http_board, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from agent_board.auth import RequestAuth

    exchanged = Event()
    release = Event()
    exchange = RequestAuth.exchange

    def slow_exchange(self, code, *, port):
        cookie = exchange(self, code, port=port)
        exchanged.set()
        assert release.wait(MUST_HAPPEN)
        return cookie

    path = http_board.owner_login_path()
    monkeypatch.setattr(RequestAuth, "exchange", slow_exchange)
    monkeypatch.setattr("agent_board.web_workers._RESULT_SECONDS", 0)
    with ThreadPoolExecutor(max_workers=1) as client:
        pending = client.submit(http_board.call, "GET", path)
        try:
            assert exchanged.wait(MUST_HAPPEN)
        finally:
            release.set()
        reply = pending.result(timeout=4)

    assert reply.status == 303
    assert reply.headers["Location"] == "/" and "Set-Cookie" in reply.headers
    cookie = reply.headers["Set-Cookie"].split(";", 1)[0]
    headers = {"Cookie": cookie, "Origin": http_board.origin}
    assert http_board.call("GET", "/api/v1/session", headers=headers).status == 200
    replay = http_board.call("GET", path)
    assert replay.status == 303 and replay.headers["Location"] == "/login-required"
    assert "Set-Cookie" not in replay.headers


def test_login_busy_before_admission_preserves_code(http_board, monkeypatch):
    path = http_board.owner_login_path()
    with monkeypatch.context() as patch:
        patch.setattr("agent_board.web_workers._WAITING", 0)
        busy = http_board.call("GET", path)
    assert busy.status == 503 and busy.headers["Retry-After"] == "2"
    assert "Set-Cookie" not in busy.headers
    reply = http_board.call("GET", path)
    assert reply.status == 303 and reply.headers["Location"] == "/"
    assert "Set-Cookie" in reply.headers
