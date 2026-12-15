"""Verify the pickup and wait response contracts on an isolated board."""

from contextlib import closing

import pytest

from agent_board.store import Store
from agent_board.board_policy import BoardPolicy
from agent_board.store_pickup_read import copy_to_parent
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import CHANNEL, http_board as http_board

def _request(board, commit):
    task, claim = board.start()
    return board.ok(
        "POST", f"/tasks/{task}/review/request", as_agent=BUILDER, body={"commit": commit, "claim_id": claim},
    )


def _pick(board, request, actor, body):
    return board.call("POST", f"/events/{request}/pickup", as_agent=actor, body=body)


def test_review_pickup_returns_acknowledged_request_and_immutable_replay(http_board):
    commit = http_board.make_commit("Change ready for pickup")
    request = _request(http_board, commit)
    http_board.ack(REVIEWER, request["id"])
    path = f"/events/{request['id']}/pickup"
    reply = http_board.ok("POST", path, as_agent=REVIEWER, body={"commit": commit.upper()})
    assert set(reply) == {"receipt", "request"}
    assert reply["request"] == {key: value for key, value in request.items() if key != "recipients"}
    assert reply["receipt"]["cause"] == request["id"]
    assert reply["receipt"]["data"] == {"request": request["id"], "commit": commit}
    http_board.ok("POST", f"/tasks/{request['task_id']}/assign", as_agent=COORDINATOR, body={"reviewer": OBSERVER})
    assert http_board.ok("POST", path, as_agent=REVIEWER, body={}) == reply
    replacement = http_board.ok("POST", path, as_agent=OBSERVER, body={})
    assert replacement["receipt"]["id"] != reply["receipt"]["id"]
    assert replacement["request"] == reply["request"]


def test_pickup_validation_and_membership_statuses(http_board):
    commit = http_board.make_commit("Change ready for pickup")
    request = _request(http_board, commit)
    assignment = http_board.create()
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        outsider = store.join("outside", "codex", channels=["separate"])
    http_board.tokens[outsider.name] = f"{outsider.name}@{outsider.handle}.{outsider.secret}"

    statuses = [
        ("bad", REVIEWER, {}, 400, "invalid_input"),
        (request["id"], REVIEWER, {"commit": "bad"}, 400, "invalid_input"),
        (request["id"], REVIEWER, {"commit": None}, 400, "invalid_input"),
        (request["id"], REVIEWER, {"extra": ""}, 400, "invalid_input"),
        (request["id"], outsider.name, {"commit": "bad"}, 400, "invalid_input"),
        ("e-999999", REVIEWER, {}, 404, "not_found"),
        (request["id"], outsider.name, {}, 404, "not_found"),
        (request["id"], OBSERVER, {}, 403, "not_allowed"),
        (request["id"], REVIEWER, {"commit": "def1234"}, 409, "stale_pickup"),
        (assignment["id"], BUILDER, {"commit": commit}, 400, "invalid_input"),
    ]
    for event, actor, body, status, code in statuses:
        response = _pick(http_board, event, actor, body)
        assert (response.status, response.data["error"]) == (status, code)
    assert _pick(http_board, request["id"], outsider.name, {}).data == _pick(http_board, "e-999999", REVIEWER, {}).data
    public = http_board.call("POST", f"/events/{request['id']}/pickup", body={})
    assert (public.status, public.data["error"]) == (403, "not_allowed")
    receipt = _pick(http_board, request["id"], REVIEWER, {}).data["receipt"]
    wrong_replay = _pick(http_board, request["id"], REVIEWER, {"commit": "def1234"})
    assert (wrong_replay.status, wrong_replay.data["error"]) == (409, "stale_pickup")
    wrong_kind = _pick(http_board, receipt["id"], REVIEWER, {})
    assert (wrong_kind.status, wrong_kind.data["error"]) == (400, "invalid_input")


def test_assignment_and_owner_answer_pickup_with_original_request(http_board):
    assignment = http_board.create()
    task, claim = http_board.start()
    ask = http_board.question(task, claim)
    answer = http_board.relay(ask["data"]["decision_id"], "overall")

    for request in (assignment, answer):
        path = f"/events/{request['id']}/pickup"
        reply = http_board.ok("POST", path, as_agent=BUILDER, body={})
        assert reply["request"] == {key: value for key, value in request.items() if key != "recipients"}
        assert reply["receipt"]["data"] == {"request": request["id"]}
        assert http_board.ok("POST", path, as_agent=BUILDER, body={}) == reply


def _routed_question(board, *, backlog=0):
    task = board.create()["task_id"]
    with closing(Store(board.database, clock=board.clock)) as store:
        parent = store.join("review-parent", "claude", channels=[CHANNEL], team="claude")
        helper = store.join("review-helper", "claude", parent=parent)
        for _ in range(backlog):
            store.post(BUILDER, task, "@review-parent A fixture message")
        request = store.ask(BUILDER, task, "@review-helper", "Check the review notes?")
    board.tokens[parent.name] = f"{parent.name}@{parent.handle}.{parent.secret}"
    return parent.name, helper.name, request.id


@pytest.mark.parametrize("departed", ["parent", "helper"])
def test_wait_labels_only_current_channel_members(http_board, departed):
    parent, helper, event = _routed_question(http_board)
    route = "/wait?timeout=0&type=question.ask"
    result = http_board.ok("GET", route, as_agent=parent)
    assert [entry["id"] for entry in result["entries"]] == [event]
    assert result["routed"] == {event: [helper]}
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write():
        store._db.execute(
            "DELETE FROM team_members WHERE channel=? AND agent=?",
            (CHANNEL, parent if departed == "parent" else helper),
        )
    assert http_board.ok("GET", route, as_agent=parent) == {"entries": result["entries"]}


def test_wait_labels_only_current_filtered_page(http_board):
    parent, helper, event = _routed_question(http_board, backlog=50)
    first = http_board.ok("GET", "/wait?timeout=0", as_agent=parent)
    assert len(first["entries"]) == 50
    assert event not in {entry["id"] for entry in first["entries"]}
    assert "routed" not in first
    selected = http_board.ok("GET", "/wait?timeout=0&type=question.ask", as_agent=parent)
    assert [entry["id"] for entry in selected["entries"]] == [event]
    assert selected["routed"] == {event: [helper]}
    assert http_board.ok("GET", "/wait?timeout=0&type=pickup.nudge", as_agent=parent) == {"timeout": True}


def test_wait_sorts_multiple_labels_for_one_delivery(http_board):
    task = http_board.create()["task_id"]
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        parent = store.join("review-parent", "claude", channels=[CHANNEL], team="claude")
        first = store.join("z-review-helper", "claude", parent=parent)
        second = store.join("a-review-helper", "claude", parent=parent)
        request = store.ask(BUILDER, task, "@z-review-helper", "Check the review notes?")
        number = int(request.id[2:])
        with store._write():
            store._db.execute("INSERT INTO inbox(agent,event_id) VALUES (?,?)", (second.name, number))
            assert copy_to_parent(store._db, CHANNEL, number, second.name, BoardPolicy()) == parent.name
    http_board.tokens[parent.name] = f"{parent.name}@{parent.handle}.{parent.secret}"
    reply = http_board.ok("GET", "/wait?timeout=0&type=question.ask", as_agent=parent.name)
    assert [entry["id"] for entry in reply["entries"]] == [request.id]
    assert reply["routed"] == {request.id: [second.name, first.name]}
