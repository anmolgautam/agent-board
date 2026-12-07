"""Check browser request policy on the disposable production listener."""

from urllib.parse import urlsplit

from helpers_server import http_board  # noqa: F401
from test_web import request


def test_listener_refuses_unlisted_authority_with_a_valid_owner_cookie(http_board):
    port = urlsplit(http_board.origin).port
    cookie = {"Cookie": http_board.owner_headers()["Cookie"]}
    status, _, page = request(http_board, "/legacy", headers={**cookie, "Host": f"localhost:{port}"})
    assert status == 200
    assert "<h1>Overview</h1>" in page

    # The socket connects to the fixture's numeric loopback address in each case.
    for authority in (f"board.example.invalid:{port}", "localhost:0"):
        status, headers, data = request(http_board, "/legacy", headers={**cookie, "Host": authority})
        assert (status, data) == (400, '{"error":{"code":"invalid_host","message":"Invalid request."}}')
        assert headers["Location"] is None
        assert headers["Access-Control-Allow-Origin"] is None


def test_listener_cross_site_navigation_keeps_the_owner_cookie_requirement(http_board):
    task = http_board.create()["task_id"]
    path = f"/legacy/tasks/{task}"
    navigation = {
        "Sec-Fetch-Site": "cross-site",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Dest": "document",
    }
    status, headers, data = request(http_board, path, headers=navigation)
    assert (status, headers["Location"], data) == (303, "/login-required", "")

    cookie = {"Cookie": http_board.owner_headers()["Cookie"]}
    status, _, page = request(http_board, path, headers={**navigation, **cookie})
    assert status == 200
    assert 'id="task"' in page

    subresource = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}
    status, headers, data = request(http_board, path, headers={**subresource, **cookie})
    assert (status, data) == (403, '{"error":{"code":"not_allowed","message":"Request is not allowed."}}')
    assert headers["Access-Control-Allow-Origin"] is None


def test_listener_query_limit_applies_before_owner_code_exchange(http_board):
    boundary = "/login?code=" + "x" * (2048 - len("code="))
    status, headers, data = request(http_board, boundary)
    assert (status, headers["Location"], data) == (303, "/login-required", "")

    status, headers, data = request(http_board, boundary + "x")
    assert (status, data) == (400, '{"error":{"code":"invalid_input","message":"Invalid request."}}')
    assert headers["Location"] is None
    assert headers["Set-Cookie"] is None
