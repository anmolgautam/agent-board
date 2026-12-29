"""OpenAPI and validation contracts for the public read models."""

import asyncio
from contextlib import closing
import json
from types import SimpleNamespace

import pytest
from starlette.types import ASGIApp, Message

from agent_board.store import Store
from agent_board.store_common import MAX_MESSAGE_BYTES, MAX_PAGE_SIZE
from agent_board.store_threads import AllBoards
from agent_board.web_api import create_api_app
from agent_board.web_api.context import owner_context
from agent_board.web_api.pagination import MAX_CURSOR_BYTES, CursorCodec


@pytest.fixture(scope="module")
def schema():
    return create_api_app().openapi()


@pytest.fixture
def validation_app(tmp_path):
    app = create_api_app()
    with closing(Store(tmp_path / "validation.sqlite")) as store:
        async def read(projection):
            return projection(store._db)

        async def owner():
            return SimpleNamespace(scope=AllBoards(), cursors=CursorCodec(b"test", "test"), now=0, read=read)

        # Supply an authorized context so worker deadlines cannot preempt model validation.
        app.dependency_overrides[owner_context] = owner
        yield app


def _get(app: ASGIApp, target: str) -> tuple[int, dict]:
    path, _, query = target.partition("?")
    scope = {
        "type": "http", "method": "GET", "scheme": "http", "path": f"/api/v1/{path}",
        "headers": [], "query_string": query.encode("ascii"),
    }
    messages: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    return messages[0]["status"], json.loads(messages[1]["body"])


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
        "pr.opened", "review.pool", "review.accept", "review.withdraw", "task.grant", "team.member",
        "claim.released", "task.move", "task.own", "doc.create", "doc.update", "doc.restore", "doc.comment",
        "doc.resolve", "doc.review.request", "doc.review.verdict",
    }


def test_read_models_reject_unknown_fields_and_keep_error_codes(validation_app):
    for path in ("boards", "overview", "tasks", "tasks/T1", "tasks/T1/events", "activity", "pending", "presence"):
        status, data = _get(validation_app, f"{path}?unexpected=marker")
        assert status == 400, path
        assert data == {"error": {"code": "invalid_input", "message": "Invalid request."}}, path

    for path in ("boards", "tasks", "tasks/T1/events", "activity", "pending", "presence"):
        status, data = _get(validation_app, f"{path}?before=" + "a" * (MAX_CURSOR_BYTES + 1))
        assert status == 400, path
        assert data["error"]["code"] == "invalid_cursor", path


@pytest.mark.parametrize("query", [
    "overview?before=marker",
    "tasks?unexpected=marker&before=" + "a" * (MAX_CURSOR_BYTES + 1),
])
def test_unknown_query_fields_take_precedence_over_cursor_errors(validation_app, query):
    status, data = _get(validation_app, query)
    assert status == 400
    assert data == {"error": {"code": "invalid_input", "message": "Invalid request."}}


@pytest.mark.parametrize("path", ["tasks/{task_id}", "tasks/{task_id}/events"])
def test_task_paths_declare_the_store_id_bound(schema, path):
    parameters = schema["paths"][f"/api/v1/{path}"]["get"]["parameters"]
    param = next(parameter for parameter in parameters if parameter["name"] == "task_id")
    assert param["in"] == "path"
    assert param["schema"]["maxLength"] == len("T9223372036854775807")


def test_task_path_bounds_preserve_public_errors(validation_app):
    for suffix in ("", "/events"):
        status, data = _get(validation_app, "tasks/T9223372036854775807" + suffix)
        assert (status, data["error"]["code"]) == (404, "not_found")
        status, data = _get(validation_app, "tasks/T92233720368547758070" + suffix)
        assert (status, data["error"]["code"]) == (400, "invalid_input")
