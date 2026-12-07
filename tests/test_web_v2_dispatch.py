import asyncio
import json

import pytest
from starlette.exceptions import HTTPException
from starlette.requests import Request

from agent_board.web_api import _error


@pytest.mark.parametrize(("status", "code"), [
    (400, "invalid_input"), (401, "unauthorized"), (403, "not_allowed"),
    (406, "not_acceptable"), (413, "response_too_large"), (418, "invalid_input"),
    (503, "unavailable"), (502, "internal_error"),
])
def test_framework_errors_have_static_codes(status, code):
    response = asyncio.run(_error(Request({"type": "http"}), HTTPException(status, "private detail")))
    assert json.loads(response.body)["error"]["code"] == code
    assert b"private detail" not in response.body


def test_dispatch_preserves_scope_and_separates_version_prefix():
    from agent_board.web_api import dispatch

    received = []

    def recorder(name):
        async def app(scope, receive, send):
            received.append((name, scope))
        return app

    app = dispatch(recorder("legacy"), recorder("api"))
    for path, destination in [
        ("/api/v1", "api"), ("/api/v1/", "api"), ("/api/v1/session", "api"),
        ("/api/v10", "legacy"), ("/api/v1-other", "legacy"), ("/", "legacy"),
    ]:
        scope = {"type": "http", "path": path}
        asyncio.run(app(scope, None, None))
        assert received[-1] == (destination, scope)
        assert received[-1][1] is scope
        assert scope["path"] == path
    asyncio.run(app({"type": "lifespan"}, None, None))
    assert received[-1][0] == "legacy"


def test_session_accepts_an_owner_dependency_override_once():
    from types import SimpleNamespace

    from agent_board.web_api import create_api_app
    from agent_board.web_api.context import owner_context

    calls = []
    messages = []

    async def owner():
        calls.append("owner")
        return SimpleNamespace(generation="test")

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message)

    app = create_api_app()
    app.dependency_overrides[owner_context] = owner
    scope = {
        "type": "http", "method": "GET", "path": "/api/v1/session",
        "headers": [], "query_string": b"", "scheme": "http",
    }
    asyncio.run(app(scope, receive, send))
    assert calls == ["owner"]
    assert messages[0]["status"] == 200
    assert json.loads(messages[1]["body"]) == {"authenticated": True, "generation": "test"}
