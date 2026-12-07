from urllib.parse import urlsplit

from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401


def test_identity_and_admin_roles(http_board):
    headers = {"Authorization": "Bearer unknown"}
    reply = http_board.call("GET", "/whoami", headers=headers, unix=True)
    assert (reply.status, reply.data) == (401, {"error": "unauthorized"})
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER

    agent = {"name": "new-reviewer", "kind": "claude", "channels": [CHANNEL]}
    for actor in (BUILDER, COORDINATOR):
        reply = http_board.call("POST", "/admin/agents", as_agent=actor, body=agent)
        assert (reply.status, reply.data) == (404, {"error": "not_found"})

    rejected = http_board.call("POST", "/tasks", as_agent=BUILDER, body=http_board.task_body())
    assert (rejected.status, rejected.data) == (403, {"error": "not_allowed"})
    task = http_board.create()
    assert task["author"] == COORDINATOR

    reply = http_board.call("POST", "/ack", as_agent=OBSERVER, body={"event_ids": [task["id"]]})
    assert (reply.status, reply.data) == (200, {"acked": 0, "skipped": 1})
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)["entries"] == [task]

    repository = Repository.inspect(http_board.repo)
    reply = http_board.call(
        "POST", "/join", as_agent=BUILDER,
        body=dict(agent, helper=True, joined_by=OWNER, repo=repository.root, git_dir=repository.git_dir),
    )
    assert (reply.status, reply.data) == (400, {"error": "invalid_input"})


def test_owner_writes_require_cookie_and_exact_origin(http_board):
    task, claim = http_board.start()
    ask = http_board.question(task, claim)
    route = "/decisions/" + ask["data"]["decision_id"] + "/answer"
    body = {"answer": "overall"}
    headers = http_board.owner_headers()

    for invalid in (
        {"Origin": http_board.origin},
        {"Cookie": headers["Cookie"]},
        dict(headers, Origin="https://other.example"),
        dict(headers, Origin=http_board.origin + ".other.example"),
    ):
        reply = http_board.call("POST", route, body=body, headers=invalid)
        assert reply.status in (401, 403)
    reply = http_board.call("POST", route, as_agent=OWNER, body=body, unix=False)
    assert (reply.status, reply.data) == (403, {"error": "not_allowed"})
    reply = http_board.call("POST", "/tasks", as_agent=OWNER, body=http_board.task_body(),
                            headers={"Origin": http_board.origin}, unix=False)
    assert (reply.status, reply.data) == (403, {"error": "not_allowed"})
    card = http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=BUILDER)
    assert card["state"] == "blocked_owner"
    assert http_board.call("POST", route, body=body, headers=headers).status == 403
    assert http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=BUILDER) == card


def test_owner_login_is_single_use_and_cookie_is_private(http_board, capsys):
    path = http_board.owner_login_path()
    response = http_board.call("GET", path)
    assert response.status == 303
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert "Path=/" in cookie
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert http_board.tokens[OWNER] not in path

    headers = {"Cookie": cookie.split(";", 1)[0]}
    assert http_board.call("GET", "/whoami", headers=headers).status == 403
    reply = http_board.call("GET", path)
    assert (reply.status, reply.data) == (303, {})
    assert reply.headers["Location"] == "/login-required"
    assert reply.headers["Set-Cookie"] is None
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""



def test_owner_session_cookie_name_includes_the_bound_port(http_board):
    name = http_board.login().headers["Set-Cookie"].split("=", 1)[0]
    assert name == f"board_owner_{urlsplit(http_board.origin).port}"


def test_owner_session_secret_is_refused_as_a_bearer_token(http_board):
    cookie = http_board.login().headers["Set-Cookie"].split(";", 1)[0]
    _, session = cookie.split("=", 1)
    reply = http_board.call("POST", "/admin/agents", headers={"Authorization": f"Bearer {session}"},
                            body={"name": "new-agent", "kind": "claude"}, unix=True)
    status = reply.status
    assert status == 401
    assert reply.data == {"error": "unauthorized"}


def test_owner_bearer_token_is_refused_as_a_session_cookie(http_board):
    name = http_board.login().headers["Set-Cookie"].split("=", 1)[0]
    reply = http_board.call("GET", "/", headers={"Cookie": f"{name}={http_board.tokens[OWNER]}"})
    assert reply.status == 303 and reply.headers["Location"] == "/login-required"


def test_owner_login_redirects_to_root(http_board):
    reply = http_board.login()
    assert reply.status == 303
    assert reply.headers["Location"] == "/"
    assert reply.headers["Content-Length"] == "0"
