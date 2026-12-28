"""PR recording through the task store and the authenticated CLI."""

import json
import multiprocessing
import sys
from time import monotonic

import pytest

from agent_board import cli
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, InvalidInput, InvalidTransition, NotAllowed, StalePass
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board
from waits import MUST_HAPPEN


URL = "https://github.com/example/board/pull/123"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40


def _pass(store, task, claim, head):
    request = store.review_request(BUILDER, task, claim.id, head)
    return store.verdict(REVIEWER, task, head, "pass", "Reviewed", cause=request.id)


@pytest.fixture
def reviewed(board):
    task, claim = board.start()
    return task, claim, _pass(board.store, task, claim, HEAD)


def test_pr_records_only_url_and_current_reviewed_head(board, reviewed):
    task, _, passed = reviewed
    event = board.store.record_pr(BUILDER, task, url=URL + "/", head=HEAD.upper())

    assert (event.type, event.state, event.author, event.cause) == ("pr.opened", "passed_review", BUILDER, passed.id)
    assert event.data == {"url": URL, "head": HEAD}
    assert event in board.store.read_thread(COORDINATOR, task)
    assert event in board.store.inbox(COORDINATOR)
    assert board.store.record_pr(COORDINATOR, task, url=URL, head=HEAD).id == event.id


def test_pr_requires_passed_review_and_current_head(board, reviewed):
    task, claim, _ = reviewed
    with pytest.raises(InvalidTransition):
        board.store.record_pr(BUILDER, board.create(), url=URL, head=HEAD)
    with pytest.raises(StalePass):
        board.store.record_pr(BUILDER, task, url=URL, head=OTHER_HEAD)
    original = board.store.record_pr(BUILDER, task, url=URL, head=HEAD)
    request = board.store.review_request(BUILDER, task, claim.id, OTHER_HEAD)
    with pytest.raises(InvalidTransition):
        board.store.record_pr(BUILDER, task, url=URL, head=HEAD)
    passed = board.store.verdict(REVIEWER, task, OTHER_HEAD, "pass", "Reviewed", cause=request.id)
    with pytest.raises(StalePass):
        board.store.record_pr(BUILDER, task, url=URL, head=HEAD)
    updated = board.store.record_pr(BUILDER, task, url=URL, head=OTHER_HEAD)
    assert updated.cause == passed.id and updated.id != original.id


@pytest.mark.parametrize("url", [
    "http://github.com/example/board/pull/123",
    "https://github.example.com/example/board/pull/123",
    "https://github.com@evil.example/example/board/pull/123",
    "https://private-marker@github.com/example/board/pull/123",
    "https://github.com:443/example/board/pull/123",
    "https://github.com/example/../pull/123",
    "https://github.com/example/board/issues/123",
    URL + "/files",
    URL + "?token=private-marker",
    URL + "#private-marker",
    URL + "/\n",
    "https://github.com/example/board/pull/0",
    URL + "/" + "private-marker" * 100,
])
def test_pr_rejects_non_pull_urls_without_echoing_them(board, reviewed, url):
    task, _, _ = reviewed
    with pytest.raises(InvalidInput) as refusal:
        board.store.record_pr(BUILDER, task, url=url, head=HEAD)
    assert url not in str(refusal.value) and "private-marker" not in str(refusal.value)
    assert all(event.type != "pr.opened" for event in board.store.read_thread(BUILDER, task))


def test_observer_cannot_record_a_pr(board, reviewed):
    task, _, _ = reviewed
    with pytest.raises(NotAllowed):
        board.store.record_pr(OBSERVER, task, url=URL, head=HEAD)


def _record_pr_worker(path, task, actor, barrier, outcomes):
    store = Store(path, clock=FakeClock(100))
    try:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            event = store.record_pr(actor, task, url=URL, head=HEAD)
        except BoardError as error:
            outcomes.put(error.code)
        else:
            outcomes.put(event.id)
    finally:
        store.close()


def test_processes_racing_to_record_one_pr_share_one_event(board, reviewed):
    task, _, _ = reviewed
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(8)
    outcomes = context.Queue()
    processes = [
        context.Process(target=_record_pr_worker, args=(board.path, task, actor, barrier, outcomes))
        for actor in (COORDINATOR, BUILDER) * 4
    ]
    try:
        for process in processes:
            process.start()
        deadline = monotonic() + 20
        for process in processes:
            process.join(timeout=max(0, deadline - monotonic()))
            assert process.exitcode == 0
        event, = [event for event in board.store.read_thread(BUILDER, task) if event.type == "pr.opened"]
        assert [outcomes.get(timeout=MUST_HAPPEN) for _ in processes] == [event.id] * len(processes)
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        outcomes.close()


def test_task_pr_cli_records_event_and_wait_can_filter_it(http_board, monkeypatch, capsys):
    task, claim = http_board.start()
    head = http_board.make_commit("Change ready for a pull request")
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"commit": head, "claim_id": claim})
    passed = http_board.ok("POST", f"/tasks/{task}/review/verdict", as_agent=REVIEWER,
                           body={"commit": head, "cause": request["id"], "result": "pass", "text": "Reviewed"})

    selector = http_board.tokens[BUILDER].partition(".")[0]
    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "task", "pr", task, "--url", URL, "--head", head])
    assert cli.main() == 0
    output = capsys.readouterr().out
    entries = http_board.ok("GET", f"/wait?timeout=0&type=pr.opened&task={task}", as_agent=COORDINATOR)["entries"]
    event, = entries
    assert event["id"] in output and URL in output
    assert event["cause"] == passed["id"]
    assert event["data"] == {"url": URL, "head": head}

    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "task", "pr", task, "--url", URL, "--head", head, "--json"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == event
