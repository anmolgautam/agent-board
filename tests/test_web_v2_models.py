"""OpenAPI and validation contracts for the public read models."""

import pytest

from agent_board.store_common import MAX_MESSAGE_BYTES, MAX_PAGE_SIZE
from agent_board.web_api import create_api_app
from agent_board.web_api.pagination import MAX_CURSOR_BYTES
from helpers_server import http_board


@pytest.fixture(scope="module")
def schema():
    return create_api_app().openapi()


def _query_parameters(schema, path):
    return {
        parameter["name"]: parameter["schema"]
        for parameter in schema["paths"][f"/api/v1/{path}"]["get"]["parameters"]
        if parameter["in"] == "query"
    }


@pytest.mark.parametrize("path", ["overview", "tasks", "activity", "pending", "presence"])
def test_board_filters_declare_the_store_text_bound(schema, path):
    board = _query_parameters(schema, path)["board"]
    board_string = next(member for member in board["anyOf"] if member["type"] == "string")
    assert board_string["maxLength"] == MAX_MESSAGE_BYTES


@pytest.mark.parametrize("path", ["boards", "tasks", "tasks/{task_id}/events", "activity", "pending", "presence"])
def test_page_parameters_share_default_and_bounds(schema, path):
    query = _query_parameters(schema, path)
    assert query["limit"]["default"] == 20
    assert query["limit"]["minimum"] == 1
    assert query["limit"]["maximum"] == MAX_PAGE_SIZE
    cursor_string = next(member for member in query["before"]["anyOf"] if member["type"] == "string")
    assert cursor_string["maxLength"] == MAX_CURSOR_BYTES


@pytest.mark.parametrize(("path", "page"), [
    ("boards", "BoardPage"),
    ("tasks", "TaskPage"),
    ("tasks/{task_id}/events", "EventPage"),
    ("activity", "EventPage"),
    ("pending", "PendingPage"),
    ("presence", "PresencePage"),
])
def test_list_operations_publish_named_page_schemas(schema, path, page):
    response = schema["paths"][f"/api/v1/{path}"]["get"]["responses"]["200"]
    assert response["content"]["application/json"]["schema"]["$ref"] == f"#/components/schemas/{page}"


def test_overview_reuses_public_page_schemas(schema):
    models = schema["components"]["schemas"]
    properties = models["Overview"]["properties"]
    for field, page in (("tasks", "TaskPage"), ("activity", "EventPage"), ("pending", "PendingPage")):
        assert properties[field]["$ref"] == f"#/components/schemas/{page}"
    assert not any(name.startswith("Page_") for name in models)


def test_event_pages_discriminate_the_closed_public_event_types(schema):
    models = schema["components"]["schemas"]
    entity = models["EventPage"]["properties"]["items"]["items"]
    if "$ref" in entity:
        entity = models[entity["$ref"].rsplit("/", 1)[1]]
    discriminator = entity["discriminator"]
    assert discriminator["propertyName"] == "type"
    assert {member["$ref"] for member in entity["oneOf"]} == set(discriminator["mapping"].values())

    for kind, reference in discriminator["mapping"].items():
        tag = models[reference.rsplit("/", 1)[1]]["properties"]["type"]
        assert kind in tag.get("enum", [tag.get("const")])
    assert set(discriminator["mapping"]) == {
        "task.create", "post", "review.request", "verdict", "question.ask", "question.answer",
        "decision.ask", "decision.answer", "task.assign", "task.cancel", "task.done", "claim",
        "claim.lost", "claim.reclaimed", "coordinator.replaced", "lead.replaced", "pickup",
        "pickup.nudge", "state.stale", "takeover", "task.parked", "task.promoted", "team.replaced", "unknown",
        "pr.opened", "review.pool", "review.accept", "task.grant", "team.member",
    }


def test_read_models_reject_unknown_fields_and_keep_error_codes(http_board):
    task = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    for path in ("boards", "overview", "tasks", f"tasks/{task}", f"tasks/{task}/events", "activity", "pending", "presence"):
        response = http_board.call("GET", f"/api/v1/{path}?unexpected=marker", headers=headers)
        assert response.status == 400, path
        assert response.data == {"error": {"code": "invalid_input", "message": "Invalid request."}}, path

    for path in ("boards", "tasks", f"tasks/{task}/events", "activity", "pending", "presence"):
        response = http_board.call("GET", f"/api/v1/{path}?before=" + "a" * (MAX_CURSOR_BYTES + 1), headers=headers)
        assert response.status == 400, path
        assert response.data["error"]["code"] == "invalid_cursor", path


@pytest.mark.parametrize("query", [
    "overview?before=marker",
    "tasks?unexpected=marker&before=" + "a" * (MAX_CURSOR_BYTES + 1),
])
def test_unknown_query_fields_take_precedence_over_cursor_errors(http_board, query):
    response = http_board.call("GET", f"/api/v1/{query}", headers=http_board.owner_headers())
    assert response.status == 400
    assert response.data == {"error": {"code": "invalid_input", "message": "Invalid request."}}


@pytest.mark.parametrize("path", ["tasks/{task_id}", "tasks/{task_id}/events"])
def test_task_paths_declare_the_store_id_bound(schema, path):
    parameters = schema["paths"][f"/api/v1/{path}"]["get"]["parameters"]
    param = next(parameter for parameter in parameters if parameter["name"] == "task_id")
    assert param["in"] == "path"
    assert param["schema"]["maxLength"] == len("T9223372036854775807")


def test_task_path_bounds_preserve_public_errors(http_board):
    headers = http_board.owner_headers()
    for suffix in ("", "/events"):
        largest = http_board.call("GET", "/api/v1/tasks/T9223372036854775807" + suffix, headers=headers)
        overlong = http_board.call("GET", "/api/v1/tasks/T92233720368547758070" + suffix, headers=headers)
        assert (largest.status, largest.data["error"]["code"]) == (404, "not_found")
        assert (overlong.status, overlong.data["error"]["code"]) == (400, "invalid_input")
