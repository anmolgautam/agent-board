"""Exercise the CLI attachment wire contract on a disposable Unix-socket board."""

from contextlib import closing
import json
from urllib.parse import unquote

import pytest

from agent_board.attachment_files import BlobFiles, MAX_FILE_BYTES
from agent_board.client import UnixConnection
from agent_board.paths import Paths
from agent_board.store import Store, open_read_connection
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board
from test_attachment_types import _png
from test_store_rooms import room


_MEDIA_TYPE = "application/vnd.agent-board.attachments.v1"
_FILENAME = "résumé.png"


def _envelope(fields, files, content):
    manifest = json.dumps({"fields": fields, "files": files}).encode("utf-8")
    return len(manifest).to_bytes(4, "big") + manifest + content


def _post_with_attachment(http_board, subject, actor, content, *, size=None):
    return http_board.call(
        "POST", f"/tasks/{subject}/post", as_agent=actor, headers={"Content-Type": _MEDIA_TYPE},
        body=_envelope({"text": "Preview of the report"},
                       [{"filename": _FILENAME, "byte_size": len(content) if size is None else size}], content),
    )


def _stored_attachments(http_board):
    root = BlobFiles(http_board.database).root
    with closing(open_read_connection(http_board.database)) as db:
        rows = db.execute("SELECT count(*) FROM attachments").fetchone()[0]
    return rows, sorted(path.relative_to(root) for path in root.rglob("*") if path.is_file())


def test_png_is_discovered_and_downloaded_by_another_agent(http_board):
    task = http_board.create()["task_id"]
    png = _png()
    posted = _post_with_attachment(http_board, task, BUILDER, png)
    assert posted.status == 200, posted.data
    event_id = posted.data["id"]

    thread = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=REVIEWER)["events"]
    thread_event = next(event for event in thread if event["id"] == event_id)
    attachment, = thread_event["attachments"]
    direct_event = http_board.ok("GET", f"/events/{event_id}", as_agent=REVIEWER)
    assert direct_event["attachments"] == [attachment]
    assert attachment == {
        "id": attachment["id"], "filename": _FILENAME, "media_type": "image/png",
        "byte_size": len(png), "availability": "available",
    }
    assert attachment["id"].startswith("a-")

    with closing(UnixConnection(Paths().socket, timeout=5)) as connection:
        connection.request("GET", f"/attachments/{attachment['id']}", headers={
            "Authorization": "Bearer " + http_board.tokens[REVIEWER],
        })
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "application/octet-stream"
        assert response.getheader("Content-Length") == str(len(png))
        disposition = response.getheader("Content-Disposition")
        assert disposition is not None and disposition.startswith("attachment;")
        assert "filename=" in disposition and disposition.isascii()
        encoded_filename = disposition.split("filename*=", 1)[1].split(";", 1)[0].strip()
        charset, _, name = encoded_filename.split("'", 2)
        assert charset.lower() == "utf-8"
        assert unquote(name) == _FILENAME
        assert response.read() == png


def test_ordinary_json_posts_on_tasks_and_rooms_keep_their_format(http_board):
    task = http_board.create()["task_id"]
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        room_id = room(store)

    for subject, actor in ((task, BUILDER), (room_id, COORDINATOR)):
        post = http_board.ok("POST", f"/tasks/{subject}/post", as_agent=actor, body={"text": "A short update"})
        assert post["type"] == "post"
        assert post["data"]["text"] == "A short update"
        assert "attachments" not in post
    assert _stored_attachments(http_board) == (0, [])


def test_room_post_with_attachment_is_refused_before_storage(http_board):
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        room_id = room(store)
    thread = f"/tasks/{room_id}/thread"
    original = http_board.ok("GET", thread, as_agent=COORDINATOR)

    refused = _post_with_attachment(http_board, room_id, COORDINATOR, _png())

    assert refused.status == 400
    assert refused.data["error"] == "attachments_scope_unsupported"
    assert http_board.ok("GET", thread, as_agent=COORDINATOR) == original
    assert _stored_attachments(http_board) == (0, [])


@pytest.mark.parametrize(("size", "status", "error"), [
    (0, 400, "invalid_input"),
    (MAX_FILE_BYTES + 1, 413, "attachment_too_large"),
])
def test_invalid_attachment_declarations_do_not_write_events_or_files(http_board, size, status, error):
    task = http_board.create()["task_id"]
    thread = f"/tasks/{task}/thread"
    original = http_board.ok("GET", thread, as_agent=REVIEWER)

    refused = _post_with_attachment(http_board, task, BUILDER, b"", size=size)

    assert refused.status == status
    assert refused.data["error"] == error
    assert http_board.ok("GET", thread, as_agent=REVIEWER) == original
    assert _stored_attachments(http_board) == (0, [])
