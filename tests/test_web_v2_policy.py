from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_board.errors import Busy
from agent_board.web_legacy import create_legacy_app
from agent_board.web_policy import RequestPolicy
from waits import MUST_HAPPEN


_PORT = 7400
_HOST = [(b"host", b"127.0.0.1:7400")]
_SCOPE = {"type": "http", "path": "/", "method": "GET", "scheme": "http", "query_string": b""}
_SERVICE = SimpleNamespace(port=_PORT, allowed_hosts=frozenset({"127.0.0.1:7400", "localhost:7400", "[::1]:7400"}))


async def _receive() -> Message:
    pytest.fail("The policy or route read a request body")


async def _route(scope: Scope, receive: Receive, send: Send) -> None:
    await send({"type": "http.response.start", "status": 204, "headers": [(b"content-security-policy", b"legacy-csp")]})
    await send({"type": "http.response.body", "body": b""})


def _request(headers: list[tuple[bytes, bytes]], *, app: ASGIApp = _route, **scope: object) -> tuple[int, dict[bytes, bytes], bytes]:
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    app = RequestPolicy(app, service=_SERVICE)
    asyncio.run(app({**_SCOPE, **scope, "headers": headers}, _receive, send))
    return messages[0]["status"], dict(messages[0]["headers"]), messages[1]["body"]


@pytest.mark.parametrize(
    "headers",
    [[], _HOST * 2, [(b"host", b"outside.example:7400")], [(b"host", b"localhost:7401")], [(b"host", b"127.0.0.1")]],
)
def test_requires_one_allowed_authority_on_the_actual_port(headers: list[tuple[bytes, bytes]]) -> None:
    status, _, body = _request(headers, path="/health")
    assert status == 400
    assert b"outside.example" not in body


@pytest.mark.parametrize("authority", [b"127.0.0.1:7400", b"LOCALHOST:7400", b"[::1]:7400"])
def test_normalizes_supported_loopback_authorities(authority: bytes) -> None:
    status, headers, _ = _request([(b"host", authority), (b"origin", b"http://" + authority)])
    assert status == 204
    assert headers[b"cache-control"] == b"no-store"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"referrer-policy"] == b"no-referrer"
    assert headers[b"content-security-policy"] == b"legacy-csp"
    assert b"access-control-allow-origin" not in headers


@pytest.mark.parametrize(
    "origin",
    [b"null", b"http://outside.example:7400", b"http://localhost:7400", b"https://127.0.0.1:7400", b"http://127.0.0.1:7400/"],
)
def test_rejects_any_nonmatching_origin(origin: bytes) -> None:
    status, headers, body = _request(
        [*_HOST, (b"origin", origin), (b"x-forwarded-host", b"localhost:7400"), (b"x-forwarded-proto", b"https")],
    )
    assert status == 403
    assert origin not in body
    assert b"access-control-allow-origin" not in headers


@pytest.mark.parametrize("site", [b"cross-site", b"same-site"])
@pytest.mark.parametrize("path", ["/", "/tasks/T1", "/rooms/general", "/login-required"])
def test_top_level_navigation_is_passed_to_the_owner_routes(site: bytes, path: str) -> None:
    status, _, _ = _request(
        [*_HOST, (b"sec-fetch-site", site), (b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document")],
        path=path,
    )
    assert status == 204


@pytest.mark.parametrize(
    ("path", "mode", "dest"),
    [
        ("/", b"cors", b"empty"),
        ("/tasks/T1", b"navigate", b"iframe"),
        ("/api/v1/overview", b"navigate", b"document"),
        ("/api/v1/stream", b"cors", b"empty"),
        ("/assets/main.js", b"no-cors", b"script"),
        ("/login", b"navigate", b"document"),
    ],
)
def test_cross_site_fetch_is_denied_on_strict_routes_or_outside_document_navigation(path: str, mode: bytes, dest: bytes) -> None:
    status, _, _ = _request(
        [*_HOST, (b"sec-fetch-site", b"cross-site"), (b"sec-fetch-mode", mode), (b"sec-fetch-dest", dest)],
        path=path,
    )
    assert status == 403


def test_terminal_exchange_accepts_direct_navigation() -> None:
    status, _, _ = _request(
        [*_HOST, (b"sec-fetch-site", b"none"), (b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document")],
        path="/login",
    )
    assert status == 204


def test_query_limit_counts_raw_bytes_before_routes() -> None:
    assert _request(_HOST, query_string=b"x" * 2048)[0] == 204
    status, _, body = _request(_HOST, path="/login", query_string=b"x" * 2049)
    assert status == 400
    assert b"x" * 20 not in body


@pytest.mark.parametrize(
    "framing",
    [
        [(b"content-length", b"1")],
        [(b"content-length", b"0"), (b"content-length", b"0")],
        [(b"content-length", b"unknown")],
        [(b"transfer-encoding", b"chunked")],
    ],
)
def test_invalid_get_body_framing_stops_before_routes(framing: list[tuple[bytes, bytes]]) -> None:
    assert _request([*_HOST, *framing])[0] == 400


def test_zero_get_body_length_remains_compatible() -> None:
    assert _request([*_HOST, (b"content-length", b"000")])[0] == 204


def test_denial_logs_omit_request_fields(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    status, _, body = _request(
        [*_HOST, (b"origin", b"http://origin-marker.example"), (b"cookie", b"cookie-marker")],
        path="/path-marker",
        query_string=b"query-marker",
    )
    assert status == 403
    assert json.loads(body)["error"]
    assert "web_request_denied" in caplog.text
    assert "marker" not in caplog.text


@pytest.mark.parametrize("site", [b"same-site", b"same-origin"])
def test_login_rejects_other_metadata_sites(site: bytes) -> None:
    status, _, body = _request([*_HOST, (b"sec-fetch-site", site)], path="/login")
    assert status == 403
    assert json.loads(body) == {"error": {"code": "not_allowed", "message": "Request is not allowed."}}


def test_head_can_navigate_but_post_cannot() -> None:
    metadata = [(b"sec-fetch-site", b"cross-site"), (b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document")]
    assert _request([*_HOST, *metadata], method="HEAD")[0] == 204
    assert _request([*_HOST, *metadata], method="POST")[0] == 403


def test_untrusted_authority_is_rejected_even_with_loopback_forwarded_headers() -> None:
    status, _, body = _request(
        [(b"host", b"outside.example:7400"), (b"x-forwarded-host", b"127.0.0.1:7400")],
        path="/health",
    )
    assert status == 400
    assert json.loads(body) == {"error": {"code": "invalid_host", "message": "Invalid request."}}


def test_websocket_upgrade_does_not_reach_a_route() -> None:
    assert _request([*_HOST, (b"upgrade", b"websocket")])[0] == 400


def test_admission_has_a_retry_response_and_restores_capacity() -> None:
    async def run() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        in_route = 0

        async def held_route(scope: Scope, receive: Receive, send: Send) -> None:
            nonlocal in_route
            in_route += 1
            if in_route == 64:
                entered.set()
            await release.wait()
            await _route(scope, receive, send)

        app = RequestPolicy(held_route, service=_SERVICE)

        async def request() -> Message:
            messages: list[Message] = []

            async def send(message: Message) -> None:
                messages.append(message)

            await app({**_SCOPE, "headers": _HOST}, _receive, send)
            return messages[0]

        admitted = [asyncio.create_task(request()) for _ in range(64)]
        try:
            await entered.wait()
            response = await request()
            assert response["status"] == 503
            assert dict(response["headers"])[b"retry-after"] == b"2"
            assert in_route == 64
        finally:
            release.set()
            await asyncio.gather(*admitted)
        assert (await request())["status"] == 204

    asyncio.run(asyncio.wait_for(run(), timeout=MUST_HAPPEN))


@pytest.mark.parametrize("path", ["/whoami", "/tasks/T1/post", "/admin/agents"])
def test_agent_paths_keep_flat_protocol_denials(path: str) -> None:
    status, _, body = _request([], path=path)
    assert status == 400
    assert json.loads(body) == {"error": "invalid_input"}


@pytest.mark.parametrize("path", ["/login", "/", "/rooms/general", "/api/v1/overview"])
def test_browser_and_versioned_api_paths_use_policy_error_shape(path: str) -> None:
    status, _, body = _request([], path=path)
    assert status == 400
    assert json.loads(body) == {"error": {"code": "invalid_host", "message": "Invalid request."}}


def test_duplicate_origin_is_denied() -> None:
    origin = (b"origin", b"http://127.0.0.1:7400")
    assert _request([*_HOST, origin, origin])[0] == 403


@pytest.mark.parametrize(
    ("path", "raw_path"),
    [
        ("//login", b"//login"),
        ("///login", b"///login"),
        ("/./login", b"/./login"),
        ("/tasks/../login", b"/tasks/../login"),
        ("//login", b"/%2Flogin"),
        ("/tasks/T1", b"/tasks%2fT1"),
        ("/tasks/T1/", b"/tasks/T1/"),
        ("/login/", b"/login/"),
        ("/tasks//T1", b"/tasks//T1"),
    ],
)
def test_noncanonical_paths_are_refused_before_routes(path: str, raw_path: bytes) -> None:
    status, _, _ = _request([*_HOST, (b"sec-fetch-site", b"same-origin")], path=path, raw_path=raw_path)
    assert status == 400


def test_canonical_document_path_keeps_navigation_behavior() -> None:
    status, _, _ = _request(
        [*_HOST, (b"sec-fetch-site", b"cross-site"), (b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document")],
        path="/tasks/T1",
        raw_path=b"/tasks/T1",
    )
    assert status == 204



@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("/login-required", {"code": "busy", "message": "Try again shortly."}),
        ("/whoami", "busy"),
    ],
)
def test_legacy_worker_busy_uses_the_route_error_shape(path: str, error: object) -> None:
    async def busy_worker(_render: object) -> None:
        raise Busy()

    app = create_legacy_app(_SERVICE, run_legacy=busy_worker)
    status, headers, body = _request(_HOST, app=app, path=path)
    assert (status, headers[b"retry-after"], json.loads(body)) == (503, b"2", {"error": error})
