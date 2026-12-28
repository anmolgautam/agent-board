from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field
from contextlib import closing
from http.client import HTTPConnection, HTTPMessage
import json
from pathlib import Path
import queue
import subprocess
from threading import Thread
from time import sleep
from urllib.parse import urlencode, urlsplit

import pytest

from agent_board.client import UnixConnection
from agent_board.paths import Paths
from agent_board.clock import FakeClock
from agent_board.store import Store
from agent_board.store_repo import Repository
from agent_board.web_startup import OWNER_READY_SECONDS
from conftest import BUILDER, COORDINATOR, OBSERVER, OWNER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git, legacy_channels
from waits import MUST_HAPPEN


CHANNEL = "#ctx-fix"


@dataclass
class Response:
    status: int
    data: dict
    headers: HTTPMessage


@dataclass
class BoardHTTP:
    origin: str
    tokens: dict[str, str] = field(repr=False)
    clock: FakeClock
    replacement: Path

    database: Path
    repo: Path
    primary_task: str | None = None

    def owner_store(self, operation, *args):
        with closing(Store(self.database, clock=self.clock)) as store:
            result = getattr(store, operation)(OWNER, *args)
            return [json.loads(json.dumps(asdict(item))) for item in result]

    def relay(self, decision_id, text):
        return self.ok("POST", f"/decisions/{decision_id}/answer", as_agent=COORDINATOR,
                       body={"relayed": text})

    def take_coordinator(self, channel):
        return self.ok("POST", "/coordinator/take", as_agent=COORDINATOR, body={"channel": channel})

    def claim_body(self, task):
        if self.primary_task is None:
            self.primary_task = task
        root = self.replacement.parent / ("ctx-t2" if task == self.primary_task else task)
        if not root.exists():
            add_worktree(self.repo, root)
        return {"task_id": task, "worktree": str(root)}

    def make_commit(self, message: str, *, parent: str = "HEAD") -> str:
        """Write a commit with its parent's tree without moving a ref or checkout."""
        git = ["git", "-C", str(self.repo)]
        tree = subprocess.check_output([*git, "rev-parse", f"{parent}^{{tree}}"], text=True, timeout=5).strip()
        return subprocess.check_output(
            [*git, "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid",
             "commit-tree", tree, "-p", parent, "-m", message],
            text=True, timeout=5,
        ).strip()

    def call(self, method, path, *, as_agent=None, body=None, headers=None, unix=None):
        address = urlsplit(self.origin)
        if unix is None:
            unix = as_agent is not None
        if unix:
            connection = UnixConnection(Paths().socket, timeout=5)
        else:
            connection = HTTPConnection(address.hostname, address.port, timeout=5)
        headers = dict(headers or {})
        if as_agent is not None:
            headers["Authorization"] = "Bearer " + self.tokens[as_agent]
        if isinstance(body, dict):
            body = json.dumps(body)
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body, headers)
            reply = connection.getresponse()
            payload = reply.read()
            return Response(reply.status, json.loads(payload) if payload else {}, reply.headers)
        finally:
            connection.close()

    def owner_login_path(self):
        issued = self.ok("POST", "/owner/open", headers={"Authorization": f"Owner {self.tokens[OWNER]}"}, unix=True)
        return "/login?" + urlencode({"code": issued["code"]})

    def login(self):
        return self.call("GET", self.owner_login_path())

    def owner_headers(self):
        login = self.login()
        error = login.data.get("error")
        if (login.status == 503 and isinstance(error, dict) and error.get("code") == "busy"
                and login.headers.get("Retry-After") == "2"):
            # Login can finish after the worker deadline and consume the old code.
            sleep(2)
            login = self.login()
        assert login.status == 303, login.data
        return {"Cookie": login.headers["Set-Cookie"].split(";", 1)[0], "Origin": self.origin}

    task_count: int = 0

    def task_body(self):
        self.task_count += 1
        prefix = "" if self.task_count == 1 else f"task-{self.task_count}/"
        return dict(channel=CHANNEL, brief="Clear old tool results", builder=BUILDER,
                    reviewer=REVIEWER, owned_files=[prefix + "context/clear.py", prefix + "tests/unit/context/test_clear.py"])

    def ok(self, method, path, **kwargs):
        reply = self.call(method, path, **kwargs)
        assert reply.status == 200, (reply.status, reply.data)
        return reply.data

    def create(self):
        return self.ok("POST", "/tasks", as_agent=COORDINATOR, body=self.task_body())

    def start(self):
        task = self.create()["task_id"]
        claim = self.ok("POST", "/claim", as_agent=BUILDER, body=self.claim_body(task))
        return task, claim["id"]

    def question(self, task, claim):
        cause = self.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER,
                        body={"text": "@coordinator per tool or overall?"})
        return self.ok("POST", f"/tasks/{task}/decision/ask", as_agent=COORDINATOR, body={
            "question": "per tool or overall?", "recommendation": "overall",
            "options": ["per tool", "overall"], "cause": cause["id"], "claim_id": claim,
        })

    def ack(self, actor, *ids):
        return self.ok("POST", "/ack", as_agent=actor, body={"event_ids": list(ids)})["acked"]

    def drain(self, actor):
        entries = self.ok("GET", "/wait?timeout=0", as_agent=actor).get("entries", [])
        if entries:
            self.ack(actor, *(entry["id"] for entry in entries))

    def background_wait(self, actor, timeout=3):
        result = queue.Queue()

        def receive():
            try:
                result.put(self.ok("GET", f"/wait?timeout={timeout}", as_agent=actor))
            except (AssertionError, OSError, ValueError) as error:
                result.put(error)

        thread = Thread(target=receive, daemon=True)
        thread.start()
        return result


@pytest.fixture
def http_board(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[BoardHTTP]:
    from agent_board.server import create_server

    clock = FakeClock(100)
    db = tmp_path / "board.sqlite"
    worktree = tmp_path / "worktrees" / "ctx-t2"
    replacement = tmp_path / "worktrees" / "ctx-other"
    repo = tmp_path / "repository"
    init_committed_git(repo)
    repository = Repository.inspect(repo)
    add_worktree(repo, worktree)
    add_worktree(repo, replacement)
    store = Store(db, clock=clock)
    try:
        tokens = {OWNER: store.bootstrap_owner(channels=[CHANNEL])}
        for name, kind in [
            (COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude"),
            (REPLACEMENT, "codex"), (OBSERVER, "claude"),
        ]:
            channels = [CHANNEL]
            if name in (COORDINATOR, BUILDER, REVIEWER):
                channels.extend(getattr(request, "param", ()))
            session = store.join(
                name, kind, channels=[CHANNEL], team=None if name == COORDINATOR else "claude",
                repository=repository,
            )
            if len(channels) > 1:
                legacy_channels(store, name, channels, team="claude")
            Paths().save_session(session)
            tokens[name] = f"{session.name}@{session.handle}.{session.secret}"
        with store._write():
            for channel in getattr(request, "param", ()):
                store._db.execute(
                    "UPDATE channels SET repo=?, git_dir=? WHERE channel=?",
                    (repository.root, repository.git_dir, channel),
                )
        store.coordinator_take(COORDINATOR, CHANNEL)
    finally:
        store.close()

    with create_server(db, port=0, clock=clock, owner_token=tokens[OWNER]) as server:
        startup: Future[None] = Future()

        def serve() -> None:
            try:
                server.serve_forever(poll_interval=0.01, on_ready=lambda: startup.set_result(None))
            except BaseException as error:
                if startup.done():
                    raise
                startup.set_exception(error)
            else:
                if not startup.done():
                    startup.set_exception(RuntimeError("test board stopped before signaling readiness"))

        worker = Thread(target=serve)
        worker.start()
        try:
            try:
                startup.result(timeout=OWNER_READY_SECONDS)
            except TimeoutError:
                if startup.done():
                    raise
                pytest.fail(f"test board did not report readiness or a startup error within {OWNER_READY_SECONDS:g} seconds")
            yield BoardHTTP(server.origin, tokens, clock, replacement, db, repo)
        finally:
            server.request_stop()
            worker.join(timeout=MUST_HAPPEN)
            assert not worker.is_alive(), "test board did not stop within 5 seconds"
