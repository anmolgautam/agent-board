"""Bulk and tolerant inbox acknowledgments against isolated stores and server fixtures."""

from urllib.error import URLError

import pytest

from agent_board.errors import Busy, InvalidInput, TooLarge
from agent_board.store_common import MAX_PAGE_SIZE
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board
from test_cli import cli
from test_client import _client, transport


def test_bulk_ack_uses_one_update_for_the_callers_unread_backlog(board):
    task = board.create()
    store = board.store
    for _ in range(150):
        store.post(COORDINATOR, task, f"@{BUILDER} @{REVIEWER} progress")
    sql = []
    store._db.set_trace_callback(sql.append)
    try:
        assert store.ack_all(BUILDER) == 151
    finally:
        store._db.set_trace_callback(None)
    assert sum("UPDATE INBOX" in query.upper() for query in sql) == 1
    assert not store.inbox(BUILDER)
    assert store.ack_all(BUILDER) == 0
    assert store.ack_all(REVIEWER) == 151


def test_bulk_ack_high_watermark_is_fixed_before_update(board):
    task = board.create()
    store = board.store
    old, = store.inbox(BUILDER)
    later = store.post(BUILDER, task, "later delivery")
    # Inject a delayed delivery just before the UPDATE executes. A real writer
    # cannot interleave within the immediate transaction.
    def deliver(query):
        if query.startswith("UPDATE inbox"):
            store._db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (BUILDER, int(later.id[2:])))

    store._db.set_trace_callback(deliver)
    try:
        assert store.ack_all(BUILDER) == 1
    finally:
        store._db.set_trace_callback(None)
    assert old.id != later.id
    assert [e.id for e in store.inbox(BUILDER)] == [later.id]


def test_bulk_ack_combines_filters_and_never_picks_up(board):
    task, claim = board.start()
    other = board.create()
    store = board.store
    request = store.review_request(BUILDER, task, claim.id, "a" * 40)
    store.post(COORDINATOR, task, f"@{REVIEWER} progress")
    store.post(COORDINATOR, other, f"@{REVIEWER} progress")
    before = store.inbox(REVIEWER)
    assert store.ack_all(REVIEWER, event_types=[]) == 0
    types = ["post", "review.request"]
    assert store.ack_all(REVIEWER, task_id=task, event_types=types) == 2
    assert store.inbox(REVIEWER) == [e for e in before if e.task_id != task or e.type not in types]
    assert store.handoff(REVIEWER, task).review_request_id == request.id
    assert not any(e.type == "pickup" for e in store.read_thread(REVIEWER, task))


def test_bulk_ack_public_alias_is_stored_under_a_different_name(board):
    task, _ = board.start()
    board.clock.advance(600)
    stale, = board.store.inbox(COORDINATOR, event_types=["state.stale"])
    assert stale.task_id == task
    assert board.store.ack_all(COORDINATOR, event_types=["state.stale"]) == 1


def test_invalid_id_batch_still_fails_atomically_and_respects_page_limit(board):
    board.create()
    store = board.store
    item, = store.inbox(BUILDER)
    with pytest.raises(InvalidInput):
        store.ack(BUILDER, [item.id, "e-0"])
    with pytest.raises(TooLarge):
        store.ack(BUILDER, [item.id] * (MAX_PAGE_SIZE + 1))
    assert store.inbox(BUILDER) == [item]


def _review_request(http_board, commit):
    task, claim = http_board.start()
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"claim_id": claim, "commit": commit})
    return task, request["id"]


def _thread_types(http_board, task):
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=COORDINATOR)["events"]
    return [event["type"] for event in events]


def test_mixed_batch_reports_each_id_and_applies_the_valid_ones(cli, http_board):
    commit = http_board.make_commit("Change ready for acknowledgment")
    task, request = _review_request(http_board, commit)
    mention = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{REVIEWER} look"})["id"]
    assignment = http_board.create()["id"]  # a task.create for another agent's assignment
    result = cli.call(REVIEWER, "ack", request, mention, assignment, "e-0", "e-99999")
    assert result.returncode == 1, result.stderr
    assert result.stdout.splitlines() == [
        f"{request} picked up (review request {task} at {commit}); still owed: verdict",
        f"{mention} acked",
        f"{assignment} acked; not yours to pick up",
        "argument 4 refused: invalid_input (not an event id like e-12)",
        "e-99999 refused: not_found",
    ]
    assert _thread_types(http_board, task).count("pickup") == 1
    unread = [entry["id"] for entry in cli.data(REVIEWER, "wait", "--for-me", "--timeout", "0").get("entries", [])]
    assert request not in unread and mention not in unread
    # The review is still owed after the receipt; a second ack replays it and adds nothing.
    assert cli.call(REVIEWER, "ack", request).returncode == 0
    assert _thread_types(http_board, task).count("pickup") == 1


def test_repeated_ids_and_already_acked_ids_stay_successful(cli, http_board):
    first = http_board.create()["id"]
    results = cli.data(BUILDER, "ack", first, first)["results"]
    assert [(result["id"], result["result"], result["acked"]) for result in results] == [(first, "picked_up", 1)]
    again = cli.data(BUILDER, "ack", first)["results"]
    assert [(result["result"], result["acked"]) for result in again] == [("picked_up", 0)]


def test_ack_all_never_writes_a_pickup(cli, http_board):
    commit = http_board.make_commit("Change ready for acknowledgment")
    task, request = _review_request(http_board, commit)
    assert cli.ok(REVIEWER, "ack", "--all").startswith("acked ")
    assert "pickup" not in _thread_types(http_board, task)
    assert http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=REVIEWER)["review_request_id"] == request


def test_own_stale_claim_is_not_cleared_by_ack(cli, http_board):
    task, _ = http_board.start()
    http_board.drain(BUILDER)
    http_board.clock.advance(601)
    pending = http_board.ok("GET", "/pending", as_agent=BUILDER)["entries"]
    stale = [entry["id"] for entry in pending if entry["type"] == "state.stale"]
    assert stale, pending
    result = cli.call(BUILDER, "ack", stale[0])
    assert result.returncode == 1
    assert result.stdout.strip() == (f"{stale[0]} not cleared: your claim on {task} is stale. "
                                     f"Fix: board task claim {task} from your worktree")
    assert stale[0] in [entry["id"] for entry in http_board.ok("GET", "/pending", as_agent=BUILDER)["entries"]]


def test_cli_bulk_filters_and_plain_count(cli, http_board):
    first = http_board.create()["task_id"]
    second = http_board.create()["task_id"]
    for task in (first, second):
        http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{BUILDER} progress"})
    assert cli.data(BUILDER, "ack", "--all", "--type", "post,question.ask", "--task", first) == {"acked": 1}
    assert cli.data(BUILDER, "ack", "--all", "--task", first) == {"acked": 1}
    assert cli.data(BUILDER, "ack", "--all", "--type", "post") == {"acked": 1}
    assert cli.ok(BUILDER, "ack", "--all") == "acked 1"
    assert cli.ok(BUILDER, "ack", "--all") == "acked 0"


@pytest.mark.parametrize("args", [(), ("--all", "e-1"), ("--type", "post"), ("e-1", "--task", "T1"), ("--type", "post", "e-1")])
def test_cli_ack_requires_ids_or_exclusive_bulk_mode(cli, args):
    assert cli.call(BUILDER, "ack", *args).returncode == 2


@pytest.mark.parametrize("body", [
    {}, {"all": 1}, {"all": "true"}, {"all": False}, {"all": True, "event_ids": []},
    {"event_ids": ["e-1"], "type": "post"}, {"all": True, "unexpected": "x"},
    {"all": True, "type": None}, {"all": True, "task": None},
    {"all": True, "type": ""}, {"all": True, "type": "post,"}, {"all": True, "type": "claim.stale"},
    {"all": True, "type": "unknown"}, {"all": True, "task": "T0"}, {"all": True, "task": ""},
])
def test_invalid_bulk_ack_never_becomes_an_unfiltered_update(http_board, body):
    event = http_board.create()
    response = http_board.call("POST", "/ack", as_agent=BUILDER, body=body)
    # Only a malformed task id carries a why key; every other refusal is bare.
    expected = {"error": "invalid_input", "why": "bad_id"} if body.get("task") in {"T0", ""} else {"error": "invalid_input"}
    assert (response.status, response.data) == (400, expected)
    assert http_board.ack(BUILDER, event["id"]) == 1


def test_bulk_ack_limits_requested_types(http_board):
    body = {"all": True, "type": ",".join(["post"] * (MAX_PAGE_SIZE + 1))}
    response = http_board.call("POST", "/ack", as_agent=BUILDER, body=body)
    assert (response.status, response.data) == (413, {"error": "too_large"})


def test_client_avoids_taking_a_new_snapshot_after_lost_bulk_ack_response(transport):
    calls, outcomes = transport
    outcomes.extend([lambda _: URLError(ConnectionResetError()), {"acked": 1}])
    with pytest.raises(Busy) as error:
        _client().request("POST", "/ack", all=True)
    assert error.value.details.get("ambiguous_write") and len(calls) == 1
