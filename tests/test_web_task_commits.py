"""Which commit a task list row shows, and what the board knows about it."""

import sqlite3
from contextlib import closing

from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board  # noqa: F401


class _Task:
    def __init__(self, http_board):
        self.board = http_board
        self.id = http_board.create()["task_id"]
        self.claim = self.post("/claim", BUILDER, **http_board.claim_body(self.id))
        self.commits = []

    def post(self, path, actor, **body):
        return self.board.ok("POST", path if path == "/claim" else f"/tasks/{self.id}{path}", as_agent=actor, body=body)

    def review(self):
        parent = {"parent": self.commits[-1]} if self.commits else {}
        self.commits.append(self.board.make_commit(f"Change {len(self.commits)}", **parent))
        self.request = self.post("/review/request", BUILDER, commit=self.commits[-1], claim_id=self.claim["id"])

    def verdict(self, result):
        text = "Cover the empty case." if result == "findings" else ""
        self.passed = self.post("/review/verdict", REVIEWER, commit=self.commits[-1], result=result, text=text, cause=self.request["id"])

    def shown(self):
        page = self.board.ok("GET", "/api/v1/tasks?group=open&limit=50", headers=self.board.owner_headers())["items"]
        page += self.board.ok("GET", "/api/v1/tasks?group=closed&limit=50", headers=self.board.owner_headers())["items"]
        plain = self.board.ok("GET", "/api/v1/tasks?limit=50", headers=self.board.owner_headers())["items"]
        (row,), (same,) = ([item for item in items if item["id"] == self.id] for items in (page, plain))
        assert row.get("commit") == same.get("commit")
        return row.get("commit")


def test_an_open_task_shows_the_commit_under_review_then_the_reviewed_one(http_board):  # noqa: F811
    task = _Task(http_board)
    assert task.shown() is None
    task.review()
    assert task.shown() == {"sha": task.commits[0], "kind": "under_review"}
    task.verdict("findings")
    assert task.shown() == {"sha": task.commits[0], "kind": "reviewed"}
    task.review()
    assert task.shown() == {"sha": task.commits[1], "kind": "under_review"}
    task.verdict("pass")
    assert task.shown() == {"sha": task.commits[1], "kind": "reviewed"}
    merged = http_board.make_commit("Merge", parent=task.commits[1])
    task.post("/done", COORDINATOR, merged=merged, cause=task.passed["id"])
    assert task.shown() == {"sha": merged, "kind": "merged"}


def test_a_cancelled_task_shows_the_last_commit_that_got_a_verdict(http_board):  # noqa: F811
    judged = _Task(http_board)
    judged.review()
    judged.verdict("findings")
    judged.review()
    judged.post("/cancel", COORDINATOR, reason="Not needed")
    assert judged.shown() == {"sha": judged.commits[0], "kind": "reviewed"}


def test_a_withdrawn_request_leaves_the_commit_that_got_a_verdict(http_board):  # noqa: F811
    task = _Task(http_board)
    task.review()
    task.verdict("findings")
    task.review()
    _forget_the_request(http_board, task)
    assert task.shown() == {"sha": task.commits[0], "kind": "reviewed"}


def test_a_withdrawn_first_request_leaves_no_commit(http_board):  # noqa: F811
    task = _Task(http_board)
    task.review()
    _forget_the_request(http_board, task)
    assert task.shown() is None


def _forget_the_request(http_board, task):
    """The state after a builder takes a review request back: the task names neither the request nor its commit."""
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute(
            "UPDATE tasks SET state='fixing', review_request_id=NULL, review_commit=NULL WHERE id=?", (int(task.id[1:]),),
        )


def test_a_commit_nobody_judged_is_never_called_reviewed(http_board):  # noqa: F811
    task = _Task(http_board)
    task.review()
    task.post("/cancel", COORDINATOR, reason="Not needed")
    assert task.shown() is None


def test_the_commits_of_a_page_come_from_one_indexed_read(board):
    from agent_board.web_api.task_commits import read_commits

    db = board.store._db
    seen = []
    db.set_trace_callback(seen.append)
    try:
        assert read_commits(db, [1, 2, 3]) == {}
        assert read_commits(db, []) == {}
    finally:
        db.set_trace_callback(None)
    (statement,) = seen
    plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + statement)]
    assert not [step for step in plan if step.startswith("SCAN") and "VIRTUAL TABLE" not in step]


def test_the_look_back_for_a_verdict_has_an_end(board):
    from agent_board.web_api import task_commits

    db = board.store._db
    with board.store._write():
        board_name = db.execute("SELECT channel FROM threads LIMIT 1").fetchone()[0]
        task = db.execute("INSERT INTO threads(kind, channel) VALUES ('task', ?)", (board_name,)).lastrowid
        db.execute("INSERT INTO tasks(id, channel, owned_files, state) VALUES (?, ?, '[]', 'building')", (task, board_name))
        event = "INSERT INTO events(thread_id, type, created_at, data, state) VALUES (?, ?, 1, '{}', 'building')"
        request, verdict = (db.execute(event, (task, kind)).lastrowid for kind in ("review.request", "verdict"))
        db.execute("INSERT INTO verdicts(request_id, event_id, commit_sha, result) VALUES (?, ?, ?, 'findings')", (request, verdict, "a" * 40))
        db.executemany(event, [(task, "post")] * (task_commits.LOOK_BACK - 1))
    assert task_commits.read_commits(db, [task])[task].sha == "a" * 40
    with board.store._write():
        db.execute(event, (task, "post"))
    assert task_commits.read_commits(db, [task]) == {}
