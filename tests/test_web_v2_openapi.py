from pathlib import Path

from agent_board.web_api.generate import openapi_bytes

OPENAPI = Path(__file__).resolve().parents[1] / "web-v2" / "openapi.json"


def test_checked_in_openapi_matches_offline_export():
    expected = openapi_bytes()
    assert expected == openapi_bytes()
    assert OPENAPI.read_bytes() == expected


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
