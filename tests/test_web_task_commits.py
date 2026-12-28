"""Which commit a task list row shows, and what the board knows about it."""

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
