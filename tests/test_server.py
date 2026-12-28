from contextlib import ExitStack
from http.client import HTTPConnection, HTTPResponse
import json
from queue import Queue
import socket
import sqlite3
from threading import Event, current_thread
from time import monotonic
from urllib.parse import urlsplit

import pytest

from agent_board.errors import InvalidInput
from agent_board.store import Store
from agent_board.store_repo import head
from conftest import BUILDER, COORDINATOR, OWNER, REPLACEMENT, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from waits import MUST_HAPPEN


def test_non_loopback_bind_requires_explicit_test_flag(tmp_path):
    from agent_board.server import create_server

    path = tmp_path / "board.sqlite"
    store = Store(path)
    token = store.bootstrap_owner("claude")
    store.close()
    with pytest.raises(InvalidInput):
        with create_server(path, host="0.0.0.0", port=0, owner_token=token):
            pass
    with create_server(path, host="0.0.0.0", port=0, owner_token=token,
                       allow_non_loopback_for_tests=True) as server:
        assert server.server_address[0] == "0.0.0.0"


def test_body_limit_and_store_message_limit(http_board):
    task, _ = http_board.start()
    path = f"/tasks/{task}/post"
    oversized = {"Content-Length": "65537"}
    reply = http_board.call("POST", path, as_agent=BUILDER, headers=oversized)
    assert (reply.status, reply.data) == (413, {"error": "too_large"})
    reply = http_board.call("GET", "/whoami", as_agent=BUILDER, headers=oversized)
    assert (reply.status, reply.data) == (413, {"error": "too_large"})

    reply = http_board.call("POST", path, as_agent=BUILDER, body={"text": "é" * 8193})
    assert (reply.status, reply.data) == (413, {"error": "too_large"})

    body = json.dumps({"text": "é" * 8192}, ensure_ascii=False).encode()
    body += b" " * (65536 - len(body))
    post = http_board.ok("POST", path, as_agent=BUILDER, body=body)
    assert len(post["data"]["text"].encode()) == 16384


def test_only_task_creation_allows_a_160_kib_request(http_board):
    body = json.dumps(http_board.task_body()).encode().ljust(160 * 1024, b" ")
    reply = http_board.call("POST", "/tasks", as_agent=COORDINATOR, body=body)
    assert reply.status == 200
    assert reply.data["type"] == "task.create"

    too_large = {"error": "too_large"}
    address = urlsplit(http_board.origin)
    for method, path, length in (
        ("POST", "/tasks", len(body) + 1),
        ("POST", "/admin/agents", len(body)),
        ("GET", "/tasks", len(body)),
    ):
        connection = HTTPConnection(address.hostname, address.port, timeout=5)
        try:
            connection.putrequest(method, path)
            connection.putheader("Authorization", "Bearer " + http_board.tokens[OWNER])
            connection.putheader("Content-Length", str(length))
            connection.endheaders()
            response = connection.getresponse()
            assert (response.status, json.loads(response.read())) == (413, too_large)
        finally:
            connection.close()


def test_host_must_be_an_allowed_loopback_authority_with_the_bound_port(http_board):
    port = urlsplit(http_board.origin).port
    for host in ("127.0.0.1", "localhost", "[::1]"):
        reply = http_board.call("GET", "/", unix=False, headers={"Host": f"{host}:{port}"})
        assert reply.status == 303
    for host in (f"other.example:{port}", f"127.0.0.1:{port + 1}", "localhost", f"127.0.0.2:{port}"):
        reply = http_board.call("GET", "/whoami", unix=False, headers={"Host": host})
        assert (reply.status, reply.data) == (400, {"error": "invalid_input"})

    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        for hosts in ([], [f"localhost:{port}", f"127.0.0.1:{port}"]):
            connection.putrequest("GET", "/whoami", skip_host=True)
            connection.putheader("Authorization", "Bearer " + http_board.tokens[BUILDER])
            for host in hosts:
                connection.putheader("Host", host)
            connection.endheaders()
            reply = connection.getresponse()
            assert (reply.status, json.loads(reply.read())) == (400, {"error": "invalid_input"})
    finally:
        connection.close()


def test_storage_failure_returns_json_500_and_logs_only_the_code(http_board, monkeypatch, caplog):
    def storage_failure(*args, **kwargs):
        raise sqlite3.OperationalError("private storage detail")

    monkeypatch.setattr(Store, "create_task", storage_failure)
    reply = http_board.call("POST", "/tasks", as_agent=COORDINATOR, body=http_board.task_body())
    assert (reply.status, reply.data) == (500, {"error": "storage_error"})
    assert caplog.messages == ["storage_error"]


def test_connection_cap_returns_503_and_reuses_released_slots(request, monkeypatch):
    from agent_board import server
    from agent_board.paths import Paths

    # Only the stdlib adapter shares TCP and Unix slots. ASGI has a separate capacity test.
    monkeypatch.setattr(server, "_make_tcp", server._BoardServer)
    monkeypatch.setenv("BOARD_MAX_REQUESTS", "2")
    started = Queue()
    finished = Event()
    original_setup = server._Handler.setup
    original_thread = server._BoardServer.process_request_thread

    def setup(handler):
        original_setup(handler)
        started.put(None)

    def process_request_thread(listener, connection, address):
        try:
            original_thread(listener, connection, address)
        finally:
            finished.set()

    monkeypatch.setattr(server._Handler, "setup", setup)
    monkeypatch.setattr(server._BoardServer, "process_request_thread", process_request_thread)
    board = request.getfixturevalue("http_board")
    port = urlsplit(board.origin).port

    with ExitStack() as sockets:
        active = [sockets.enter_context(socket.create_connection(("127.0.0.1", port), timeout=2))
                  for _ in range(2)]
        for _ in active:
            started.get(timeout=MUST_HAPPEN)
        # Overload is answered at accept time. Sending a request here can race
        # the listener closing the socket before it reads any client bytes.
        with socket.socket(socket.AF_UNIX) as refused:
            refused.settimeout(2)
            refused.connect(str(Paths().socket))
            with HTTPResponse(refused) as reply:
                reply.begin()
                assert (reply.status, json.load(reply)) == (503, {"error": "too_many_connections"})
        assert started.empty()
        active[0].shutdown(socket.SHUT_WR)
        assert finished.wait(MUST_HAPPEN)
        assert board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_slow_request_expires_at_the_overall_deadline(http_board, monkeypatch, phase):
    from agent_board import server

    monkeypatch.setattr(server, "_REQUEST_READ_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(server._Handler, "timeout", 0.5)
    monkeypatch.setattr("agent_board.web_runtime._REQUEST_HEADER_SECONDS", 0.5)
    port = urlsplit(http_board.origin).port
    host = f"Host: 127.0.0.1:{port}\r\n"
    if phase == "headers":
        prefix = f"GET /whoami HTTP/1.1\r\n{host}X-Partial: "
    else:
        token = http_board.tokens[COORDINATOR]
        prefix = f"POST /tasks HTTP/1.1\r\n{host}Authorization: Bearer {token}\r\n"
        prefix += "Content-Length: 256\r\n\r\n"

    from agent_board.paths import Paths
    with socket.socket(socket.AF_UNIX if phase == "body" else socket.AF_INET) as connection:
        connection.settimeout(0.06)
        connection.connect(str(Paths().socket) if phase == "body" else ("127.0.0.1", port))
        if phase == "body":
            prefix = prefix.replace(host, "Host: localhost\r\n")
        connection.sendall(prefix.encode())
        stop = monotonic() + 1.1
        while monotonic() < stop:
            try:
                connection.sendall(b"x")
                assert connection.recv(1) == b""
                return
            except TimeoutError:
                continue
            except (BrokenPipeError, ConnectionResetError):
                return
    pytest.fail(f"Connection stayed open while the {phase} arrived continuously")


def test_request_handlers_run_as_daemon_threads(http_board, monkeypatch):
    threads = Queue()
    original = Store.authenticate

    def lookup(store, token):
        threads.put(current_thread().daemon)
        return original(store, token)

    monkeypatch.setattr(Store, "authenticate", lookup)
    assert http_board.ok("GET", "/whoami", as_agent=BUILDER)["name"] == BUILDER
    assert threads.get(timeout=MUST_HAPPEN) is True


def test_invalid_request_has_only_stable_error_code(http_board, capsys):
    task, _ = http_board.start()
    secret = "test-private-text"
    responses = [
        http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER,
                        body={"text": secret, "actor": OWNER}),
        http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER,
                        body=f'{{"text": "{secret}"'.encode()),
        http_board.call("POST", "/ack", as_agent=BUILDER, body={"event_ids": [7]}),
        http_board.call("GET", "/wait?timeout=NaN", as_agent=BUILDER),
    ]
    for reply in responses:
        assert (reply.status, reply.data) == (400, {"error": "invalid_input"})
    reply = http_board.call("GET", f"/tasks/{task}/{secret}", as_agent=BUILDER)
    assert (reply.status, reply.data) == (404, {"error": "not_found"})
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


def test_claim_check_after_takeover_and_paginated_reads(http_board):
    task = http_board.create()["task_id"]
    claim = http_board.ok("POST", "/claim", as_agent=BUILDER, body={"ready_channel": CHANNEL, "worktree": str(http_board.replacement.parent / "ctx-t2")})
    assert claim["task_id"] == task
    renewed = http_board.ok("POST", f"/tasks/{task}/renew", as_agent=BUILDER, body={"claim_id": claim["id"]})
    assert renewed["id"] == claim["id"]
    http_board.clock.advance(601)
    replacement = http_board.ok("POST", f"/tasks/{task}/takeover", as_agent=REPLACEMENT,
                                body={"from_claim": claim["id"], "worktree": str(http_board.replacement),
                                      "base": head(http_board.repo)})
    assert replacement["agent"] == REPLACEMENT
    reply = http_board.call("POST", f"/tasks/{task}/claim/check", as_agent=BUILDER,
                            body={"claim_id": claim["id"]})
    assert (reply.status, reply.data) == (409, {
        "error": "claim_lost", "agent": REPLACEMENT, "worktree": str(http_board.replacement),
    })
    first = http_board.ok("GET", f"/tasks/{task}/thread?limit=1", as_agent=REVIEWER)["events"]
    assert [event["type"] for event in first] == ["takeover"]
    second = http_board.ok("GET", f"/tasks/{task}/thread?limit=2&before={first[0]['id']}",
                           as_agent=REVIEWER)["events"]
    assert [event["type"] for event in second] == ["state.stale", "claim.lost"]


def test_sample_event_log_over_http(http_board):
    task_create = http_board.create()
    task = task_create["task_id"]
    base = f"/tasks/{task}"
    writes = [task_create]

    def post(path, actor=None, headers=None, **body):
        event = http_board.ok("POST", path, as_agent=actor, headers=headers, body=body)
        writes.append(event)
        return event

    claim = http_board.ok("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))["id"]
    claim_event = http_board.ok("GET", base + "/thread?limit=1", as_agent=COORDINATOR)["events"][0]
    writes.append(claim_event)
    assert http_board.ack(BUILDER, task_create["id"]) == 1
    post(base + "/post", BUILDER, text="Red test written, fails as expected.")
    question = post(base + "/post", BUILDER, text="@coordinator keep last 3 results: per tool or overall?")
    ask = post(base + "/decision/ask", COORDINATOR, question="per tool or overall?",
               recommendation="overall", options=["per tool", "overall"], cause=question["id"], claim_id=claim)
    assert http_board.ack(BUILDER, ask["id"]) == 1

    assert http_board.owner_store("inbox") == []
    answer = http_board.relay(ask["data"]["decision_id"], "overall")
    writes.append(answer)
    initial_commit = http_board.make_commit("Initial change")
    request = post(base + "/review/request", BUILDER, claim_id=claim, commit=initial_commit, cause=answer["id"])
    assert http_board.ack(BUILDER, answer["id"]) == 1

    verdict = post(base + "/review/verdict", REVIEWER, commit=initial_commit, cause=request["id"],
                   result="findings", text="P1 clear.py:88 cancel mid-clear leaves half a note")
    check = http_board.ok("POST", base + "/claim/check", as_agent=BUILDER, body={"claim_id": claim})
    assert check["id"] == claim
    assert http_board.ok("GET", "/wait?timeout=0", as_agent=BUILDER)["entries"] == [verdict]
    fixed_commit = http_board.make_commit("Fix the finding", parent=initial_commit)
    request_body = {"claim_id": claim, "commit": fixed_commit, "cause": verdict["id"]}
    fixed = post(base + "/review/request", BUILDER, **request_body)
    assert http_board.ok("POST", base + "/review/request", as_agent=BUILDER, body=request_body) == fixed
    assert http_board.ack(BUILDER, verdict["id"]) == 1
    card = http_board.ok("GET", base + "/handoff", as_agent=REVIEWER)
    assert (card["review_commit"], card["current_verdict"]) == (fixed_commit, None)
    old_verdict = http_board.call("POST", base + "/review/verdict", as_agent=REVIEWER,
                                  body={"commit": initial_commit, "cause": fixed["id"],
                                        "result": "pass", "text": "Old SHA"})
    assert (old_verdict.status, old_verdict.data) == (409, {"error": "stale_verdict"})
    no_cause = http_board.call("POST", base + "/review/verdict", as_agent=REVIEWER,
                               body={"commit": fixed_commit, "result": "pass", "text": ""})
    assert (no_cause.status, no_cause.data) == (409, {"error": "stale_verdict"})
    passed = post(base + "/review/verdict", REVIEWER, commit=fixed_commit, cause=fixed["id"], result="pass", text="")
    post(base + "/post", COORDINATOR,
         text=f"Passed review at {fixed_commit}. Merge gate (CI, diff) is mine; @owner PR #NNN when ready.")
    merged_commit = http_board.make_commit("Merge the change", parent=fixed_commit)
    post(base + "/done", COORDINATOR, merged=merged_commit, cause=passed["id"])

    events = http_board.ok("GET", base + "/thread", as_agent=REVIEWER)["events"]
    assert writes == events
    assert [int(event["id"][2:]) for event in events] == list(range(1, 13))
    assert [(event["type"], event["state"], set(event["recipients"])) for event in events] == [
        ("task.create", "ready", {BUILDER, REVIEWER}),
        ("claim", "building", {COORDINATOR, REVIEWER}),
        ("post", "building", {COORDINATOR, REVIEWER}),
        ("post", "building", {COORDINATOR, REVIEWER}),
        ("decision.ask", "blocked_owner", {BUILDER, REVIEWER}),
        ("decision.answer", "building", {BUILDER, REVIEWER}),
        ("review.request", "in_review", {COORDINATOR, REVIEWER}),
        ("verdict", "fixing", {COORDINATOR, BUILDER}),
        ("review.request", "in_review", {COORDINATOR, REVIEWER}),
        ("verdict", "passed_review", {COORDINATOR, BUILDER}),
        ("post", "passed_review", {OWNER, BUILDER, REVIEWER}),
        ("task.done", "done", {BUILDER, REVIEWER}),
    ]
    assert answer["cause"] == ask["id"]
    assert http_board.ok("GET", base + "/handoff", as_agent=BUILDER)["state"] == "done"
