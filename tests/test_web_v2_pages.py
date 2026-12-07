"""Legacy browser page behavior on a disposable ASGI listener."""

from collections.abc import Callable, Iterator
from contextlib import closing
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from urllib.parse import urlencode

import pytest
from starlette.concurrency import run_in_threadpool

from agent_board import web
from agent_board.auth import RequestAuth
from agent_board.clock import FakeClock
from agent_board.errors import Busy
from agent_board.server import BoardService, _AsgiServer
from agent_board.store import Store
from agent_board.web_runtime import WebRuntime


@pytest.fixture
def legacy_pages(tmp_path, request) -> Iterator[tuple[BoardService, Callable[[], str], str, str]]:
    from agent_board.web_legacy import create_legacy_app

    clock = FakeClock(100)
    with closing(Store(tmp_path / "legacy.sqlite", clock=clock)) as store:
        token = store.bootstrap_owner(channels=["#legacy"])
        store.join("legacy-lead", "claude", channels=["#legacy"])
        store.lead_take("legacy-lead", "#legacy")
        task = store.create_task("legacy-lead", "#legacy", "Read the legacy page").task_id
        room = store.sidebar_rooms(["#legacy"])["#legacy"]
        auth = RequestAuth(store, token)
        with _AsgiServer("127.0.0.1", 0, store, auth, clock=clock) as service:
            run_legacy = getattr(request, "param", run_in_threadpool)
            runtime = WebRuntime(service.socket, create_legacy_app(service, run_legacy=run_legacy))
            runtime.start()

            def open_code() -> str:
                return auth.open(token)

            try:
                yield service, open_code, task, room
            finally:
                runtime.request_stop()
                assert runtime.wait_closed()


def _request(service, path, *, method="GET", cookies=()):
    with closing(HTTPConnection("127.0.0.1", service.port, timeout=5)) as connection:
        connection.putrequest(method, path)
        for cookie in cookies:
            connection.putheader("Cookie", cookie)
        if method == "POST":
            connection.putheader("Content-Length", "0")
        connection.endheaders()
        response = connection.getresponse()
        return response.status, response.headers, response.read()


def _assert_html(reply, status, expected):
    actual, headers, body = reply
    assert (actual, body) == (status, expected.encode("utf-8"))
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    for name, value in web.SECURITY_HEADERS.items():
        assert headers[name] == value


def test_legacy_login_and_owner_pages_render_the_existing_html(legacy_pages):
    service, open_code, task, room = legacy_pages
    _assert_html(_request(service, "/login-required"), 200, web.login_required())
    for path in ("/", f"/tasks/{task}", f"/rooms/{room}"):
        status, headers, body = _request(service, path)
        assert (status, headers["Location"], body) == (303, "/login-required", b"")

    query = urlencode({"code": open_code()})
    status, headers, body = _request(service, f"/login?{query}")
    assert (status, headers["Location"], body) == (303, "/", b"")
    cookie_name = f"board_owner_{service.port}"
    cookie = SimpleCookie(headers["Set-Cookie"])[cookie_name]
    assert cookie["httponly"] and cookie["samesite"] == "Strict"
    assert cookie["path"] == "/" and cookie["max-age"] == str(30 * 24 * 60 * 60)
    cookies = ("example=1", f"{cookie_name}={cookie.value}")

    _assert_html(_request(service, "/", cookies=cookies), 200,
                 web.inbox(service.store, service.task_lists, ("#legacy",)))
    for path, item, full in (
        (f"/tasks/{task}", task, False),
        (f"/tasks/{task}?full=1", task, True),
    ):
        _assert_html(_request(service, path, cookies=cookies), 200,
                     web.thread(service.store, item, service.task_lists, full=full))


@pytest.mark.parametrize("path", ["/login", "/login?key=retired", "/login?code=wrong", "/login?code=a&code=b", "/login?code"])
def test_legacy_invalid_login_uses_empty_redirect(legacy_pages, path):
    service, _, _, _ = legacy_pages
    status, headers, body = _request(service, path)
    assert (status, headers["Location"], body) == (303, "/login-required", b"")
    assert headers["Set-Cookie"] is None
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"


def test_legacy_route_errors_keep_status_body_and_query_validation(legacy_pages):
    service, open_code, task, room = legacy_pages
    cookie = service.auth.exchange(open_code(), port=service.port).split(";", 1)[0]
    cookies = (cookie,)
    # D-89 tracks fixing the incumbent task-only room renderer after S0b.
    _assert_html(_request(service, f"/rooms/{room}", cookies=cookies), 409, web.task_error(missing=False))
    _assert_html(_request(service, f"/rooms/{task}", cookies=cookies), 400, web.task_error(missing=False))
    _assert_html(_request(service, "/tasks/T99999", cookies=cookies), 404, web.task_error(missing=True))
    for path in ("/?full=1", "/login-required?code=unexpected", f"/tasks/{task}?before=e-1", f"/tasks/{task}?full=1&before="):
        status, headers, body = _request(service, path, cookies=cookies)
        assert (status, headers["Content-Type"], body) == (400, "application/json", b'{"error":"invalid_input"}')

    status, headers, body = _request(service, f"/tasks/{task}/", cookies=cookies)
    assert (status, headers["Location"], body) == (400, None, b'{"error":"invalid_input"}')

    for path, method in (("/tasks", "GET"), ("/owner/open", "POST")):
        status, headers, body = _request(service, path, method=method, cookies=cookies)
        assert (status, headers["Location"], body) == (403, None, b'{"error":"not_allowed"}')
    status, headers, body = _request(service, "/", method="HEAD", cookies=cookies)
    assert (status, headers["Allow"], body) == (405, "GET", b"")


async def _busy(_render):
    raise Busy()


@pytest.mark.parametrize("legacy_pages", [_busy], indirect=True)
def test_busy_legacy_worker_has_no_partial_page(legacy_pages):
    service, _, _, _ = legacy_pages
    status, headers, body = _request(service, "/login-required")
    assert (status, headers["Retry-After"], body) == (503, "2", b'{"error":{"code":"busy","message":"Try again shortly."}}')
    status, headers, body = _request(service, "/whoami")
    assert (status, headers["Retry-After"], body) == (503, "2", b'{"error":"busy"}')
