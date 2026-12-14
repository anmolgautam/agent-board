"""Read the approved backlog state through the owner UI API."""

from conftest import COORDINATOR
from helpers_server import http_board  # noqa: F401


def test_backlog_is_counted_and_filtered_without_a_workspace_lane(http_board):
    ready = http_board.create()
    parked = http_board.ok(
        "POST", "/tasks", as_agent=COORDINATOR,
        body={**http_board.task_body(), "initial_state": "backlog", "group": "discussion"},
    )
    headers = http_board.owner_headers()
    tasks = http_board.ok("GET", "/api/v1/tasks?group=backlog", headers=headers)

    assert [task["id"] for task in tasks["items"]] == [parked["task_id"]]
    assert tasks["group_counts"]["backlog"] == 1
    assert tasks["group_counts"]["ready"] == 1
    assert tasks["group_counts"]["discussions"] == 0
    lane = http_board.ok("GET", "/api/v1/lane", headers=headers)
    groups = {group["key"]: group for group in lane["groups"]}
    assert "backlog" not in groups
    assert [task["id"] for task in groups["ready"]["preview"]] == [ready["task_id"]]
    assert groups["needs_you"]["count"] == groups["discussions"]["count"] == 0


def test_backlog_history_detail_and_board_counts(http_board):
    ready = http_board.create()
    task = ready["task_id"]
    parked = http_board.ok(
        "POST", f"/tasks/{task}/state", as_agent=COORDINATOR, body={"state": "backlog", "cause": ready["id"]},
    )
    headers = http_board.owner_headers()
    detail = http_board.ok("GET", f"/api/v1/tasks/{task}", headers=headers)
    assert detail["state"] == "backlog" and detail["owner_next"] is False
    assert detail["next_to_act"] is None
    overview = http_board.ok("GET", "/api/v1/overview", headers=headers)
    assert overview["counts"]["backlog"]["count"] == 1
    thread = http_board.ok("GET", f"/api/v1/tasks/{task}/events", headers=headers)
    assert [event["type"] for event in thread["items"]] == ["task.create", "task.parked"]
    promoted = http_board.ok(
        "POST", f"/tasks/{task}/state", as_agent=COORDINATOR, body={"state": "ready", "cause": parked["id"]},
    )
    activity = http_board.ok("GET", "/api/v1/activity", headers=headers)
    assert activity["items"][0]["id"] == promoted["id"]
    assert activity["items"][0]["type"] == "task.promoted"
    assert activity["items"][0]["task_state"] == "ready"
