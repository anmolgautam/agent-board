"""Document REST contract through the disposable ASGI listener."""

from contextlib import closing
from http.client import HTTPConnection
import json
from time import sleep
from urllib.parse import urlencode, urlsplit

import pytest

from agent_board import store_docs as writes
from agent_board.store import Store
from agent_board.store_threads import Boards
from agent_board.web_api.context import ApiState
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board
from waits import MUST_HAPPEN

API = "/api/v1/docs"
OTHER = "other"
PRIVATE = "Private sentinel"


def make(s, body="Initial", *, foreign=False, **kw):
    actor, channel, title = ("eve", OTHER, PRIVATE) if foreign else (BUILDER, CHANNEL, "Guide")
    return writes.create(s, actor, channel, title, body, "Create", **kw).data["doc_id"]


def update(s, doc, body, base=1, **kw):
    return writes.update(s, BUILDER, doc, body, base, "Edit", **kw)


def comment(s, doc, *, text="Root", **kw):
    return writes.comment(s, BUILDER, doc, text, **kw).data["comment_id"]


class Api:
    def __init__(self, server, store):
        self.server, self.db = server, store
        self.headers = server.owner_headers()

    def raw(self, path="", *, headers=None, **params):
        if params:
            path += "?" + urlencode(params)
        u = urlsplit(self.server.origin)
        with closing(HTTPConnection(u.hostname, u.port, timeout=5)) as conn:
            conn.request("GET", API + path, headers=self.headers if headers is None else headers)
            resp = conn.getresponse()
            data = resp.read()
            assert resp.headers["Cache-Control"] == "no-store"
            return resp, data

    def get(self, path="", **params):
        resp, data = self.raw(path, **params)
        assert resp.status == 200, data[:80]
        return json.loads(data)

    def error(self, code, path="", **params):
        resp, data = self.raw(path, **params)
        status = {"not_found": 404, "unauthorized": 401, "invalid_cursor": 400, "invalid_input": 400, "busy": 503, "response_too_large": 413, "internal_error": 500}[code]
        assert resp.status == status and json.loads(data)["error"]["code"] == code
        if status == 503:
            assert resp.headers["Retry-After"] == "2"
        assert PRIVATE.encode() not in data
        return data


@pytest.fixture
def api(http_board):
    with closing(Store(http_board.database, clock=http_board.clock)) as s:
        s.join("eve", "claude", channels=[OTHER])
        yield Api(http_board, s)


def visible(monkeypatch, *channels):
    monkeypatch.setattr(ApiState, "_visibility", lambda _: Boards(frozenset(channels)))


def test_documents_seek_binary_space_then_null(api, monkeypatch):
    ids = [make(api.db, space=s) for s in [None, "a", "É", "Z", "a", "Unassigned", "z" * 1500]]
    make(api.db, foreign=True)
    visible(monkeypatch, CHANNEL)
    cursor = None
    result = []
    for _ in range(len(ids)):
        page = api.get(limit=1, **({"before": cursor} if cursor else {}))
        assert set(page) == {"items", "next_cursor"}
        (item,) = page["items"]
        assert api.get("/" + item["id"]) == item
        result.append(item)
        cursor = page["next_cursor"]
        assert cursor is None or len(cursor) <= 512
    assert cursor is None and [x["id"] for x in result] == [ids[i] for i in (5, 3, 1, 4, 6, 2, 0)]
    assert result[-1] == dict(
        id=ids[0],
        title="Guide",
        board=CHANNEL,
        space=None,
        status="draft",
        current_version="1",
        approved_version=None,
        review_version=None,
        reviewer=None,
        updated_at="1970-01-01T00:01:40Z",
        open_comments=0,
        has_resolved_comments=False,
    )


def test_versions_seek_and_pin_metadata_without_source(api):
    key = make(api.db, PRIVATE)
    update(api.db, key, "Second", cause="e-1")
    path = f"/{key}/versions"
    latest = api.get(path, limit=1)
    first = api.get(path, before=latest["next_cursor"])
    assert latest["items"] == [api.get(path + "/2")]
    assert first == dict(items=[api.get(path + "/1")], next_cursor=None)
    item = first["items"][0]
    assert item["version"] == "1" and item["author"] == BUILDER and item["source"] == "upload"
    assert item["created_at"] == "1970-01-01T00:01:40Z"
    assert item["commit_sha"] is item["path"] is item["repo"] is item["cause"] is None
    assert "source_author" not in item and PRIVATE not in json.dumps(item) and "body" not in item
    assert latest["items"][0]["cause"] == dict(kind="text", text="e-1")


def test_metadata_all_cause_shapes(api):
    causes = ["e-4", "T11", "Q-1", "D-9223372036854775807", "DOC-999", "C-7"]
    key = make(api.db, cause=causes[0])
    for v, cause in enumerate(causes[1:], 1):
        update(api.db, key, str(v), v, cause=cause)
    versions = api.get(f"/{key}/versions")["items"]
    assert [v["cause"] for v in reversed(versions)] == [dict(kind="text", text=c) for c in causes]
    api.db._db.execute("DROP TRIGGER doc_versions_no_update")
    api.db._db.execute("UPDATE doc_versions SET cause=? WHERE doc_id=? AND version=1", (PRIVATE, int(key[4:])))
    assert api.get(f"/{key}/versions/1")["cause"] is None


def test_collection_bounds_and_query_validation(api):
    key = make(api.db)
    for _ in range(50):
        make(api.db)
    assert len(api.get()["items"]) == 20 and len(api.get(limit=50)["items"]) == 50
    for q in ("limit=51", "limit=0", "other=1", "limit=1&limit=2", "board=x&board=x"):
        api.error("invalid_input", "?" + q)
    for keypath in ("/DOC-0", "/DOC-01", "/T1", "/DOC-9223372036854775808", f"/{key}/versions/02", f"/{key}/versions/9223372036854775808"):
        api.error("invalid_input", keypath)
    api.error("invalid_input", f"/{key}", limit=1)
    api.error("not_found", "/DOC-9223372036854775807")
    for length in (512, 513):
        api.error("invalid_cursor", before="x" * length)


@pytest.mark.parametrize("phase", ["authorization", "projection"])
@pytest.mark.parametrize("over_budget", [False, True], ids=["within_budget", "over_budget"])
def test_collection_read_deadline(api, monkeypatch, phase, over_budget):
    from agent_board import doc_reads
    from agent_board.web_api import reader

    for _ in range(51):
        make(api.db)
    target, name = (ApiState, "_context") if phase == "authorization" else (doc_reads, "read_docs")
    original = getattr(target, name)
    # Keep this delay above the old 0.5 s deadline even if the product constant reverts.
    expected_read_budget = 1.0
    delay = reader._READ_SECONDS * 1.2 if over_budget else expected_read_budget * 0.6

    def delayed(*args, **kwargs):
        sleep(delay)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, delayed)
    if over_budget:
        api.error("busy", limit=50)
    else:
        assert len(api.get(limit=50)["items"]) == 50


def test_docs_cursor_bound_to_scope_filters_and_endpoint(api, monkeypatch):
    doc = make(api.db)
    make(api.db)
    cursor = api.get(limit=1)["next_cursor"]
    api.error("invalid_cursor", before=cursor + "a")
    api.error("invalid_cursor", before=cursor, board=CHANNEL)
    api.error("invalid_cursor", f"/{doc}/versions", before=cursor)
    visible(monkeypatch, CHANNEL)
    api.error("invalid_cursor", before=cursor)
    cursor = api.get(limit=1)["next_cursor"]
    api.db._db.execute("PRAGMA foreign_keys=OFF")
    api.db._db.execute("DELETE FROM docs WHERE thread_id=?", (int(doc[4:]),))
    api.error("invalid_cursor", before=cursor)


def test_versions_cursor_rejects_missing_seek_and_other_document(api):
    doc, other = make(api.db), make(api.db)
    update(api.db, doc, "v2")
    cursor = api.get(f"/{doc}/versions", limit=1)["next_cursor"]
    api.error("invalid_cursor", f"/{other}/versions", before=cursor)
    api.db._db.execute("PRAGMA foreign_keys=OFF")
    api.db._db.execute("DROP TRIGGER doc_versions_no_delete")
    api.db._db.execute("DELETE FROM doc_versions WHERE doc_id=? AND version=2", (int(doc[4:]),))
    api.error("invalid_cursor", f"/{doc}/versions", before=cursor)


def test_large_revision_is_exposed_as_string(api):
    doc = make(api.db)
    v = str(2**63 - 1)
    api.db._db.execute("PRAGMA foreign_keys=OFF")
    api.db._db.execute("DROP TRIGGER doc_versions_no_update")
    api.db._db.execute("UPDATE doc_versions SET version=? WHERE doc_id=?", (v, int(doc[4:])))
    assert api.get(f"/{doc}/versions/{v}")["version"] == v


@pytest.mark.parametrize("source", ["", "\ufeff", "\ufeffA\rB\r\nC\n", ('é\\"' * 65536)], ids=["empty", "bom", "mixed", "max"])
def test_raw_exact_through_asgi(api, source):
    key = make(api.db, source)
    resp, data = api.raw(f"/{key}/versions/1/raw")
    assert resp.status == 200 and data == source.encode()
    assert resp.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers.get("Content-Disposition") is None
    api.error("not_found", f"/{key}/versions/2/raw")


def test_body_pinned_and_scoped_references(api, monkeypatch):
    s = api.db
    task = s.create_task(COORDINATOR, CHANNEL, "Task", team="claude").task_id
    hidden_task = s.create_task("eve", OTHER, PRIVATE, team="claude").task_id
    doc, hidden_doc = make(s), make(s, foreign=True)
    content = f"# Topic\r\n\r\n{task} {doc}\n\n> {hidden_task}\n\n- {hidden_doc}\n- T999\n"
    key = make(s, content)
    path = f"/{key}/versions/1"
    for scoped in (False, True):
        if scoped:
            visible(monkeypatch, CHANNEL)
        body = api.get(path + "/body", **({} if scoped else {"board": CHANNEL}))
        assert set(body) == {"version", "status", "blocks", "raw"} and (body["version"], body["status"]) == ("1", "ready")
        assert body["raw"] == API + path + "/raw?board=%23ctx-fix"
        heading, para, quote, listing = body["blocks"]
        assert heading["anchor"] == "doc-heading-topic" and para["source"] == {"start": 3, "end": 3}
        assert para["runs"] == [dict(kind="id", id=task), dict(kind="text", text=" "), dict(kind="id", id=doc)]
        assert quote["runs"] == [dict(kind="text", text=hidden_task)]
        assert [item["runs"] for item in listing["items"]] == [[dict(kind="text", text=hidden_doc)], [dict(kind="text", text="T999")]]


def test_final_body_and_block_caps_include_downgrades_and_links(api, monkeypatch):
    from agent_board import doc_parser

    key = make(api.db, "T999 " * 20 + "\n\nAfter")
    path = f"/{key}/versions/1/body"
    response, data = api.raw(path)
    assert response.status == 200
    body = json.loads(data)
    monkeypatch.setattr(doc_parser, "DOC_BODY_BYTES", len(data))
    assert api.get(path) == body
    monkeypatch.setattr(doc_parser, "DOC_BODY_BYTES", len(data) - 1)
    assert api.get(path) == {**body, "status": "raw_only", "blocks": []}
    monkeypatch.setattr(doc_parser, "DOC_BODY_BYTES", 4 * 1024 * 1024)
    size = len(json.dumps(body["blocks"][0], separators=(",", ":")).encode())
    monkeypatch.setattr(doc_parser, "DOC_BLOCK_BYTES", size)
    assert api.get(path) == body
    monkeypatch.setattr(doc_parser, "DOC_BLOCK_BYTES", size - 1)
    first, after = api.get(path)["blocks"]
    assert (first["kind"], first["original_kind"], first["anchor"]) == ("raw_card", "paragraph", "p1")
    assert after == body["blocks"][1]


def test_diff_complete_both_directions_and_restore(api):
    a, b = "\ufeffline\r\n\nlast\r", "line\nnext\n"
    key = make(api.db, a)
    update(api.db, key, b)
    writes.restore(api.db, BUILDER, key, version=1, base=2)
    for old, new, left, right in [(1, 2, a, b), (2, 1, b, a), (1, 3, a, a)]:
        data = api.get(f"/{key}/diff", **{"from": old, "to": new})
        assert (data["from"], data["to"]) == (str(old), str(new))
        for side, n in (("from", old), ("to", new)):
            assert data[side + "_raw"] == f"{API}/{key}/versions/{n}/raw?board=%23ctx-fix"
        if left == right:
            assert data["status"] == "equal" and data["hunks"] == []
        else:
            assert data["status"] == "changed"
            lines = [line for h in data["hunks"] for line in h["lines"]]
            for exclude, expected in [("add", left), ("del", right)]:
                assert "\n".join(x["text"] for x in lines if x["tag"] != exclude) == expected
    for q in ("", "?from=1", "?from=1&to=0", "?from=1&to=1&to=2", "?from_=1&to=1", "?from=1&to=9223372036854775808"):
        api.error("invalid_input", f"/{key}/diff" + q)
    api.error("not_found", f"/{key}/diff?from=1&to=4")


def test_diff_cap_and_one_beyond(api, monkeypatch):
    from agent_board import doc_compare

    # Exercise the HTTP envelope at both edges. The pure comparator tests the
    # full 20,000-field cap without a web request's scheduling deadline.
    monkeypatch.setattr(doc_compare, "DOC_DIFF_LINES", 20)
    doc = make(api.db, "x\n" * 19)
    update(api.db, doc, "Y\n" + "x\n" * 18)
    update(api.db, doc, "x\n" * 20, 2)
    path = f"/{doc}/diff?from=1&to="
    resp, data = api.raw(path + "2")
    assert resp.status == 200 and json.loads(data)["status"] == "changed"
    assert api.get(path + "3")["status"] == "too_large"
    monkeypatch.setattr(doc_compare, "DOC_DIFF_BYTES", len(data))
    assert api.get(path + "2")["status"] == "changed"
    monkeypatch.setattr(doc_compare, "DOC_DIFF_BYTES", len(data) - 1)
    assert api.get(path + "2") == {**json.loads(data), "status": "too_large", "hunks": []}


@pytest.mark.parametrize("route", ["body", "diff"])
def test_deadline_returns_busy_without_partial_output(api, route, monkeypatch):
    from agent_board import doc_compare, doc_parser
    from agent_board.web_api import docs

    key = make(api.db, PRIVATE)
    target, func = (doc_parser, "parse") if route == "body" else (doc_compare, "compare")
    original = getattr(target, func)
    now = [100.0]

    def slow(*args, **kw):
        now[0] += 0.501
        return original(*args, **kw)

    monkeypatch.setattr(target, func, slow)
    monkeypatch.setattr(docs, "monotonic", lambda: now[0], raising=False)
    path = "/versions/1/body" if route == "body" else "/diff?from=1&to=1"
    api.error("busy", "/" + key + path)


def test_busy_workers_do_not_hold_readers_and_reject_more_compute(api, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from agent_board import doc_compare, doc_parser, web_workers

    key = make(api.db, PRIVATE)
    body = f"/{key}/versions/1/body"
    diff = f"/{key}/diff?from=1&to=1"
    started = [Event(), Event()]
    release = Event()

    def blocker(i, fn):
        def work(*args, **kw):
            started[i].set()
            assert release.wait(MUST_HAPPEN)
            return fn(*args, **kw)

        return work

    monkeypatch.setattr(doc_parser, "parse", blocker(0, doc_parser.parse))
    monkeypatch.setattr(doc_compare, "compare", blocker(1, doc_compare.compare))
    monkeypatch.setattr(web_workers, "_ADMISSION_SECONDS", 0.02)
    monkeypatch.setattr(web_workers, "_RESULT_SECONDS", 0.15)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(api.error, "busy", path) for path in (body, diff)]
        try:
            assert all(e.wait(MUST_HAPPEN) for e in started)
            assert api.get("/" + key)["id"] == key
            for j in jobs:
                j.result(timeout=MUST_HAPPEN)
            for path in (body, diff):
                api.error("busy", path)
        finally:
            release.set()


@pytest.mark.parametrize("route", ["body", "diff"])
def test_scope_rechecked_before_compute_result_released(api, monkeypatch, route):
    from agent_board import doc_compare, doc_parser

    doc = make(api.db, PRIVATE)
    target, fn, path = (doc_parser, "parse", "/versions/1/body") if route == "body" else (doc_compare, "compare", "/diff?from=1&to=1")
    original = getattr(target, fn)

    def revoke(*args, **kw):
        result = original(*args, **kw)
        visible(monkeypatch, OTHER)
        return result

    monkeypatch.setattr(target, fn, revoke)
    api.error("unauthorized", "/" + doc + path)


def test_corrupt_source_is_not_served(api):
    doc = make(api.db, PRIVATE)
    api.db._db.execute("DROP TRIGGER doc_versions_no_update")
    api.db._db.execute("UPDATE doc_versions SET sha256=? WHERE doc_id=?", ("0" * 64, int(doc[4:])))
    for path in ("/versions/1/body", "/versions/1/raw", "/diff?from=1&to=1"):
        api.error("internal_error", "/" + doc + path)


@pytest.fixture
def discussion(api):
    s = api.db
    doc = make(s, "# Topic\n\n- item\n\nFirst\n")
    a, b, c, whole = [comment(s, doc, at=x) for x in ("# Topic", "Topic", "p1", None)]
    writes.resolve(s, BUILDER, b)
    update(s, doc, "Revised")
    later = comment(s, doc, at="p1")
    rep = comment(s, doc, reply=a, text="On v2")
    writes.restore(s, BUILDER, doc, 1, 2)
    return doc, a, b, c, whole, later, rep


def test_thread_view_markers_replies_and_restore(api, discussion):
    doc, a, b, c, whole, later, rep = discussion
    path = f"/{doc}/threads"
    rows = api.get(path, version=1)["items"]
    assert [r["id"] for r in rows] == [a, b, c, whole, later]
    assert [r["view_anchor"] for r in rows] == ["doc-heading-topic", "doc-heading-topic", "p2", None, None]
    assert all(r["anchor"] == r["view_anchor"] and not r["anchor_moved"] for r in rows)
    assert (rows[0]["quote"], rows[0]["reply_count"], rows[1]["status"], rows[-1]["version"]) == ("# Topic", 1, "resolved", "2")
    assert api.get(path, root=later, version=1)["items"] == rows[-1:]
    assert api.get(path, root=later, version=2)["items"][0]["anchor"] == "p1"
    assert all(r["anchor"] is None for r in api.get(path)["items"])
    assert api.get(path, status="resolved", version=1)["items"] == rows[1:2]
    markers = f"/{doc}/versions/1/markers"
    page = api.get(markers, limit=1)
    rest = api.get(markers, before=page["next_cursor"])
    assert rest["next_cursor"] is None
    assert page["items"] + rest["items"] == [dict(anchor="doc-heading-topic", open=1, total=2), dict(anchor="p2", open=1, total=1)]
    for marker in page["items"] + rest["items"]:
        pinned = api.get(path, anchor=marker["anchor"], version=1)["items"]
        assert marker["total"] == len(pinned) and marker["open"] == sum(r["status"] == "open" for r in pinned)
    assert api.get(f"/{doc}/versions/3/markers") == dict(items=[], next_cursor=None)
    replies = api.get(f"{path}/{a}/replies")
    assert replies == dict(items=[dict(id=rep, author=BUILDER, text="On v2", created_at="1970-01-01T00:01:40Z")], next_cursor=None)
    summary = api.get("/" + doc)
    assert summary["has_resolved_comments"] and summary["current_version"] == "3"


def test_every_route_uses_auth_and_both_visibility_filters(api, discussion, monkeypatch):
    doc, root, *_ = discussion
    paths = [
        "",
        f"/{doc}",
        f"/{doc}/versions",
        f"/{doc}/versions/1",
        f"/{doc}/versions/1/body",
        f"/{doc}/versions/1/raw",
        f"/{doc}/diff?from=1&to=2",
        f"/{doc}/threads",
        f"/{doc}/threads/{root}/replies",
        f"/{doc}/versions/1/markers",
    ]
    for path in paths:
        api.error("unauthorized", path, headers={})
        extra = "&" if "?" in path else "?"
        api.error("invalid_input", path + extra + "unexpected=x")
        api.error("invalid_input", path + extra + "board=a&board=b")
        if path:
            absent = api.error("not_found", path.replace(doc, "DOC-999"))
            assert api.error("not_found", path + extra + "board=other") == absent
    visible(monkeypatch, OTHER)
    assert api.get() == dict(items=[], next_cursor=None)
    for path in paths:
        extra = "&" if "?" in path else "?"
        absent = api.error("not_found", path + extra + "board=absent")
        assert api.error("not_found", path + extra + urlencode({"board": CHANNEL})) == absent
        if path:
            assert api.error("not_found", path) == absent


def test_thread_bounds_and_parent_checks(api, discussion):
    doc, a, _, _, _, _, rep = discussion
    other = make(api.db)
    unrelated = comment(api.db, other)
    path = f"/{doc}/threads"
    for key in (rep, unrelated, "C-999"):
        api.error("not_found", path, root=key)
        api.error("not_found", f"{path}/{key}/replies")
    for q in (
        {"status": "all"},
        {"version": "00"},
        {"root": "C-01"},
        {"root": a, "status": "open"},
        {"root": a, "before": "bad"},
        {"root": a, "anchor": "p1", "version": 1},
        {"anchor": "p1"},
        {"anchor": "é", "version": 1},
        {"anchor": "p" + "1" * 128, "version": 1},
    ):
        api.error("invalid_input", path, **q)
    assert api.get(path, version=1, anchor="p" + "1" * 127)["items"] == []
    api.error("not_found", path, version=4)
    api.error("not_found", f"/{doc}/versions/4/markers")
    for p in (path, f"/{doc}/versions/1/markers", f"/{doc}/versions"):
        api.get(p, limit=50)
        api.error("invalid_input", p, limit=51)
    for _ in range(20):
        comment(api.db, doc, reply=a)
    replies = f"{path}/{a}/replies"
    first = api.get(replies)
    assert len(first["items"]) == 20 and len(api.get(replies, before=first["next_cursor"])["items"]) == 1
    api.error("invalid_input", replies, limit=21)


def test_thread_cursors_bind_view_status_anchor_and_parent(api, discussion):
    doc, a, _, c, *_ = discussion
    path = f"/{doc}/threads"
    q = dict(version=1, anchor="doc-heading-topic")
    first = api.get(path, limit=1, **q)
    cur = first["next_cursor"]
    assert len(api.get(path, before=cur, **q)["items"]) == 1
    for overrides in ({"anchor": "p2"}, {"version": 2}, {"status": "open"}, {"board": CHANNEL}):
        api.error("invalid_cursor", path, **{**q, **overrides}, before=cur)
    cursor = api.get(path, limit=1)["next_cursor"]
    update(api.db, doc, "v4", 3)
    api.error("invalid_cursor", path, before=cursor)
    comment(api.db, doc, reply=a)
    replies = f"{path}/{a}/replies"
    cursor = api.get(replies, limit=1)["next_cursor"]
    api.error("invalid_cursor", f"{path}/{c}/replies", before=cursor)
    cursor = api.get(f"/{doc}/versions/1/markers", limit=1)["next_cursor"]
    api.error("invalid_cursor", f"/{doc}/versions/2/markers", before=cursor)


def test_missing_or_filtered_seek_invalidates_thread_reply_marker_cursor(api, discussion):
    doc, a, b, _, _, _, rep = discussion
    path = f"/{doc}/threads"
    comment(api.db, doc, reply=a)
    replies = f"{path}/{a}/replies"
    markers = f"/{doc}/versions/1/markers"
    same = api.get(path, limit=1)["next_cursor"]
    opened = api.get(path, limit=1, status="open")["next_cursor"]
    child = api.get(replies, limit=1)["next_cursor"]
    mark = api.get(markers, limit=1)["next_cursor"]
    writes.resolve(api.db, BUILDER, a)
    api.error("invalid_cursor", path, status="open", before=opened)
    api.get(path, before=same)
    db = api.db._db
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("DELETE FROM doc_comments WHERE id=?", (int(rep[2:]),))
    api.error("invalid_cursor", replies, before=child)
    db.execute("DELETE FROM doc_comments WHERE id IN (?,?)", (int(a[2:]), int(b[2:])))
    api.error("invalid_cursor", path, before=same)
    api.error("invalid_cursor", markers, before=mark)


def test_final_raw_only_has_no_markers_or_view_anchors(api, monkeypatch):
    from agent_board import doc_parser

    doc = make(api.db, "T999 " * 40)
    comment(api.db, doc, at="p1")
    path = f"/{doc}/versions/1"
    size = len(api.raw(path + "/body")[1])
    monkeypatch.setattr(doc_parser, "DOC_BODY_BYTES", size - 1)
    assert doc_parser.parse("T999 " * 40).status == "ready"
    assert api.get(path + "/body")["status"] == "raw_only"
    assert api.get(path + "/markers")["items"] == []
    (row,) = api.get(f"/{doc}/threads")["items"]
    assert row["anchor_moved"] and row["anchor"] is row["view_anchor"] is None


def test_byte_fitted_pages_keep_last_emitted_key_and_refuse_indivisible_item(api):
    keys = [make(api.db, space="a" + "\\" * 16000) for _ in range(22)]
    page = api.get(limit=50)
    assert 1 < len(page["items"]) < 22
    assert len(api.raw(limit=50)[1]) <= 512 * 1024
    rest = api.get(limit=50, before=page["next_cursor"])
    assert [x["id"] for x in page["items"] + rest["items"]] == keys
    api.db._db.execute("UPDATE docs SET title=? WHERE thread_id=?", ("X" * 524288, int(keys[0][4:])))
    api.error("response_too_large")


def test_cause_is_a_single_scoped_run(api, monkeypatch):
    task = api.db.create_task(COORDINATOR, CHANNEL, "Task", team="claude").task_id
    hidden = api.db.create_task("eve", OTHER, PRIVATE, team="claude").task_id
    target, missing = make(api.db), make(api.db, foreign=True)
    key = make(api.db)
    causes = [task, hidden, target, missing, "e-1", "DOC-999"]
    for i, cause in enumerate(causes, 1):
        update(api.db, key, str(i), i, cause=cause)
    path = f"/{key}/versions"
    for scoped in (False, True):
        if scoped:
            visible(monkeypatch, CHANNEL)
        params = {} if scoped else {"board": CHANNEL}
        versions = api.get(path, **params)["items"]
        expected = [None, *[dict(kind="id", id=c) if c in (task, target) else dict(kind="text", text=c) for c in causes]]
        assert [x["cause"] for x in reversed(versions)] == expected
        assert [api.get(f"{path}/{i}", **params)["cause"] for i in range(1, 8)] == expected


def test_prepare_anchors_accepts_parsed_body_and_skips_second_parse(monkeypatch):
    from agent_board import doc_reads, doc_parser
    from hashlib import sha256

    text = "# Topic\r- row\r\np\n\n## End"
    source = doc_reads.Source("DOC-1", "1", text, sha256(text.encode()).hexdigest())
    expected = doc_reads.prepare_anchors(source)
    parsed = doc_parser.parse(text)
    monkeypatch.setattr(doc_parser, "parse", lambda *_: pytest.fail("second parse"))
    assert doc_reads.prepare_anchors(source, parsed=parsed) == expected


def test_document_route_plans_on_50000_events(tmp_path, monkeypatch):
    import asyncio
    import sqlite3
    from types import SimpleNamespace

    from agent_board.store_migrate import initialize
    from agent_board.web_api import docs, reader
    from agent_board.web_api.context import ApiContext, BootstrapCache
    from agent_board.web_api.pagination import BoardPageQuery, CursorCodec
    from agent_board.web_workers import LegacyWorkers
    import test_docs_migrate

    path = tmp_path / "large.db"
    monkeypatch.setattr(test_docs_migrate, "V7_BODY", "# Topic\rParagraph\n\nT1 DOC-1 DOC-2")
    with closing(sqlite3.connect(path)) as db:
        test_docs_migrate.seed_v7(db, large=True)
        initialize(db, path, 100)
        db.execute("ANALYZE")
        db.commit()
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 50_000

    pool = reader.ReadPool(path)
    pool.start()
    workers = LegacyWorkers()
    ctx = ApiContext(
        Boards(frozenset({"a"})),
        "generation",
        CursorCodec(b"x" * 32, "generation"),
        100,
        BootstrapCache().bind(b"a"),
        lambda: None,
        pool,
        lambda: None,
        SimpleNamespace(run_legacy=workers.run),
    )
    statements = []
    collected = set()
    snapshot = reader._snapshot

    def capture(db, *args, **kw):
        def collect(sql):
            if sql.lstrip().upper().startswith(("SELECT ", "WITH ")):
                statements.append(sql)
                collected.add(sql)

        db.set_trace_callback(collect)
        try:
            return snapshot(db, *args, **kw)
        finally:
            db.set_trace_callback(None)

    monkeypatch.setattr(reader, "_snapshot", capture)
    doc = "DOC-1"
    q = docs.BoardQuery(board="a")

    def page(before):
        return BoardPageQuery(board="a", limit=1, before=before)

    routes = {
        "docs": lambda b: docs.list_docs(ctx, page(b)),
        "doc": lambda _: docs.get_doc(ctx, doc, q),
        "versions": lambda b: docs.list_versions(ctx, doc, page(b)),
        "version": lambda _: docs.get_version(ctx, doc, "1", q),
        "raw": lambda _: docs.get_raw(ctx, doc, "1", q),
        "body": lambda _: docs.get_body(ctx, doc, "1", q),
        "diff": lambda _: docs.get_diff(ctx, doc, docs.DiffQuery.model_validate({"from": "1", "to": "2", "board": "a"})),
        "markers": lambda b: docs.list_markers(ctx, doc, "1", page(b)),
        "threads": lambda b: docs.list_threads(ctx, doc, docs.ThreadsQuery(board="a", version="1", limit=1, before=b)),
        "replies": lambda b: docs.list_replies(ctx, doc, "C-1", docs.RepliesQuery(board="a", limit=1, before=b)),
    }
    counts = {}

    async def run():
        for name, call in routes.items():
            statements.clear()
            result = await call(None)
            counts[name] = [len(statements)]
            if hasattr(result, "next_cursor"):
                assert result.next_cursor is not None
                statements.clear()
                await call(result.next_cursor)
                counts[name].append(len(statements))

    try:
        asyncio.run(run())
    finally:
        pool.close()
        workers.close()
        pool.wait_closed()
        workers.wait_closed()

    names = (
        "SELECT version,cause",
        "SELECT d.channel,v.version",
        "SELECT id FROM tasks WHERE id IN",
        "SELECT thread_id FROM docs WHERE thread_id IN",
        "SELECT 1 FROM doc_versions",
        "SELECT status,version,anchor",
        "SELECT 1 FROM doc_comments WHERE id",
        "SELECT 1 FROM doc_comments INDEXED BY doc_roots_anchor",
    )
    plans = {}
    with closing(sqlite3.connect(path)) as db:
        for sql in sorted(collected):
            for name in names:
                if sql.startswith(name):
                    details = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql)]
                    assert any(s.startswith("SEARCH ") for s in details), (name, details)
                    assert not any("TEMP B-TREE" in s or (s.startswith("SCAN ") and "json_each" not in s) for s in details), (name, details)
                    if name == "SELECT version,cause":
                        assert any("SEARCH doc_versions " in s and "doc_id=? AND version=?" in s for s in details), (name, details)
                    plans[name] = details
    assert counts == {
        "docs": [3, 4],
        "doc": [2],
        "versions": [3, 4],
        "version": [3],
        "raw": [2],
        "body": [6],
        "diff": [4],
        "markers": [8, 10],
        "threads": [10, 11],
        "replies": [4, 5],
    }
    print("COUNTS", json.dumps(counts))
    print("PLANS", json.dumps(plans))
    assert set(plans) == set(names)


def test_large_identifier_keeps_precision_through_reference_batch(api):
    s = api.db
    s._db.execute("INSERT INTO threads(id,channel,kind) VALUES(?,?,'doc')", (2**53, CHANNEL))
    target = make(s)
    assert int(target[4:]) > 2**53
    key = make(s, target, cause=target)
    path = f"/{key}/versions/1"
    assert api.get("/" + target)["id"] == target
    expected = dict(kind="id", id=target)
    assert api.get(path)["cause"] == expected
    assert api.get(path + "/body")["blocks"][0]["runs"] == [expected]


def test_projection_integrity_failure_keeps_data_out_of_errors_and_logs(api, caplog):
    key = make(api.db)
    api.db._db.execute("PRAGMA ignore_check_constraints=ON")
    api.db._db.execute("UPDATE docs SET status=? WHERE thread_id=?", (PRIVATE, int(key[4:])))
    api.error("internal_error", "/" + key)
    assert PRIVATE not in caplog.text


def test_invalid_identifier_range_rejected_before_lookup(api):
    big = str(2**63)
    missing = "/DOC-999"
    for path in (
        f"/versions/{big}",
        f"/versions/{big}/body",
        f"/versions/{big}/raw",
        f"/versions/{big}/markers",
        f"/diff?from={big}&to=1",
        f"/threads?version={big}",
        f"/threads/C-{big}/replies",
    ):
        api.error("invalid_input", missing + path)
