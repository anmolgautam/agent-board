"""Exercise owner opening with synthetic credentials and isolated listeners."""

from contextlib import closing
from email.message import Message
from http.cookies import SimpleCookie
import stat
from urllib.parse import urlencode

import pytest

from agent_board.auth import RequestAuth, Unauthorized
from agent_board.client import UnixConnection
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.store import Store
from conftest import BUILDER, OWNER
from helpers_server import http_board
from test_web import request


def _owner_headers(token):
    return {"Authorization": f"Owner {token}"}


@pytest.mark.parametrize("override", [None, 32_000_000])
def test_owner_open_uses_the_owner_token_on_the_unix_listener(request, monkeypatch, override):
    if override is None:
        monkeypatch.delenv("BOARD_ATTACHMENT_QUOTA_BYTES", raising=False)
    else:
        monkeypatch.setenv("BOARD_ATTACHMENT_QUOTA_BYTES", str(override))
    http_board = request.getfixturevalue("http_board")
    headers = _owner_headers(http_board.tokens[OWNER])
    reply = http_board.call("POST", "/owner/open", headers=headers, unix=True)
    assert reply.status == 200
    assert set(reply.data) == {"origin", "code", "attachment_quota_bytes"}
    assert reply.data["attachment_quota_bytes"] == (override if override is not None else 1_000_000_000)
    assert reply.data["code"]
    assert reply.data["origin"] == http_board.origin


def test_owner_open_is_unavailable_on_the_browser_listener(http_board):
    headers = _owner_headers(http_board.tokens[OWNER])
    assert http_board.call("POST", "/owner/open", headers=headers, unix=False).status == 403


def test_owner_open_requires_owner_proof_and_legacy_issuer_is_removed(http_board):
    for options in ({}, {"as_agent": BUILDER}):
        denied = http_board.call("POST", "/owner/open", unix=True, **options)
        assert (denied.status, denied.data) == (401, {"error": "unauthorized"})
    removed = http_board.call("POST", "/owner-login", unix=True, headers=_owner_headers(http_board.tokens[OWNER]))
    assert (removed.status, removed.data) == (
        404, {"error": "not_found", "login_hint": "Owner: run board open in your own terminal."},
    )
    assert http_board.call("POST", "/owner-login", unix=False).status == 403


def test_owner_token_can_stop_the_isolated_board(http_board):
    reply = http_board.call("POST", "/down", headers=_owner_headers(http_board.tokens[OWNER]), unix=True)
    assert (reply.status, reply.data) == (200, {"stopped": True})


def test_down_refuses_invalid_owner_proof_and_keeps_serving(http_board):
    wrong = http_board.call("POST", "/down", headers=_owner_headers("invalid-test-proof"), unix=True)
    assert (wrong.status, wrong.data) == (401, {"error": "unauthorized"})
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER

    invalid_agent = http_board.call("POST", "/down", headers={"Authorization": "Bearer invalid-test-proof"}, unix=True)
    assert (invalid_agent.status, invalid_agent.data) == (401, {"error": "unauthorized"})
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER

    member = http_board.call("POST", "/down", as_agent=BUILDER)
    assert (member.status, member.data) == (403, {"error": "not_allowed"})
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER

    with closing(UnixConnection(Paths().socket, timeout=5)) as connection:
        connection.putrequest("POST", "/down")
        connection.putheader("Authorization", _owner_headers(http_board.tokens[OWNER])["Authorization"])
        connection.putheader("Authorization", _owner_headers("invalid-test-proof")["Authorization"])
        connection.endheaders()
        with connection.getresponse() as refused:
            assert refused.status == 401
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER


def test_login_required_points_to_board_open(http_board):
    status, _, html = request(http_board, "/login-required")
    assert status == 200
    assert "Run <code>board open</code> in your terminal." in html


def test_code_exchange_uses_generic_refusal_and_never_echoes_credentials(http_board, capsys, caplog):
    owner_token = http_board.tokens[OWNER]
    opened = http_board.ok("POST", "/owner/open", headers=_owner_headers(owner_token), unix=True)
    code = opened["code"]
    route = f"/login?{urlencode({'code': code})}"
    wrong = http_board.call("GET", f"/login?{urlencode({'code': 'wrong-code'})}")
    signed_in = http_board.call("GET", route)
    reused = http_board.call("GET", route)
    expired_code = http_board.ok("POST", "/owner/open", headers=_owner_headers(owner_token), unix=True)["code"]
    http_board.clock.advance(60)
    expired = http_board.call("GET", "/login?" + urlencode({"code": expired_code}))
    assert (signed_in.status, signed_in.headers["Location"]) == (303, "/")
    assert signed_in.headers["Referrer-Policy"] == "no-referrer"
    malformed = http_board.call("GET", "/login?code=a&code=b")
    missing = http_board.call("GET", "/login")
    legacy = http_board.call("GET", "/login?key=retired")
    for refusal in (wrong, reused, expired, malformed, missing, legacy):
        assert (refusal.status, refusal.data) == (303, {})
        assert refusal.headers["Location"] == "/login-required"
        assert refusal.headers["Set-Cookie"] is None
        assert refusal.headers["Cache-Control"] == "no-store"
        assert refusal.headers["Referrer-Policy"] == "no-referrer"
    cookie = SimpleCookie(signed_in.headers["Set-Cookie"])
    session = next(iter(cookie.values())).value
    values = (owner_token, code, expired_code, session)
    assert not any(value in str((signed_in.data, wrong.data, reused.data, expired.data)) for value in values)
    output = capsys.readouterr()
    assert not any(value in output.out + output.err + caplog.text for value in values)


@pytest.fixture
def local_auth(tmp_path):
    paths = Paths()
    assert paths.owner_token() is None
    clock = FakeClock(100)
    with closing(Store(tmp_path / "auth.sqlite", clock=clock)) as store:
        token = store.bootstrap_owner()
        paths.save_owner_token(token)
        yield RequestAuth(store, token, paths=paths), store, clock, paths, token


def _cookie_headers(cookie):
    headers = Message()
    headers["Cookie"] = cookie.split(";", 1)[0]
    return headers


def test_code_expires_at_sixty_seconds(local_auth):
    auth, _, clock, _, token = local_auth
    code = auth.open(token)
    clock.advance(59)
    assert auth.exchange(code, port=7400)
    next_code = auth.open(token)
    clock.advance(60)
    with pytest.raises(Unauthorized):
        auth.exchange(next_code, port=7400)


def test_browser_cookie_expires_on_the_server_at_thirty_days(local_auth):
    auth, store, clock, paths, token = local_auth
    headers = _cookie_headers(auth.exchange(auth.open(token), port=7400))
    clock.advance(30 * 24 * 60 * 60 - 1)
    assert auth.browser_owner(headers, 7400).name == OWNER

    clock.advance(1)
    with pytest.raises(Unauthorized):
        auth.browser_owner(headers, 7400)
    restarted = RequestAuth(store, token, paths=paths)
    with pytest.raises(Unauthorized):
        restarted.browser_owner(headers, 7400)


def test_sixth_browser_evicts_first_and_cookie_survives_restart(local_auth):
    auth, store, clock, paths, token = local_auth
    cookies = []
    for _ in range(6):
        cookies.append(auth.exchange(auth.open(token), port=7400))
        clock.advance(1)
    name = "board_owner_7400"
    cookie = SimpleCookie(cookies[-1])[name]
    assert {key: value for key, value in cookie.items() if value} == {
        "path": "/", "max-age": "2592000", "httponly": True, "samesite": "Strict",
    }
    saved = paths.home / "tokens" / "owner-cookies"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert all(SimpleCookie(value)[name].value not in saved.read_text() for value in cookies)
    restarted = RequestAuth(store, token, paths=paths)
    with pytest.raises(Unauthorized):
        restarted.browser_owner(_cookie_headers(cookies[0]), 7400)
    for value in cookies[1:]:
        assert restarted.browser_owner(_cookie_headers(value), 7400).name == OWNER


def test_rotation_invalidates_all_browser_sessions_and_pending_code(local_auth):
    auth, store, _, paths, token = local_auth
    cookies = [
        _cookie_headers(auth.exchange(auth.open(token), port=7400))
        for _ in range(2)
    ]
    pending = auth.open(token)
    replacement = auth.open(token, rotate=True)
    new_token = paths.owner_token()
    assert new_token and new_token != token
    restarted = RequestAuth(store, new_token, paths=paths)
    for instance in (auth, restarted):
        with pytest.raises(Unauthorized):
            instance.open(token)
        for headers in cookies:
            with pytest.raises(Unauthorized):
                instance.browser_owner(headers, 7400)
    with pytest.raises(Unauthorized):
        auth.exchange(pending, port=7400)
    assert auth.browser_owner(_cookie_headers(auth.exchange(replacement, port=7400)), 7400).name == OWNER


def test_rotated_browser_key_rejects_cookie_from_stale_file(local_auth):
    auth, store, _, paths, token = local_auth
    old_cookie = _cookie_headers(auth.exchange(auth.open(token), port=7400))
    assert auth.browser_owner(old_cookie, 7400).name == OWNER
    stale_record = paths.owner_cookies()
    assert stale_record is not None

    auth.open(token, rotate=True)
    replacement = paths.owner_token()
    assert replacement is not None and replacement != token
    assert paths.pending_owner() is None

    # Model an old copy of the private cookie file surviving cleanup.
    paths.save_owner_cookies(stale_record)
    restarted = RequestAuth(store, replacement, paths=paths)
    assert paths.owner_cookies() == stale_record
    with pytest.raises(Unauthorized):
        restarted.browser_owner(old_cookie, 7400)
    current_cookie = _cookie_headers(restarted.exchange(restarted.open(replacement), port=7400))
    assert restarted.browser_owner(current_cookie, 7400).name == OWNER
