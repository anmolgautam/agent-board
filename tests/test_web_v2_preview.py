from contextlib import closing
from urllib.parse import urlencode

from helpers_server import BUILDER, CHANNEL, COORDINATOR, http_board

from agent_board.store import Store
from agent_board.web_api import tasks
from agent_board.web_api.pagination import RESPONSE_BYTE_BUDGET


def test_large_previews_continue_through_their_actual_list_endpoints(http_board):
    headers = http_board.owner_headers()
    expected = {"tasks": [], "activity": [], "pending": []}
    opened = []
    with closing(Store(http_board.database)) as store:
        for i in range(12):
            body = {**http_board.task_body(), "brief": str(i) + "b" * 50_000}
            event = http_board.ok("POST", "/tasks", as_agent=COORDINATOR, body=body)
            question = store.ask(COORDINATOR, event["task_id"], BUILDER, f"Question {i}")
            opened.append(event["id"])
            expected["tasks"].append(event["task_id"])
            expected["activity"].extend((event["id"], question.id))
            expected["pending"].append(question.id)

    def get(resource, **parameters):
        response = http_board.call("GET", f"/api/v1/{resource}?" + urlencode({"board": CHANNEL, **parameters}), headers=headers)
        assert response.status == 200
        assert int(response.headers["Content-Length"]) <= RESPONSE_BYTE_BUDGET
        return response.data

    overview = get("overview")
    assert len(overview["tasks"]["items"]) + len(overview["activity"]["items"]) < 20
    assert len(get("tasks", limit=50)["items"]) < 12
    # The preview holds milestones only; its cursor leads on to every event older than the last one shown.
    shown = [item["id"] for item in overview["activity"]["items"]]
    assert shown == list(reversed(opened))[:len(shown)]
    older = expected["activity"][:expected["activity"].index(shown[-1])]
    expected["activity"] = [*older, *reversed(shown)]
    for name, ids in expected.items():
        page = overview[name]
        assert page["next_cursor"]
        actual = []
        key = "event_id" if name == "pending" else "id"
        for _ in range(10):
            actual.extend(item[key] for item in page["items"])
            if page["next_cursor"] is None:
                break
            page = get(name, before=page["next_cursor"], limit=50)
        assert page["next_cursor"] is None
        assert actual == list(reversed(ids))


def test_task_detail_over_budget_returns_413(http_board, monkeypatch):
    headers = http_board.owner_headers()
    task_id = http_board.create()["task_id"]
    monkeypatch.setattr(tasks, "RESPONSE_BYTE_BUDGET", 1)
    response = http_board.call("GET", f"/api/v1/tasks/{task_id}", headers=headers)
    assert response.status == 413
    assert response.data["error"]["code"] == "response_too_large"
