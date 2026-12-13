import asyncio
from contextlib import closing
import logging
from pathlib import Path
import sqlite3

import pytest

from helpers_server import http_board
from starlette.requests import Request

from agent_board.store import Store
from agent_board.store_threads import AllBoards
from agent_board.web_api import _error
from agent_board.web_api.tasks import read_activity, read_task_detail, read_task_events


@pytest.mark.parametrize("stored", ['{"old":"legacy-marker"}', 'legacy-marker'], ids=["partial", "invalid-json"])
def test_migrated_v3_history_with_partial_payloads(tmp_path, caplog, allow_legacy_payload_fallback, stored):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.executescript((Path(__file__).parent / "fixtures/v3/board.sql").read_text())
        event_id, task_id = db.execute("SELECT id, task_id FROM events WHERE type='task.create' LIMIT 1").fetchone()
        db.execute("UPDATE events SET data=? WHERE id=?", (stored, event_id))
    with closing(Store(path)) as store:
        scope = AllBoards()
        public_id = f"T{task_id}"
        thread = read_task_events(store._db, scope, public_id, limit=50)
        activity = read_activity(store._db, scope, limit=50, now=100)
        for page in (thread, activity):
            item = dict(page)[event_id]
            assert item.type == "unknown"
            assert item.task_id == public_id
            assert item.payload.model_dump() == {}
            assert any(other.type != "unknown" for _, other in page)
        expected = f"event_payload_invalid event_id=e-{event_id} type=task.create"
        assert caplog.messages.count(expected) == 2
        assert "legacy-marker" not in caplog.text
        detail = read_task_detail(store._db, scope, public_id, now=0)
        assert (detail.title, detail.brief) == ("", "")


def test_internal_failure_logs_only_static_code(caplog):
    marker = "synthetic event marker"
    response = asyncio.run(_error(Request({"type": "http"}), ValueError(marker)))
    assert response.status_code == 500
    assert "internal_error" in caplog.text
    assert marker not in caplog.text
    assert marker.encode() not in response.body


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_owner_read_omits_request_text_from_logs(http_board, caplog, level):
    marker = "synthetic-board-marker"
    logger = logging.getLogger("uvicorn.access")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(level, logger="uvicorn.access"):
            headers = http_board.owner_headers()
            response = http_board.call("GET", "/api/v1/tasks?board=" + marker, headers=headers)
    finally:
        logger.removeHandler(caplog.handler)
    assert response.status == 404
    logged_query = any(marker in record.getMessage() or "/login?" in record.getMessage() for record in caplog.records)
    assert not logged_query


def test_invalid_event_metadata_stays_a_projection_error(caplog):
    from pydantic import ValidationError

    from agent_board.web_api.tasks import _event_fields

    row = {"type": "post", "id": 1, "created_at": 0, "author": 42, "thread_id": 1, "cause": None, "payload": "{}"}
    with pytest.raises(ValidationError):
        _event_fields(row, board="example", task=True)
    assert "event_payload_invalid" not in caplog.text
