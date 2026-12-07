"""Scoped document projections over caller-owned SQLite snapshots."""

from contextlib import closing
from dataclasses import asdict
from datetime import UTC
import sqlite3

import pytest

from agent_board.errors import InvalidInput, NotFound
from agent_board.store_threads import AllBoards, Boards
from test_docs_store import make, store  # noqa: F401

from agent_board import doc_parser, store_docs


def test_d1_quote_writes_use_d2a_legacy_blocks(monkeypatch):
    original = doc_parser.legacy_blocks
    seen = []

    def walk(body):
        seen.append(body)
        return original(body)

    monkeypatch.setattr(doc_parser, "legacy_blocks", walk)
    body = "# Topic\rA\u200b\n"
    assert store_docs._quotes(body, {"p1"})["p1"][0] == "A\u200b"
    assert seen == [body]
    assert not hasattr(store_docs, "_anchors")


ALL = AllBoards()
VISIBLE = Boards(frozenset({"project"}))
HIDDEN = Boards(frozenset({"other"}))
BOTH = Boards(frozenset({"project", "other"}))


def api():
    from agent_board import doc_reads

    return doc_reads


def create(store, channel, space):
    author = "alice" if channel == "project" else "eve"
    return store_docs.create(store, author, channel, "Guide", "Intro", "First", space=space).data["doc_id"]


@pytest.mark.parametrize(
    "scope,board,channels",
    [
        (ALL, None, ["project", "other"]),
        (BOTH, None, ["project", "other"]),
        (ALL, "project", ["project"]),
        (VISIBLE, None, ["project"]),
        (BOTH, "other", ["other"]),
        (Boards(frozenset()), None, []),
    ],
)
def test_doc_list_binary_order_and_exclusive_scoped_seek(store, scope, board, channels):
    r = api()
    expected = []
    for space in [None, "Z", "a", "É", "z" * 2000, "Unassigned", "A", "a", None]:
        for channel in ["project", "other"]:
            key = create(store, channel, space)
            if channel in channels:
                expected.append((space is None, space or "", int(key[4:]), key))
    expected = [item[-1] for item in sorted(expected)]
    listing = r.read_docs(store._db, scope, board=board)
    assert [row.id for row in listing] == expected
    got = []
    for _ in range(len(expected) + 1):
        rows = r.read_docs(store._db, scope, board=board, before=got[-1] if got else None, limit=1)
        if not rows:
            break
        got.append(rows[0].id)
    assert got == expected


def test_empty_and_hidden_board_and_cursor(store):
    r, db = api(), store._db
    doc = make(store)
    assert r.read_docs(db, HIDDEN, board="other") == []
    for scope, board in [(VISIBLE, "other"), (ALL, "absent")]:
        with pytest.raises(NotFound):
            r.read_docs(db, scope, board=board)
    for key in (doc, "DOC-999"):
        with pytest.raises(r.InvalidCursor):
            r.read_docs(db, HIDDEN, before=key)


def test_summary_counts_versions_and_pinned_raw_pair(store):
    r, db = api(), store._db
    text = "\ufeff# a\r\n\n\r\0é\n"
    doc = make(store, text)
    assert r.read_doc(db, VISIBLE, doc).has_resolved_comments is False
    root = store_docs.comment(store, "alice", doc, "first").data["comment_id"]
    store_docs.comment(store, "bob", doc, "reply", reply=root)
    store_docs.resolve(store, "alice", root)
    store_docs.comment(store, "alice", doc, "second")
    store_docs.update(store, "bob", doc, "", 1, "blank", cause="e-1")
    summary = r.read_doc(db, VISIBLE, doc)
    assert summary == r.read_docs(db, VISIBLE)[0]
    assert (summary.open_comments, summary.has_resolved_comments, summary.current_version, summary.approved_version, summary.review_version) == (1, True, "2", None, None)
    versions = r.read_versions(db, ALL, doc)
    assert [v.version for v in versions] == ["2", "1"]
    assert versions[0].cause == "e-1" and versions[0].created_at == summary.updated_at and summary.updated_at.tzinfo == UTC
    assert r.read_versions(db, ALL, doc, before="2", limit=1) == versions[1:]
    assert r.read_version(db, ALL, doc, "1") == versions[1]
    assert r.read_source(db, ALL, doc).body == ""
    assert r.read_source(db, ALL, doc, "1").body.encode() == text.encode()
    assert r.read_pair(db, VISIBLE, doc, "2", "1") == ("", text)
    assert r.read_pair(db, VISIBLE, doc, "1", "1") == (text, text)
    with pytest.raises(NotFound):
        r.read_pair(db, ALL, doc, "1", "3")


def test_all_core_lookups_are_scoped_before_history(store):
    r, db = api(), store._db
    doc = make(store)
    for scope, board in [(HIDDEN, None), (ALL, "other"), (VISIBLE, "other")]:
        for f, args in [(r.read_doc, ()), (r.read_versions, ()), (r.read_version, ("1",)), (r.read_source, ()), (r.read_pair, ("1", "1"))]:
            with pytest.raises(NotFound):
                f(db, scope, doc, *args, board=board)
    with pytest.raises(NotFound):
        r.read_version(db, ALL, doc, "2")


def test_precision_and_bounded_keys(store):
    r, db = api(), store._db
    large = 2**63 - 1
    db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='threads'", (large - 1,))
    if not db.execute("SELECT 1 FROM sqlite_sequence WHERE name='threads'").fetchone():
        db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES ('threads',?)", (large - 1,))
    doc = make(store)
    db.execute(
        """INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
                  SELECT doc_id,channel,?,author,reason,created_at,body,sha256,source,event_id FROM doc_versions""",
        (large,),
    )
    db.execute("UPDATE docs SET current_version=?,approved_version=?,review_version=?", (large, large, large))
    assert r.read_docs(db, ALL)[0].id == doc == f"DOC-{large}"
    assert r.read_doc(db, ALL, doc).review_version == str(large)
    assert r.read_versions(db, ALL, doc)[0].version == str(large)
    for key in ("DOC-0", "DOC-01", "T1", f"DOC-{large + 1}"):
        with pytest.raises(InvalidInput):
            r.read_doc(db, ALL, key)
    for ver in ("-1", "01", "0", str(large + 1)):
        with pytest.raises(InvalidInput):
            r.read_source(db, ALL, doc, ver)
    for lim in (0, 52, True):
        with pytest.raises(InvalidInput):
            r.read_docs(db, ALL, limit=lim)


@pytest.mark.parametrize(
    "path,repo,sha,ok",
    [
        ("notes/éfile.md", "/private/checkout", "a" * 40, True),
        ("sub/doc.md", "/private/checkout", "b" * 64, True),
        ("/absolute", "/private/checkout", "a" * 40, False),
        ("a/../b", "/private/checkout", "a" * 40, False),
        ("a/.env.private", "/private/checkout", "a" * 40, False),
        ("a/.git/x", "/private/checkout", "a" * 40, False),
        ("C:/file", "/private/checkout", "a" * 40, False),
        ("x\\y", "/private/checkout", "a" * 40, False),
        ("x\n", "/private/checkout", "a" * 40, False),
        ("doc", "/other", "a" * 40, False),
        ("a", "/private/checkout", "bad", False),
    ],
)
def test_version_returns_only_valid_public_provenance(store, path, repo, sha, ok):
    r, db = api(), store._db
    doc = make(store, "unique private body")
    db.execute("UPDATE channels SET repo='/private/checkout',git_dir='/private/internal'")
    db.execute(
        """INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,repo,path,commit_sha,event_id)
                  SELECT doc_id,channel,2,author,reason,created_at,body,sha256,'repo',?,?,?,event_id FROM doc_versions""",
        (repo, path, sha),
    )

    def check(action, table, col, *_):
        if action == sqlite3.SQLITE_READ and table == "doc_versions" and col in ("body", "source_author"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(check)
    try:
        v = r.read_version(db, ALL, doc, "2")
        assert v == r.read_versions(db, ALL, doc)[0]
        r.read_docs(db, ALL)
        assert (v.repo, v.path, v.commit_sha) == (("project", path, sha) if ok else (None, None, None))
        assert set(asdict(v)) == {"version", "author", "reason", "cause", "created_at", "source", "repo", "path", "commit_sha"}
        assert "/private" not in str(v)
    finally:
        db.set_authorizer(None)


def test_new_version_during_page_read_has_a_single_snapshot(store, tmp_path):
    r = api()
    doc = make(store)
    with closing(sqlite3.connect(tmp_path / "synthetic.db")) as db:
        wrote = []

        def writer(sql):
            if "FROM doc_versions" in sql and not wrote:
                wrote.append(store_docs.update(store, "bob", doc, "later", 1, "update"))

        db.set_trace_callback(writer)
        assert [row.version for row in r.read_versions(db, ALL, doc)] == ["1"]
        assert wrote and not db.in_transaction
        assert [row.version for row in r.read_versions(db, ALL, doc)] == ["2", "1"]
        db.execute("BEGIN")
        assert r.read_source(db, ALL, doc).version == "2" and db.in_transaction


def comment(store, doc, at=None, reply=None, text="Discuss"):
    return store_docs.comment(store, "alice", doc, text, at=at, reply=reply).data["comment_id"]


def prepared(store, doc, v=None):
    r = api()
    return r.prepare_anchors(r.read_source(store._db, ALL, doc, v))


def test_version_context_markers_aliases_pinned_threads_and_replies(store):
    r, db = api(), store._db
    doc = make(store, "# Topic\r- x\rParagraph\r\n")
    a = comment(store, doc, "# Topic")
    b = comment(store, doc, "Topic")
    c = comment(store, doc, "p1")
    whole = comment(store, doc)
    store_docs.resolve(store, "alice", b)
    store_docs.update(store, "alice", doc, "other", 1, "Changed")
    later = comment(store, doc, "p1")
    rep = comment(store, doc, reply=a, text="Reply on v2")
    store_docs.restore(store, "alice", doc, 1, 2)
    view = prepared(store, doc, "1")
    before = list(db.execute("SELECT * FROM doc_comments"))

    def markers(v):
        return [asdict(row) for row in r.read_markers(db, VISIBLE, doc, v, prepared(store, doc, v))]

    assert markers("1") == [dict(anchor="doc-heading-topic", open=1, total=2), dict(anchor="p2", open=1, total=1)]
    assert markers("2") == [dict(anchor="p1", open=1, total=1)]
    assert markers("3") == []

    def page(**kw):
        return r.read_threads(db, VISIBLE, doc, view, version="1", **kw)

    rows = page()
    assert [t.id for t in rows] == [a, b, c, whole, later]
    assert [t.anchor for t in rows] == ["doc-heading-topic", "doc-heading-topic", "p2", None, None]
    assert all(t.view_anchor == t.anchor and not t.anchor_moved for t in rows)
    assert (rows[0].quote, rows[0].author, rows[0].reply_count, rows[1].status, rows[-1].version) == ("# Topic", "alice", 1, "resolved", "2")
    assert page(root=later) == rows[-1:]
    assert page(root=c) == rows[2:3]
    assert page(before=b, limit=1) == rows[2:3]
    assert page(status="resolved", limit=1) == rows[1:2]
    assert page(anchor="doc-heading-topic", before=a, limit=1) == rows[1:2]
    assert page(anchor="doc-heading-topic", status="resolved", limit=1) == rows[1:2]
    for marker in markers("1"):
        assert marker["total"] == len(page(anchor=marker["anchor"]))
        assert marker["open"] == len(page(anchor=marker["anchor"], status="open"))
    assert all(t.anchor is None and not t.anchor_moved for t in r.read_threads(db, VISIBLE, doc, prepared(store, doc)))
    (reply,) = r.read_replies(db, VISIBLE, doc, a)
    assert (reply.id, reply.text, reply.author) == (rep, "Reply on v2", "alice")
    assert set(asdict(reply)) == {"id", "text", "author", "created_at"}
    assert r.read_replies(db, VISIBLE, doc, a, before=rep) == []
    assert r.read_replies(db, VISIBLE, doc, b) == []
    assert list(db.execute("SELECT * FROM doc_comments")) == before


@pytest.mark.parametrize(
    "body,key,want",
    [
        ("\ufeff> x\rparagraph\r# Topic", "p1", "p2"),
        ("# A\u200b\rtext\f!", "p1", "p1"),
        ("one\n\f\ntwo", "p1", None),
        ("one\n\f\ntwo", "p2", None),
        ("# Topic\n## Topic", "## Topic", "doc-heading-topic-2"),
        ("h|j\n-|-" + "\na|b" * 201 + "\n\nAfter", "p1", None),
        ("h|j\n-|-" + "\na|b" * 201 + "\n\nAfter", "p2", "p2"),
        ("|".join(["h"] * 33) + "\n" + "|".join(["-"] * 33) + "\n\nAfter", "p1", "p1"),
        ("x\n\n" * 38000, "p1", None),
    ],
)
def test_only_complete_logical_extent_translates(store, body, key, want):
    r, db = api(), store._db
    doc = make(store, body)
    root = comment(store, doc, key)
    view = prepared(store, doc)
    (row,) = r.read_threads(db, ALL, doc, view, root=root)
    assert row.anchor == row.view_anchor == want and row.anchor_moved == (want is None)
    assert [m.anchor for m in r.read_markers(db, ALL, doc, "1", view)] == ([want] if want else [])


@pytest.mark.parametrize("damage", ["digest", "key", "duplicate"])
def test_unmappable_key_is_only_moved_on_original_revision(store, damage):
    r, db = api(), store._db
    doc = make(store, "# Topic\n## Topic")
    root = comment(store, doc, "# Topic")
    db.execute(
        {"digest": "UPDATE doc_comments SET quote_sha256=NULL", "key": "UPDATE doc_comments SET anchor='unknown'", "duplicate": "UPDATE doc_comments SET anchor='Topic'"}[
            damage
        ]
    )
    store_docs.update(store, "alice", doc, "new", 1, "Edit")
    for v in ("1", "2"):
        view = prepared(store, doc, v)
        (item,) = r.read_threads(db, ALL, doc, view, version=v, root=root)
        assert item.anchor is item.view_anchor is None and item.anchor_moved == (v == "1")
        assert not r.read_markers(db, ALL, doc, v, view)
        assert not r.read_threads(db, ALL, doc, view, version=v, anchor="doc-heading-topic")


def test_sparse_marker_cursor_seeks_binary_order_across_empty_batches(store):
    r, db = api(), store._db
    doc = make(store, "x\n\n" * 1100)
    keys = ["p10", "p2", "p1100", "p997", "p999"]
    for k in keys:
        comment(store, doc, k)
    view = prepared(store, doc)
    seen = []
    for _ in range(6):
        rows = r.read_markers(db, ALL, doc, "1", view, before=seen[-1] if seen else None, limit=1)
        if not rows:
            break
        seen.append(rows[0].anchor)
    assert seen == sorted(keys)
    assert not r.read_markers(db, ALL, doc, "1", view, before=seen[-1])


def test_comment_committed_during_marker_query_arrives_on_next_read(store, tmp_path):
    r = api()
    doc = make(store)
    comment(store, doc, "p1")
    view = prepared(store, doc)
    with closing(sqlite3.connect(tmp_path / "synthetic.db")) as db:
        wrote = []

        def writer(sql):
            if "doc_roots_anchor" in sql and not wrote:
                wrote.append(comment(store, doc, "p1"))

        db.set_trace_callback(writer)
        assert r.read_markers(db, ALL, doc, "1", view)[0].total == 1
        assert wrote
        assert r.read_markers(db, ALL, doc, "1", view)[0].total == 2


def test_map_revalidates_identity_version_and_digest(store):
    from dataclasses import replace
    from agent_board.errors import Busy

    r, db = api(), store._db
    doc, other = make(store), make(store)
    source = r.read_source(db, ALL, doc)
    with pytest.raises(r.InconsistentDocument):
        r.prepare_anchors(replace(source, body="wrong"))
    view = r.prepare_anchors(source)
    store_docs.update(store, "alice", doc, "different", 1, "update")
    with pytest.raises(Busy):
        r.read_threads(db, ALL, doc, view)
    with pytest.raises(InvalidInput):
        r.read_markers(db, ALL, other, "1", view)
    with pytest.raises(InvalidInput):
        r.read_threads(db, ALL, doc, view, version="2")
    with pytest.raises(NotFound):
        r.read_markers(db, ALL, doc, "3", view)
    with pytest.raises(r.InconsistentDocument):
        r.read_markers(db, ALL, doc, "1", replace(view, sha256="wrong"))


def test_discussion_scope_and_root_validation(store):
    r, db = api(), store._db
    doc = make(store)
    root = comment(store, doc)
    reply = comment(store, doc, reply=root)
    different = comment(store, make(store))
    view = prepared(store, doc)
    for invalid in (reply, different, "C-999"):
        with pytest.raises(NotFound):
            r.read_threads(db, ALL, doc, view, root=invalid)
        with pytest.raises(NotFound):
            r.read_replies(db, ALL, doc, invalid)
    for scope, board in [(HIDDEN, None), (ALL, "other"), (VISIBLE, "other")]:
        with pytest.raises(NotFound):
            r.read_threads(db, scope, doc, view, board=board)
        with pytest.raises(NotFound):
            r.read_markers(db, scope, doc, "1", view, board=board)
        with pytest.raises(NotFound):
            r.read_replies(db, scope, doc, root, board=board)
    for opts in (
        dict(anchor="p1"),
        dict(version="1", anchor="a" * 129),
        dict(status="pending"),
        dict(root=root, status="open"),
        dict(root=root, anchor="p1", version="1"),
        dict(root=root, before=root),
    ):
        with pytest.raises(InvalidInput):
            r.read_threads(db, ALL, doc, view, **opts)
    with pytest.raises(InvalidInput):
        r.read_replies(db, ALL, doc, root, limit=22)


def test_comment_precision_and_alias_merge_order(store):
    r, db = api(), store._db
    doc = make(store, "# Topic")
    comment(store, doc, "Topic")
    db.execute("UPDATE doc_comments SET id=?", (2**53,))
    ids = [comment(store, doc, k) for k in ("# Topic", "Topic", "Topic", "# Topic")]
    replies = [comment(store, doc, reply=ids[1]) for _ in range(4)]
    page = r.read_threads(db, VISIBLE, doc, prepared(store, doc), version="1", anchor="doc-heading-topic", before=f"C-{2**53}", limit=3)
    assert [t.id for t in page] == ids[:3]
    assert [t.reply_count for t in page] == [0, 4, 0]
    assert [t.id for t in r.read_replies(db, VISIBLE, doc, ids[1], before=replies[0], limit=2)] == replies[1:3]


def test_cross_document_event_cannot_supply_comment_text(store):
    r, db = api(), store._db
    doc = make(store)
    comment(store, doc)
    hidden = create(store, "other", None)
    event = store_docs.comment(store, "eve", hidden, "hidden")
    db.execute("UPDATE doc_comments SET event_id=? WHERE doc_id=?", (int(event.id[2:]), int(doc[4:])))
    with pytest.raises(r.InconsistentDocument):
        r.read_threads(db, VISIBLE, doc, prepared(store, doc))


def test_all_golden_legacy_identities_translate_by_complete_extent():
    from collections import Counter
    from hashlib import sha256
    from test_doc_parser import GOLDENS

    r = api()
    for case in GOLDENS:
        text = case["markdown"]
        view = r.prepare_anchors(r.Source("DOC-1", "1", text, sha256(text.encode()).hexdigest()))
        expected = {}
        counts = Counter(row["key"] for row in case["legacy"])
        for row in case["legacy"]:
            possible = [anchor for anchor, extent in case["extents"].items() if extent == [row["start"], row["end"]]]
            if len(possible) == 1 and counts[row["key"]] == 1:
                expected[row["key"], row["digest"]] = possible[0]
        assert view.canonical == expected, case["name"]


def test_full_text_including_nul_survives_alias_binding_and_projection(store):
    r, db = api(), store._db
    title = "A\0B"
    text = "é" * 8191 + "\0x"
    doc = make(store, "# " + title)
    root = comment(store, doc, title, text=text)
    rep = comment(store, doc, reply=root, text=text)
    view = prepared(store, doc)
    (marker,) = r.read_markers(db, VISIBLE, doc, "1", view)
    assert (marker.anchor, marker.total) == ("doc-heading-ab", 1)
    (row,) = r.read_threads(db, VISIBLE, doc, view, version="1", anchor=marker.anchor)
    assert (row.quote, row.text) == ("# " + title, text)
    (reply,) = r.read_replies(db, VISIBLE, doc, root)
    assert (reply.id, reply.text) == (rep, text)


def exercise_plans(db):
    r = api()
    doc = "DOC-1"
    both = Boards(frozenset({"a", "b"}))
    for scope, board in [(ALL, None), (both, None), (both, "a")]:
        for before in (None, doc, "DOC-3"):
            r.read_docs(db, scope, board=board, before=before)
        r.read_doc(db, scope, doc, board=board)
    r.read_versions(db, both, doc)
    r.read_versions(db, both, doc, before="3")
    r.read_version(db, both, doc, "2")
    view = r.prepare_anchors(r.read_source(db, both, doc, "1"))
    r.read_pair(db, both, doc, "1", "2")
    marker = r.read_markers(db, both, doc, "1", view)
    r.read_markers(db, both, doc, "1", view, before=marker[0].anchor)
    r.read_threads(db, both, doc, view, version="1", root="C-1")
    for status in (None, "open"):
        for anchor in (None, "doc-heading-topic"):
            r.read_threads(db, both, doc, view, version="1", anchor=anchor, status=status)
    r.read_replies(db, both, doc, "C-1")


def collect_plans(db):
    from unittest.mock import patch

    r = api()
    rows = r._rows
    plans = {}

    def plan(conn, sql, *args):
        key = " ".join(sql.split())
        if key not in plans:
            plans[key] = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, args)]
        return rows(conn, sql, *args)

    with patch.object(r, "_rows", plan):
        exercise_plans(db)
    return plans


def query_counts(db):
    r = api()
    doc = "DOC-1"
    view = r.prepare_anchors(r.read_source(db, ALL, doc, "1"))
    calls = {
        "summary": lambda: r.read_doc(db, ALL, doc),
        "versions": lambda: r.read_versions(db, ALL, doc),
        "source": lambda: r.read_source(db, ALL, doc),
        "pair": lambda: r.read_pair(db, ALL, doc, "1", "2"),
        "markers": lambda: r.read_markers(db, ALL, doc, "1", view),
        "roots": lambda: r.read_threads(db, ALL, doc, view, version="1"),
        "anchored": lambda: r.read_threads(db, ALL, doc, view, version="1", anchor="doc-heading-topic"),
        "replies": lambda: r.read_replies(db, ALL, doc, "C-1"),
    }
    counts = {}
    for name, call in calls.items():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            call()
        finally:
            db.set_trace_callback(None)
        counts[name] = len(statements) - 2
    return counts


@pytest.mark.parametrize("large", [False, True])
def test_scoped_query_plans_and_query_count_on_small_and_large_history(tmp_path, large):
    from agent_board.store_migrate import initialize
    from test_docs_migrate import seed_v7

    path = tmp_path / "board.sqlite"
    with closing(sqlite3.connect(path)) as db:
        seed_v7(db, large=large)
        initialize(db, path, 100)
        before = db.total_changes
        plans = collect_plans(db)
        if large:
            db.execute("ANALYZE")
            plans.update({f"analyzed {sql}": steps for sql, steps in collect_plans(db).items()})
            before = db.total_changes
        assert query_counts(db) == dict(summary=2, versions=2, source=2, pair=2, markers=3, roots=5, anchored=6, replies=4)
        assert db.total_changes == before
        for sql, plan in plans.items():
            assert "OFFSET" not in sql
            for step in plan:
                assert "TEMP B-TREE" not in step, (sql, step)
                if "SCAN " in step:
                    assert "VIRTUAL TABLE" in step or "CONSTANT ROW" in step or step == "SCAN aliases", (sql, step)
        details = "\n".join(step for plan in plans.values() for step in plan)
        for index in ("docs_space", "docs_channel_space", "doc_roots ", "doc_roots_anchor", "doc_roots_status", "doc_comments_replies", "sqlite_autoindex_doc_versions"):
            assert index in details
        if large:
            r = api()
            doc = "DOC-1"
            view = r.prepare_anchors(r.read_source(db, ALL, doc, "1"))
            markers = r.read_markers(db, ALL, doc, "1", view)
            assert len(markers) == 2
            (first,) = r.read_threads(db, ALL, doc, view, version="1", root="C-1")
            assert first.reply_count == 10000
            for m in markers:
                key = "Topic" if m.anchor.startswith("doc-heading") else "p1"
                n, opened = db.execute(
                    "SELECT count(*),sum(status='open') FROM doc_comments WHERE doc_id=1 AND version=1 AND anchor=? AND parent_id IS NULL", (key,)
                ).fetchone()
                assert (m.total, m.open) == (n, opened)


def test_read_module_imports_independently():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", "import agent_board.doc_reads"], check=True, timeout=5)


def test_scope_is_required_even_for_explicit_board(store):
    r = api()
    doc = make(store)
    for board in (None, "project"):
        with pytest.raises(InvalidInput):
            r.read_doc(store._db, None, doc, board=board)


def test_full_size_raw_and_restore_and_cause_projection(store):
    r = api()
    raw = "\ufeff" + "é" * 131068 + "\r\n\0\r\n"
    assert len(raw.encode()) == 262144
    doc = make(store, raw, cause="Q-51")
    store_docs.update(store, "alice", doc, "", 1, "edit", cause="e-9223372036854775807")
    store_docs.restore(store, "alice", doc, 1, 2)
    assert r.read_source(store._db, ALL, doc).body.encode() == raw.encode()
    assert r.read_pair(store._db, ALL, doc, "3", "1") == (raw, raw)
    one, two, three = reversed(r.read_versions(store._db, ALL, doc))
    assert one.cause is None and two.cause == "e-9223372036854775807"
    assert three.source == "restore" and (three.repo, three.path, three.commit_sha) == (None, None, None)
