"""Project bounded review rounds and their causal close on task detail."""

import asyncio
import subprocess

import pytest

from agent_board import store_review
from agent_board.errors import Busy, NotFound
from agent_board.store_threads import AllBoards, Boards
from agent_board.web_api import tasks
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board as http_board


def _detail(board, task):
    return tasks.read_task_detail(board.store._db, AllBoards(), task, now=board.clock.now())


def test_review_trail_is_null_without_reviews_and_keeps_board_scope(board):
    task = board.create()
    assert _detail(board, task).model_dump()["review_trail"] is None
    with pytest.raises(NotFound):
        tasks.read_task_detail(board.store._db, Boards(frozenset({"other"})), task, now=board.clock.now())


def test_review_trail_shows_current_pending_and_superseded_requests(board):
    task, claim = board.start()
    first = board.store.review_request(BUILDER, task, claim.id, "a" * 40)
    second = board.store.review_request(BUILDER, task, claim.id, "b" * 40)
    trail = _detail(board, task).review_trail
    assert not trail.truncated
    assert [(item.request_event_id, item.outcome, item.reviewer) for item in trail.rounds] == [
        (first.id, "superseded", None), (second.id, "pending", REVIEWER),
    ]
    assert all(item.outcome_event_id is None and item.fix_commit is None for item in trail.rounds)
    assert trail.landing.status == "not_recorded"

    board.store.task_cancel(COORDINATOR, task, "Stopped before review")
    assert [item.outcome for item in _detail(board, task).review_trail.rounds] == ["superseded", "superseded"]


def test_review_trail_links_findings_followup_and_accepted_review(board):
    task, claim = board.start()
    initial, fixed, merged = "a" * 40, "b" * 40, "c" * 40
    excerpt = "Fix the fallback " + "x" * 223
    store_review.set_pool(board.store, COORDINATOR, task, [REVIEWER, OBSERVER])
    first = board.store.review_request(BUILDER, task, claim.id, initial)
    findings = board.store.verdict(REVIEWER, task, initial, "findings", f"  {excerpt} remaining text\nSecond line", cause=first.id)
    round_one, = _detail(board, task).review_trail.rounds
    assert round_one.findings_excerpt == excerpt
    assert len(round_one.findings_excerpt) == 240
    assert round_one.fix_commit is round_one.fix_request_event_id is None

    followup = board.store.review_request(BUILDER, task, claim.id, fixed, cause=findings.id)
    board.store.post(OBSERVER, task, "Reviewed the follow-up")
    accepted = store_review.accept(board.store, COORDINATOR, task, fixed, "Reviewed in the thread")
    close = board.store.mark_done(COORDINATOR, task, merged=merged, cause=accepted.id)
    trail = _detail(board, task).review_trail
    assert [item.model_dump() for item in trail.rounds] == [
        {"request_event_id": first.id, "requested_commit": initial, "reviewer": REVIEWER, "outcome": "findings",
         "outcome_event_id": findings.id, "findings_excerpt": excerpt, "fix_request_event_id": followup.id, "fix_commit": fixed},
        {"request_event_id": followup.id, "requested_commit": fixed, "reviewer": OBSERVER, "outcome": "accepted",
         "outcome_event_id": accepted.id, "findings_excerpt": None, "fix_request_event_id": None, "fix_commit": None},
    ]
    assert trail.landing.model_dump() == {
        "status": "unknown", "pass_event_id": accepted.id, "close_event_id": close.id, "reviewed_commit": fixed, "merged_commit": merged,
    }


def test_review_trail_keeps_newest_rounds_independent_of_legacy_close_cause(board):
    task, claim = board.start()
    commits = [f"{number:040x}" for number in range(1, 15)]
    first = board.store.review_request(BUILDER, task, claim.id, commits[0])
    first_pass = board.store.verdict(REVIEWER, task, commits[0], "pass", "", cause=first.id)
    requests = [board.store.review_request(BUILDER, task, claim.id, commit) for commit in commits[1:]]
    last_pass = board.store.verdict(REVIEWER, task, commits[-1], "pass", "", cause=requests[-1].id)
    close = board.store.mark_done(COORDINATOR, task, merged="c" * 40, cause=last_pass.id)

    # Model a historic import whose recorded close points to a review outside the preview window.
    with board.store._write():
        db = board.store._db
        db.execute("UPDATE events SET data=json_set(data, '$.commit', '3105c27e') WHERE id IN (?, ?)",
                   (int(first.id[2:]), int(first_pass.id[2:])))
        db.execute("UPDATE verdicts SET commit_sha='3105c27e' WHERE event_id=?", (int(first_pass.id[2:]),))
        db.execute("UPDATE events SET cause=?, data=json_set(data, '$.merged_commit', '7c5428b6') WHERE id=?",
                   (int(first_pass.id[2:]), int(close.id[2:])))

    trail = _detail(board, task).review_trail
    assert trail.truncated
    assert [item.request_event_id for item in trail.rounds] == [request.id for request in requests[-12:]]
    assert [item.outcome for item in trail.rounds] == ["superseded"] * 11 + ["pass"]
    assert trail.landing.model_dump() == {
        "status": "unknown", "pass_event_id": first_pass.id, "close_event_id": close.id,
        "reviewed_commit": "3105c27e", "merged_commit": "7c5428b6",
    }


@pytest.mark.parametrize("available", [True, False])
def test_task_detail_enriches_landing_outside_snapshot(board, monkeypatch, available):
    task, claim = board.start()
    sha = "a" * 40
    request = board.store.review_request(BUILDER, task, claim.id, sha)
    verdict = board.store.verdict(REVIEWER, task, sha, "pass", "", cause=request.id)
    board.store.mark_done(COORDINATOR, task, merged=sha, cause=verdict.id)
    git_dir = str(board.worktree / ".git")
    with board.store._write():
        board.store._db.execute("UPDATE channels SET git_dir=?, branch='dev' WHERE channel='#ctx-fix'", (git_dir,))

    def prove(evidence):
        assert not board.store._db.in_transaction
        assert (evidence.git_dir, evidence.branch, evidence.verified_close) == (git_dir, "dev", False)
        assert evidence.reviewed_commit == evidence.merged_commit == sha
        return "exact"

    class Context:
        scope = AllBoards()
        now = board.clock.now()
        validated = False

        async def read(self, project):
            with board.store._read():
                return project(board.store._db)

        async def compute(self, proof):
            if not available:
                raise Busy()
            return proof()

        def validate(self):
            self.validated = True

    monkeypatch.setattr(tasks, "prove_landing", prove, raising=False)
    context = Context()
    detail = asyncio.run(tasks.get_task(context, task))
    assert detail.review_trail.landing.status == ("exact" if available else "unknown")
    assert context.validated
    assert git_dir not in detail.model_dump_json()


def test_owner_http_detail_reports_verified_landing_on_the_reviewed_commit(http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Reviewed change")
    subprocess.run(
        ["git", "-C", str(http_board.repo), "update-ref", "refs/heads/main", commit],
        check=True, timeout=5,
    )
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"claim_id": claim, "commit": commit})
    verdict = http_board.ok("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER,
                            body={"commit": commit, "result": "pass", "text": "Reviewed", "cause": request["id"]})
    close = http_board.ok("POST", f"/tasks/{task}/merged", as_agent=COORDINATOR, body={"merge_sha": commit})

    detail = http_board.ok("GET", f"/api/v1/tasks/{task}", headers=http_board.owner_headers())
    assert detail["review_trail"]["landing"] == {
        "status": "exact", "pass_event_id": verdict["id"], "close_event_id": close["id"],
        "reviewed_commit": commit, "merged_commit": commit,
    }
    assert detail["review_trail"]["rounds"][0]["outcome"] == "pass"
