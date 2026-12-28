"""Exercise the CLI attachment wire contract on a disposable Unix-socket board."""

from contextlib import closing
import json
from urllib.parse import unquote

import pytest

from agent_board.attachment_files import BlobFiles, MAX_FILE_BYTES
from agent_board.client import UnixConnection, _AttachmentConnection
from agent_board.paths import Paths
from agent_board.store import Store, open_read_connection
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board
from test_attachment_types import _png
from test_store_rooms import room
from waits import MUST_HAPPEN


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

    png = _png()
    payload = _envelope({"text": "Preview of the report"}, [{"filename": _FILENAME, "byte_size": len(png)}], png)
    # Room uploads are refused from the headers. Declare an upload and leave
    # the body unsent so the response must arrive before the server reads it.
    refused = http_board.call(
        "POST", f"/tasks/{room_id}/post", as_agent=COORDINATOR,
        headers={"Content-Type": _MEDIA_TYPE, "Content-Length": str(len(payload))},
    )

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


@pytest.mark.parametrize("transfer", ["upload", "download"])
def test_transfer_leaves_the_only_short_slot_free(transfer, request, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    from agent_board.attachment_files import BlobFiles

    monkeypatch.setenv("BOARD_MAX_REQUESTS", "1")
    board = request.getfixturevalue("http_board")
    task = board.create()["task_id"]
    png = _png()
    entered, release = Event(), Event()
    if transfer == "upload":
        original_stage = Store.stage_attachments

        @contextmanager
        def slow_stage(store, files):
            entered.set()
            assert release.wait(MUST_HAPPEN)
            with original_stage(store, files) as result:
                yield result

        monkeypatch.setattr(Store, "stage_attachments", slow_stage)
        def perform():
            return _post_with_attachment(board, task, BUILDER, png).status
    else:
        attachment = _post_with_attachment(board, task, BUILDER, png).data["attachments"][0]["id"]
        original_verify = BlobFiles.verify
        def slow_verify(blobs, stream, digest):
            entered.set()
            assert release.wait(MUST_HAPPEN)
            return original_verify(blobs, stream, digest)

        monkeypatch.setattr(BlobFiles, "verify", slow_verify)
        def perform():
            with closing(UnixConnection(Paths().socket, timeout=5)) as connection:
                connection.request("GET", f"/attachments/{attachment}", headers={"Authorization": "Bearer " + board.tokens[REVIEWER]})
                response = connection.getresponse()
                assert response.read() == png
                return response.status

    with ThreadPoolExecutor(max_workers=1) as executor:
        transfer_result = executor.submit(perform)
        try:
            assert entered.wait(MUST_HAPPEN)
            short = board.call("GET", "/whoami", as_agent=COORDINATOR)
        finally:
            release.set()
        assert transfer_result.result(timeout=4) == 200
        assert short.status == 200


def test_unknown_attachment_version_is_refused_without_posting(http_board, monkeypatch):
    task = http_board.create()["task_id"]
    path = f"/tasks/{task}/thread"
    before = http_board.ok("GET", path, as_agent=BUILDER)
    body = b'{"text":"future client"}'
    headers = {
        "Authorization": "Bearer " + http_board.tokens[BUILDER],
        "Content-Type": "application/vnd.agent-board.attachments.v2",
    }
    with closing(_AttachmentConnection(Paths().socket, timeout=2)) as connection:
        send = connection.send

        def refuse_body(data):
            if data == body:
                # Headers are already sent. Simulate the refusal racing the body write.
                raise BrokenPipeError()
            send(data)

        monkeypatch.setattr(connection, "send", refuse_body)
        connection.request("POST", f"/tasks/{task}/post", body=body, headers=headers)
        with connection.getresponse() as reply:
            assert (reply.status, json.load(reply).get("error")) == (400, "invalid_input")
    assert http_board.ok("GET", path, as_agent=BUILDER) == before


def test_permit_limits_and_duplicate_release():
    from threading import Condition, BoundedSemaphore, local
    from types import SimpleNamespace

    from agent_board.errors import Busy
    from agent_board.server_attachments import TransferSlots
    from agent_board.server_capacity import ConnectionSlot

    board = SimpleNamespace(_changed=Condition(), _worker_slot=local())
    short = BoundedSemaphore(1)
    slots = TransferSlots(2, 1)
    assert short.acquire(blocking=False)
    board._worker_slot.current = ConnectionSlot(short)
    with slots.reserve(board, "first"):
        assert short.acquire(blocking=False)
        held = board._worker_slot.current.pool
        del board._worker_slot.current
        with pytest.raises(Busy):
            with slots.reserve(board, "first"):
                pytest.fail("same principal admitted twice")
        with slots.reserve(board, "second"):
            with pytest.raises(Busy):
                with slots.reserve(board, "third"):
                    pytest.fail("total cap exceeded")
    held.release()
    with pytest.raises(ValueError, match="already released"):
        held.release()
    with slots.reserve(board, "first"):
        pass


@pytest.mark.parametrize("transfer", ["upload", "download"])
def test_cancelled_transfer_releases_permit(http_board, monkeypatch, transfer):
    from threading import Event

    from agent_board import attachment_envelope, server_attachments

    task = http_board.create()["task_id"]
    png = _png()
    attachment = _post_with_attachment(http_board, task, BUILDER, png).data["attachments"][0]["id"]
    entered, finish, released = Event(), Event(), Event()
    original_release = server_attachments._TransferPermit.release

    def observe_release(permit):
        original_release(permit)
        released.set()

    monkeypatch.setattr(server_attachments._TransferPermit, "release", observe_release)
    if transfer == "upload":
        original_read = attachment_envelope.read_files

        def read_files(stream, entries):
            entered.set()
            assert finish.wait(MUST_HAPPEN)
            return original_read(stream, entries)

        monkeypatch.setattr(attachment_envelope, "read_files", read_files)
    else:
        original_verify = BlobFiles.verify

        def verify(blobs, stream, digest):
            entered.set()
            assert finish.wait(MUST_HAPPEN)
            return original_verify(blobs, stream, digest)

        monkeypatch.setattr(BlobFiles, "verify", verify)

    try:
        with closing(UnixConnection(Paths().socket, timeout=4)) as conn:
            headers = {"Authorization": "Bearer " + http_board.tokens[BUILDER]}
            if transfer == "upload":
                bundle = _envelope({"text": "cancelled upload"}, [{"filename": _FILENAME, "byte_size": len(png)}], png)
                headers.update({"Content-Type": _MEDIA_TYPE, "Content-Length": str(len(bundle))})
                conn.request("POST", f"/tasks/{task}/post", body=bundle[:-len(png)], headers=headers)
            else:
                conn.request("GET", f"/attachments/{attachment}", headers=headers)
            assert entered.wait(MUST_HAPPEN)
    finally:
        finish.set()

    assert released.wait(3)
    assert _stored_attachments(http_board)[0] == 1
    if transfer == "upload":
        assert _post_with_attachment(http_board, task, BUILDER, png).status == 200
    else:
        with closing(UnixConnection(Paths().socket, timeout=4)) as conn:
            conn.request("GET", f"/attachments/{attachment}", headers={"Authorization": "Bearer " + http_board.tokens[BUILDER]})
            assert conn.getresponse().read() == png


@pytest.mark.parametrize("transfer", ["upload", "download"])
def test_expired_attachment_work_is_refused_before_commit_or_headers(http_board, monkeypatch, transfer):
    from contextlib import contextmanager
    from time import monotonic

    from agent_board import server_attachments

    task = http_board.create()["task_id"]
    png = _png()
    attachment = _post_with_attachment(http_board, task, BUILDER, png).data["attachments"][0]["id"]
    instant = [monotonic()]
    monkeypatch.setattr(server_attachments, "monotonic", lambda: instant[0])
    if transfer == "upload":
        original_stage, original_auth = Store.stage_attachments, Store.authenticated
        staged = False

        @contextmanager
        def mark_staged(store, files):
            nonlocal staged
            with original_stage(store, files) as prepared:
                staged = True
                yield prepared

        @contextmanager
        def lock_after_deadline(store, proof):
            with original_auth(store, proof) as agent:
                if staged:
                    instant[0] += 31
                yield agent

        monkeypatch.setattr(Store, "stage_attachments", mark_staged)
        monkeypatch.setattr(Store, "authenticated", lock_after_deadline)
        reply = _post_with_attachment(http_board, task, BUILDER, png)
        assert reply.status == 400 and reply.data["error"] == "invalid_input"
        assert _stored_attachments(http_board)[0] == 1
    else:
        original = BlobFiles.verify

        def verify_after_deadline(blobs, stream, digest):
            instant[0] += 31
            return original(blobs, stream, digest)

        monkeypatch.setattr(BlobFiles, "verify", verify_after_deadline)
        reply = http_board.call("GET", f"/attachments/{attachment}", as_agent=REVIEWER)
        assert reply.data["error"] == "busy"


def test_completed_download_updates_presence(http_board, monkeypatch):
    from threading import Event

    from agent_board.server import BoardService

    task = http_board.create()["task_id"]
    png = _png()
    attachment = _post_with_attachment(http_board, task, BUILDER, png).data["attachments"][0]["id"]
    flushed = Event()
    original = BoardService.flush_seen

    def flush_seen(board, observation):
        original(board, observation)
        if observation.name == REVIEWER:
            flushed.set()

    monkeypatch.setattr(BoardService, "flush_seen", flush_seen)
    with closing(UnixConnection(Paths().socket, timeout=4)) as conn:
        conn.request("GET", f"/attachments/{attachment}", headers={"Authorization": "Bearer " + http_board.tokens[REVIEWER]})
        assert conn.getresponse().read() == png
    assert flushed.wait(MUST_HAPPEN)


def test_revoked_attachment_access_returns_the_usual_missing_file_reply(http_board, monkeypatch):
    from agent_board.errors import NotFound

    task = http_board.create()["task_id"]
    attachment = _post_with_attachment(http_board, task, BUILDER, _png()).data["attachments"][0]["id"]
    original = Store._authorize_event
    checks = 0

    def authorize_event(store, actor, event_id):
        nonlocal checks
        checks += 1
        if checks == 2:
            raise NotFound("Unknown event", why="unknown_event")
        return original(store, actor, event_id)

    monkeypatch.setattr(Store, "_authorize_event", authorize_event)
    reply = http_board.call("GET", f"/attachments/{attachment}", as_agent=REVIEWER)
    assert checks == 2
    assert (reply.status, reply.data) == (404, {"error": "not_found"})


def test_resuming_uploading_window_before_commit_leaves_task_unchanged(http_board, monkeypatch):
    from contextlib import contextmanager

    task = http_board.create()["task_id"]
    path = f"/tasks/{task}/thread"
    before = http_board.ok("GET", path, as_agent=REVIEWER)
    selector = http_board.tokens[BUILDER].split(".", 1)[0]
    session = Paths().read_session(selector)
    original = Store.stage_attachments

    @contextmanager
    def resume_during_staging(store, files):
        with original(store, files) as prepared:
            store.resume(session, "codex")
            yield prepared

    monkeypatch.setattr(Store, "stage_attachments", resume_during_staging)
    reply = _post_with_attachment(http_board, task, BUILDER, _png())
    assert (reply.status, reply.data["error"]) == (409, "session_replaced")
    assert _stored_attachments(http_board) == (0, [])
    assert http_board.ok("GET", path, as_agent=REVIEWER) == before
