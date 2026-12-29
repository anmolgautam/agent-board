"""Exercise owner attachments through an isolated board and the original asset store."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
from threading import Barrier, Event
from urllib.parse import urlsplit

import pytest

from agent_board.store import Store
from agent_board.store_threads import Boards
from agent_board.web_api import attachments
from agent_board.web_api.context import ApiState
from conftest import BUILDER
from helpers_server import http_board
from test_attachment_types import _gif, _jpeg, _pdf, _png, _vp8l, _webp
from waits import MUST_HAPPEN

_CSP = "sandbox; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_MARKDOWN = b"# Attachment fixture\n\nA normal Markdown document.\n"


def _post(board, task, filename, content):
    with closing(Store(board.database, clock=board.clock)) as store:
        with store.stage_attachments([(filename, content)]) as staged:
            event = store.post(BUILDER, task, "Draft", attachments=staged)
        return event.id, store.attachment_metadata(BUILDER, event.id)[0].id


def _request(board, path, headers):
    origin = urlsplit(board.origin)
    with closing(HTTPConnection(origin.hostname, origin.port, timeout=5)) as conn:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        return response.status, response.headers, response.read()


@pytest.fixture
def attached(http_board):
    task = http_board.create()["task_id"]
    event, attachment = _post(http_board, task, "Résumé.md", _MARKDOWN)
    return task, event, attachment


def test_owner_download_returns_the_exact_uploaded_bytes(http_board, attached):
    _, _, attachment = attached
    status, headers, body = _request(http_board, f"/api/v1/attachments/{attachment}",
                                     {**http_board.owner_headers(), "Range": "bytes=0-5"})
    assert status == 200 and body == _MARKDOWN
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Length"] == str(len(_MARKDOWN))
    assert headers["Content-Disposition"] == "attachment; filename=\"R_sum_.md\"; filename*=UTF-8''R%C3%A9sum%C3%A9.md"
    assert headers["Accept-Ranges"] == "none"
    assert "Content-Range" not in headers
    _assert_safety_headers(headers)


def _assert_safety_headers(headers):
    assert headers["Content-Security-Policy"] == _CSP
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert headers["Referrer-Policy"] == "no-referrer"


@pytest.mark.parametrize(("filename", "content", "media"), [
    ("preview.png", _png(), "image/png"),
    ("preview.jpg", _jpeg(), "image/jpeg"),
    ("preview.gif", _gif(), "image/gif"),
    ("preview.webp", _webp(_vp8l()), "image/webp"),
    ("preview.pdf", _pdf(), "application/pdf"),
    ("preview.md", _MARKDOWN, "text/plain; charset=utf-8"),
])
def test_previews_use_only_the_approved_media(http_board, filename, content, media):
    task = http_board.create()["task_id"]
    _, attachment = _post(http_board, task, filename, content)
    status, headers, body = _request(http_board, f"/api/v1/attachments/{attachment}?view=preview", http_board.owner_headers())
    assert status == 200 and body == content
    assert headers["Content-Type"] == media
    assert headers["Content-Disposition"].startswith('inline; filename="')
    _assert_safety_headers(headers)


@pytest.mark.parametrize(("filename", "content"), [
    ("report.txt", b"Plain text"),
    ("report.md", b"x" * (128 * 1024 + 1)),
])
def test_files_without_a_preview_still_download(http_board, filename, content, monkeypatch):
    task = http_board.create()["task_id"]
    _, attachment = _post(http_board, task, filename, content)
    path = f"/api/v1/attachments/{attachment}"
    owner = http_board.owner_headers()
    original = attachments.open_scoped_attachment_descriptor
    file_reads = []

    class ObservedStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *exc):
            return self.stream.__exit__(*exc)

        def read(self, limit):
            file_reads.append(limit)
            return self.stream.read(limit)

    def observe(*args):
        meta, stream, digest = original(*args)
        return meta, ObservedStream(stream), digest

    monkeypatch.setattr(attachments, "open_scoped_attachment_descriptor", observe)
    status, _, body = _request(http_board, path + "?view=preview", owner)
    assert file_reads == []
    assert status == 406 and json.loads(body)["error"]["code"] == "not_acceptable"
    assert _request(http_board, path, owner)[2] == content


def test_unauthenticated_and_out_of_scope(http_board, attached, monkeypatch):
    task, _, attachment = attached
    path = f"/api/v1/attachments/{attachment}"
    denied = http_board.call("GET", path)
    assert denied.status == 401 and denied.data["error"]["code"] == "unauthorized"
    owner = http_board.owner_headers()

    monkeypatch.setattr(ApiState, "_visibility", lambda _: Boards(frozenset({"elsewhere"})))
    ordinary_404 = http_board.call("GET", "/api/v1/attachments/a-999", headers=owner)
    assert ordinary_404.status == 404 and ordinary_404.data["error"]["code"] == "not_found"
    for candidate in (path, "/api/v1/attachments/a-0", "/api/v1/attachments/unknown", "/api/v1/attachments/a-9223372036854775808"):
        status, _, body = _request(http_board, candidate, owner)
        assert status == 404
        assert json.loads(body) == ordinary_404.data
    assert http_board.call("GET", f"/api/v1/tasks/{task}/events", headers=owner).status == 404


@pytest.mark.parametrize("mode", ["pruned", "missing", "damaged"])
def test_unavailable_bytes_have_the_same_410_without_reflecting_content(http_board, attached, mode, caplog):
    _, _, attachment = attached
    with closing(Store(http_board.database, clock=http_board.clock)) as store, store._write():
        if mode == "pruned":
            store._db.execute("UPDATE attachments SET pruned_at=101")
        else:
            digest = store._db.execute("SELECT hex(sha256) FROM attachments").fetchone()[0].lower()
            blob = store.blobs.root / "sha256" / digest[:2] / digest
            if mode == "missing":
                blob.unlink()
            else:
                blob.chmod(0o600)
                blob.write_bytes(b"z" * len(_MARKDOWN))
                blob.chmod(0o400)
    status, headers, body = _request(http_board, f"/api/v1/attachments/{attachment}", http_board.owner_headers())
    assert status == 410
    assert json.loads(body)["error"]["code"] == "attachment_unavailable"
    assert "Content-Disposition" not in headers
    for sentinel in ("Résumé", "Attachment fixture"):
        assert sentinel not in caplog.text
        assert sentinel not in body.decode()


def test_authority_is_rechecked_before_sending_file_bytes(http_board, attached, monkeypatch):
    _, _, attachment = attached
    original = attachments.open_scoped_attachment_descriptor

    def revoke(*args):
        opened = original(*args)
        monkeypatch.setattr(ApiState, "_visibility", lambda _: Boards(frozenset({"elsewhere"})))
        return opened

    monkeypatch.setattr(attachments, "open_scoped_attachment_descriptor", revoke)
    reply = http_board.call("GET", f"/api/v1/attachments/{attachment}", headers=http_board.owner_headers())
    assert reply.status == 404 and reply.data["error"]["code"] == "not_found"
    assert "Content-Disposition" not in reply.headers


def test_owner_event_pages_add_metadata_only_to_its_parent(http_board, attached):
    task, event, attachment = attached
    owner = http_board.owner_headers()
    expected = [{"id": attachment, "filename": "Résumé.md", "byte_size": len(_MARKDOWN),
                 "media_type": "text/markdown", "availability": "available"}]
    routes = [f"/api/v1/tasks/{task}/events", "/api/v1/activity"]
    for route in routes:
        page = http_board.ok("GET", route, headers=owner)
        entries = page["items"]
        assert next(row for row in entries if row["id"] == event)["attachments"] == expected
        assert any("attachments" not in row for row in entries if row["id"] != event)
        assert "Attachment fixture" not in json.dumps(page)
    # A post is no milestone, so the overview does not list it.
    assert event not in [row["id"] for row in http_board.ok("GET", "/api/v1/overview", headers=owner)["activity"]["items"]]

    page = http_board.ok("GET", f"/api/v1/tasks/{task}/events?limit=1", headers=owner)
    assert page["items"][0]["id"] == event and page["next_cursor"]
    previous = http_board.ok("GET", f"/api/v1/tasks/{task}/events?before={page['next_cursor']}", headers=owner)
    assert all(row["id"] != event and "attachments" not in row for row in previous["items"])


def test_owner_download_lane_refuses_fifth_request_without_holding_page_reads(http_board, attached, monkeypatch):
    _, _, attachment = attached
    entered, release = Barrier(5), Event()
    original = attachments._read_file

    def hold(*args):
        entered.wait(MUST_HAPPEN)
        if not release.wait(MUST_HAPPEN):
            raise TimeoutError
        return original(*args)

    monkeypatch.setattr(attachments, "_read_file", hold)
    owner = http_board.owner_headers()
    path = f"/api/v1/attachments/{attachment}"
    with ThreadPoolExecutor(max_workers=4) as workers:
        pending = [workers.submit(_request, http_board, path, owner) for _ in range(4)]
        try:
            entered.wait(MUST_HAPPEN)
            busy = http_board.call("GET", path, headers=owner)
            assert busy.status == 503 and busy.data["error"]["code"] == "busy"
            assert http_board.ok("GET", "/api/v1/session", headers=owner)["authenticated"]
        finally:
            release.set()
        assert all(item.result(MUST_HAPPEN)[2] == _MARKDOWN for item in pending)


def test_pre_response_deadline_refuses_without_starting_a_byte_response(http_board, attached, monkeypatch):
    _, _, attachment = attached
    release = Event()
    original = attachments._read_file

    def hold(*args):
        if not release.wait(MUST_HAPPEN):
            raise TimeoutError
        return original(*args)

    monkeypatch.setattr(attachments, "_read_file", hold)
    monkeypatch.setattr(attachments, "_TRANSFER_SECONDS", 0.1)
    try:
        busy = http_board.call("GET", f"/api/v1/attachments/{attachment}", headers=http_board.owner_headers())
        assert busy.status == 503 and busy.data["error"]["code"] == "busy"
        assert "Content-Disposition" not in busy.headers
    finally:
        release.set()


def test_verdict_attachment_appears_in_task_detail(http_board):
    from conftest import REVIEWER

    task, claim = http_board.start()
    commit = http_board.make_commit("Change with attached findings")
    review = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                           body={"claim_id": claim, "commit": commit})
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        with store.stage_attachments([("findings.md", _MARKDOWN)]) as staged:
            verdict = store.verdict(REVIEWER, task, commit, "findings", "See notes",
                                    cause=review["id"], attachments=staged)
        attachment = store.attachment_metadata(REVIEWER, verdict.id)[0].id

    detail = http_board.ok("GET", f"/api/v1/tasks/{task}", headers=http_board.owner_headers())
    assert detail["current_verdict"]["id"] == verdict.id
    assert detail["current_verdict"]["attachments"][0]["id"] == attachment
    assert detail["open_findings"][0]["attachments"] == detail["current_verdict"]["attachments"]


def test_max_event_page_keeps_one_lookahead_and_the_byte_budget(http_board, attached, monkeypatch):
    from agent_board.web_api import pagination

    task, _, _ = attached
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        with store.stage_attachments([("other.md", _MARKDOWN)]) as staged:
            for index in range(51):
                store.post(BUILDER, task, f"Update {index}", attachments=staged)

    path = f"/api/v1/tasks/{task}/events?limit=50"
    owner = http_board.owner_headers()
    full_page = http_board.ok("GET", path, headers=owner)
    assert len(full_page["items"]) == 50 and full_page["next_cursor"]
    assert all(len(item["attachments"]) == 1 for item in full_page["items"])
    continuation = http_board.ok("GET", path + f"&before={full_page['next_cursor']}", headers=owner)
    assert len(continuation["items"]) == 3
    assert not ({item["id"] for item in full_page["items"]} & {item["id"] for item in continuation["items"]})

    original = pagination.fit_page

    def fit_limited(*args, **kwargs):
        return original(*args, **kwargs, byte_budget=1_650)

    monkeypatch.setattr("agent_board.web_api.tasks.fit_page", fit_limited)
    status, _, body = _request(http_board, path, owner)
    assert status == 200 and len(body) <= 1_650
    page = json.loads(body)
    assert 0 < len(page["items"]) < 50 and page["next_cursor"]
    assert page["items"] == full_page["items"][-len(page["items"]):]


def test_metadata_queries_follow_the_bounded_scoped_event_windows(http_board, attached):
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.tasks import read_activity, read_task_events
    from test_web_v2_api_tasks import _traced

    task, _, _ = attached
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        for index in range(51):
            store.post(BUILDER, task, f"History {index}")
        db = store._db
        for limit, expected in ((50, [50]), (51, [50, 1])):
            rows, sql = _traced(db, lambda limit=limit: read_task_events(db, AllBoards(), task, limit=limit))
            attachment_queries = [line for line in sql if "FROM attachments" in line]
            batches = [json.loads(line.split("json_each('", 1)[1].split("')", 1)[0]) for line in attachment_queries]
            assert [len(batch) for batch in batches] == expected
            assert [key for batch in batches for key in batch] == [key for key, _ in rows]
        rows, sql = _traced(db, lambda: read_activity(db, Boards(frozenset({"elsewhere"})), limit=50, now=100))
        assert rows == []
        assert all("FROM attachments" not in line for line in sql)


def test_file_size_cap_applies_before_reading_the_blob(http_board, attached, monkeypatch):
    _, _, attachment = attached
    monkeypatch.setattr(attachments, "MAX_FILE_BYTES", len(_MARKDOWN) - 1)
    reply = http_board.call("GET", f"/api/v1/attachments/{attachment}", headers=http_board.owner_headers())
    assert reply.status == 410 and reply.data["error"]["code"] == "attachment_unavailable"


@pytest.mark.parametrize("finish", ["complete", "disconnect", "timeout", "shutdown"])
def test_response_releases_capacity_on_last_chunk_or_aborted_send(monkeypatch, finish):
    import asyncio
    from types import SimpleNamespace

    from starlette.requests import ClientDisconnect

    from agent_board.store_attachments import Attachment

    body = b"x" * (128 * 1024)
    meta = Attachment("a-1", "file.txt", "text/plain", len(body), "available")

    async def run():
        reader = SimpleNamespace(slots=asyncio.BoundedSemaphore(1))
        context = SimpleNamespace(attachments=reader)
        monkeypatch.setattr(attachments, "_read_file", lambda *_: (attachments._headers(meta, False), body))
        monkeypatch.setattr(attachments, "_TRANSFER_SECONDS", 0.1 if finish == "timeout" else 5)
        response = attachments._AttachmentResponse(context, "a-1", False)
        chunks = []

        async def receive():
            pytest.fail("ASGI 2.4 reports disconnects through send")

        async def send(message):
            assert reader.slots.locked()
            if message["type"] != "http.response.body":
                return
            chunks.append(message["body"])
            if len(chunks) == 2:
                if finish == "disconnect":
                    raise BrokenPipeError
                if finish == "timeout":
                    await asyncio.Future()
                if finish == "shutdown":
                    raise asyncio.CancelledError()

        scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
        if finish == "complete":
            await response(scope, receive, send)
            assert b"".join(chunks) == body
        else:
            error = {"disconnect": ClientDisconnect, "timeout": ConnectionAbortedError,
                     "shutdown": asyncio.CancelledError}[finish]
            with pytest.raises(error):
                await response(scope, receive, send)
            assert len(chunks) == 2
        assert not reader.slots.locked()

    asyncio.run(run())


def test_incomplete_http_download_logs_only_attachment_timeout(http_board, monkeypatch, caplog):
    import asyncio
    from http.client import IncompleteRead
    import logging

    original = attachments._chunks

    async def delayed(body):
        async for chunk in original(body):
            yield chunk
            await asyncio.sleep(1)

    monkeypatch.setattr(attachments, "_chunks", delayed)
    monkeypatch.setattr(attachments, "_TRANSFER_SECONDS", 0.2)
    caplog.set_level(logging.WARNING)
    task = http_board.create()["task_id"]
    content = b"a" * (128 * 1024)
    _, attachment = _post(http_board, task, "safe-notes.txt", content)
    origin = urlsplit(http_board.origin)
    with closing(HTTPConnection(origin.hostname, origin.port, timeout=5)) as conn:
        conn.request("GET", f"/api/v1/attachments/{attachment}", headers=http_board.owner_headers())
        response = conn.getresponse()
        assert response.status == 200
        with pytest.raises(IncompleteRead) as failure:
            response.read()
        assert failure.value.partial == content[:64 * 1024]
    assert "attachment_send_deadline duration_ms=" in caplog.text
    assert "internal_error" not in caplog.text and "web_app_failed" not in caplog.text
    assert "safe-notes.txt" not in caplog.text


def test_http_disconnect_cancels_the_file_response_without_a_deadline_warning(http_board, monkeypatch, caplog):
    import asyncio
    from threading import Event

    finished = Event()
    original = attachments._chunks

    async def delayed(body):
        try:
            async for chunk in original(body):
                yield chunk
                await asyncio.sleep(4)
        finally:
            finished.set()

    monkeypatch.setattr(attachments, "_chunks", delayed)
    task = http_board.create()["task_id"]
    content = b"x" * (128 * 1024)
    _, attachment = _post(http_board, task, "disconnect.txt", content)
    origin = urlsplit(http_board.origin)
    with closing(HTTPConnection(origin.hostname, origin.port, timeout=5)) as conn:
        conn.request("GET", f"/api/v1/attachments/{attachment}", headers=http_board.owner_headers())
        with closing(conn.getresponse()) as response:
            assert response.status == 200
            assert response.read(64 * 1024) == content[:64 * 1024]

    assert finished.wait(3)
    assert "attachment_send_deadline" not in caplog.text
    assert "web_app_failed" not in caplog.text
