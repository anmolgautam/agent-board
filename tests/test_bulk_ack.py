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
    request = store.review_request(BUILDER, task, claim.id, "1234567")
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


def test_partial_ack_counts_missing_ids_once_and_preserves_replay_shape(cli, http_board):
    first = http_board.create()["id"]
    second = http_board.create()["id"]
    args = (first, first, "e-9999", "e-9999")
    assert cli.data(BUILDER, "ack", *args) == {"acked": 1, "skipped": 1}
    assert cli.ok(BUILDER, "ack", second, *args) == "acked 1, skipped 1"
    assert cli.data(BUILDER, "ack", first) == {"acked": 0}
    assert cli.data(BUILDER, "ack", "e-9999") == {"acked": 0, "skipped": 1}
    assert cli.data(REVIEWER, "ack", first) == {"acked": 1}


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
