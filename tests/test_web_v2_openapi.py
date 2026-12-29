from pathlib import Path

from agent_board.web_api.generate import openapi_bytes

OPENAPI = Path(__file__).resolve().parents[1] / "web-v2" / "openapi.json"


def test_checked_in_openapi_matches_offline_export():
    expected = openapi_bytes()
    assert expected == openapi_bytes()
    assert OPENAPI.read_bytes() == expected


def test_presence_schema_exposes_only_public_wake_state_and_reason():
    import json

    models = json.loads(openapi_bytes())["components"]["schemas"]
    item = models["PresenceItem"]
    assert "wake" not in item["required"]
    assert item["properties"]["wake"]["anyOf"] == [
        {"$ref": "#/components/schemas/PresenceWake"}, {"type": "null"},
    ]
    wake = models["PresenceWake"]["properties"]
    assert set(wake) == {"state", "unavailable_reason", "expires_at"}
    assert set(wake["state"]["enum"]) == {"pending", "approved", "verified", "off", "stale", "expired", "failed", "unavailable"}
    assert set(wake["unavailable_reason"]["anyOf"][0]["enum"]) == {
        "terminal_channel_required", "channel_disconnected", "unsupported_tool", "codex_unavailable", "wake_on_hold",
    }


def test_presence_schema_names_the_wake_limit_and_the_next_wake():
    import json

    models = json.loads(openapi_bytes())["components"]["schemas"]
    item = models["PresenceItem"]
    assert "wake_limit" not in item["required"]
    assert item["properties"]["wake_limit"]["anyOf"] == [{"$ref": "#/components/schemas/PresenceWakeLimit"}, {"type": "null"}]
    limit = models["PresenceWakeLimit"]
    assert set(limit["required"]) == set(limit["properties"]) == {"limit", "next_wake_at"}
    assert set(limit["properties"]["limit"]["enum"]) == {"hour", "day"}


def test_docs_schema_exposes_raw_media_json_errors_and_typed_fields():
    import json

    schema = json.loads(OPENAPI.read_bytes())
    path = "/api/v1/docs/{doc_id}/versions/{version}/raw"
    op = schema["paths"][path]["get"]
    assert op["responses"]["200"]["content"] == {"text/plain": {"schema": {"type": "string"}}}
    assert "application/json" in op["responses"]["404"]["content"]
    models = schema["components"]["schemas"]
    assert models["DocVersion"]["properties"]["version"]["type"] == "string"
    assert models["DocVersion"]["properties"]["cause"]["anyOf"] == [{"$ref": "#/components/schemas/Run"}, {"type": "null"}]
    assert set(models["DocDiff"]["properties"]) == {"from", "to", "status", "from_raw", "to_raw", "hunks"}
    assert set(models["DocBody"]["properties"]) == {"version", "status", "blocks", "raw"}


def test_attachment_schema_describes_optional_metadata_and_byte_responses():
    import json

    schema = json.loads(openapi_bytes())
    operation = schema["paths"]["/api/v1/attachments/{attachment_id}"]["get"]
    assert operation["operationId"] == "getAttachment"
    responses = operation["responses"]
    assert set(responses["200"]["content"]) == {
        "application/octet-stream", "application/pdf", "text/plain",
        "image/png", "image/jpeg", "image/webp", "image/gif",
    }
    assert responses["410"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    models = schema["components"]["schemas"]
    assert set(models["EventAttachment"]["properties"]) == {"id", "filename", "media_type", "byte_size", "availability"}
    for name in ("VerdictEvent", "TextEvent", "QuestionAskEvent", "QuestionAnswerEvent"):
        model = models[name]
        assert "attachments" not in model["required"]
        assert model["properties"]["attachments"]["maxItems"] == 5
