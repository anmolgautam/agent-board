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
    assert set(wake) == {"state", "unavailable_reason", "expires_at", "board"}
    assert set(wake["state"]["enum"]) == {"pending", "approved", "verified", "off", "stale", "expired", "failed", "unavailable"}
    assert set(wake["unavailable_reason"]["anyOf"][0]["enum"]) == {
        "terminal_channel_required", "channel_disconnected", "unsupported_tool", "codex_unavailable", "wake_on_hold",
        "other_project",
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


def _models():
    import json

    return json.loads(openapi_bytes())["components"]["schemas"]


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def test_the_lane_names_what_does_not_work_and_a_fix_for_each():
    models = _models()
    needs = models["NeedsYou"]
    assert set(needs["required"]) == set(needs["properties"]) == {
        "count", "capped", "problems", "decisions", "merges", "wake_requests", "unreachable", "wakes",
    }
    assert needs["properties"]["problems"]["$ref"] == _ref("PresenceCount")["$ref"]
    agent = models["UnreachableAgent"]
    assert set(agent["required"]) == set(agent["properties"]) == {
        "agent", "app", "board", "state", "work", "subject", "since", "picked_up_at", "last_seen_at", "helper_of", "more", "fix",
    }
    assert agent["properties"]["state"]["enum"] == ["not_reachable", "no_answer", "not_listening", "chat_ended"]
    assert agent["properties"]["work"]["enum"] == ["review", "doc_review", "assignment", "fix", "claim", "answer", "question"]
    assert set(models["WorkSubject"]["required"]) == {"kind", "id", "title"}
    wake = models["EndingWake"]
    assert set(wake["required"]) == set(wake["properties"]) == {"agent", "app", "board", "ends_at", "over", "fix"}
    fix = models["Fix"]
    assert set(fix["required"]) == set(fix["properties"]) == {"say", "text", "kind", "then"}
    assert "fix" in models["WakeRequest"]["required"]


def test_boards_and_agents_can_say_that_the_answer_is_not_known():
    models = _models()
    assert models["BoardItem"]["properties"]["needs_you"]["$ref"] == _ref("PresenceCount")["$ref"]
    agent = models["PresenceItem"]
    assert {"needs_you", "fix"} <= set(agent["required"])
    assert agent["properties"]["needs_you"]["anyOf"] == [{"type": "boolean"}, {"type": "null"}]
    assert agent["properties"]["fix"]["anyOf"] == [_ref("Fix"), {"type": "null"}]
    assert {"type": "null"} in models["PresenceReview"]["properties"]["picked_up_at"]["anyOf"]


def test_a_commit_link_says_why_it_has_no_address():
    link = _models()["CommitLink"]
    assert set(link["required"]) == {"commit", "url", "state"}
    assert link["properties"]["state"]["enum"] == ["github", "not_seen", "no_link"]


def test_a_task_says_when_its_review_was_picked_up_only_while_it_is_in_review():
    task = _models()["TaskSummary"]
    assert "review_picked_up_at" not in task["required"]
    assert {"type": "null"} in task["properties"]["review_picked_up_at"]["anyOf"]
