"""Contract tests for versioned documents on synthetic boards."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Barrier

import pytest

from agent_board import store_docs as docs
from agent_board.errors import BoardError, InvalidInput, NotAllowed, NotFound, StaleVerdict, TooLarge
from agent_board.store import Store
from waits import MUST_HAPPEN


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "synthetic.db")
    try:
        s.join("alice", "codex", channels=["project"])
        s.join("bob", "claude", channels=["project"])
        s.join("eve", "claude", channels=["other"])
        yield s
    finally:
        s.close()


def make(store, body="First\n", **kw):
    return docs.create(store, "alice", "project", "Guide", body, "Initial", **kw).data["doc_id"]


def test_versions_round_trip(store):
    key = make(store)
    assert key.startswith("DOC-")
    event = docs.update(store, "bob", key, "Second\n", 1, "Polish", cause="Q-51")
    assert event.data["version"] == 2
    assert docs.read(store, "alice", key, version=1).body == "First\n"
    versions = docs.versions(store, "alice", key)
    assert [v.version for v in versions] == [2, 1]
    assert (versions[0].author, versions[0].cause, versions[0].reason, versions[0].base_version) == ("bob", "Q-51", "Polish", 1)
    assert versions[0].sha256 == sha256(b"Second\n").hexdigest()
    assert docs.versions(store, "alice", key, before=2) == versions[1:]
    assert "-First\n+Second\n" in docs.diff(store, "alice", key, 1, 2)
    docs.restore(store, "alice", key, version=1, base=2)
    current = docs.read(store, "alice", key)
    assert current.summary.current_version == 3
    assert (current.body, current.version.source, current.version.base_version) == ("First\n", "restore", 2)
    with pytest.raises(BoardError) as caught:
        docs.update(store, "alice", key, "First\n", 3, "again")
    assert caught.value.code == "no_change"


def test_concurrent_update(store, tmp_path):
    key = make(store)
    other = Store(tmp_path / "synthetic.db")
    both = Barrier(2)

    def edit(s, body):
        both.wait(timeout=MUST_HAPPEN)
        try:
            docs.update(s, "alice", key, body, 1, "Edit")
            return "ok", body
        except BoardError as error:
            return error.code, error.details

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(edit, [store, other], ["A\n", "B\n"]))
        assert set(results) == {"ok", "doc_conflict"}
        diff = docs.diff(store, "alice", key, 1, 2)
        assert results["doc_conflict"] == {"current_version": 2, "base": 1, "diff": diff}
        assert "+" + results["ok"] in diff
        assert docs.read(store, "alice", key).body == results["ok"]
        assert len(docs.versions(store, "alice", key)) == 2
    finally:
        other.close()


def test_caps_in_bytes(store):
    key = make(store, "é" * 131072)
    docs.update(store, "alice", key, "x", 1, "é" * 100)
    with pytest.raises(TooLarge):
        make(store, "é" * 131072 + "x")
    with pytest.raises(TooLarge):
        docs.update(store, "alice", key, "y", 2, "é" * 100 + "x")
    with pytest.raises(InvalidInput):
        docs.update(store, "alice", key, "y", 2, "edit", cause="garbage")
    with pytest.raises(InvalidInput):
        docs.read(store, "alice", key, version=2**63)


@pytest.mark.parametrize(("old", "new"), [
    ("a\n" * 20001, "b"), ("a" * 262144, "b" * 262144), ("a\n" * 9000, "b\n" * 9000),
], ids=["lines", "bytes", "pairs"])
def test_diff_caps(store, old, new):
    key = make(store, old)
    docs.update(store, "alice", key, new, 1, "Revise")
    with pytest.raises(TooLarge):
        docs.diff(store, "alice", key, 1, 2)
    with pytest.raises(BoardError) as caught:
        docs.update(store, "alice", key, "other", 1, "Revise")
    assert caught.value.code == "doc_conflict"
    assert caught.value.details["diff"] == "too_large"


def test_newline_diff(store):
    key = make(store, "a")
    docs.update(store, "alice", key, "b", 1, "Revise")
    assert "-a\n\\ No newline at end of file\n+b\n" in docs.diff(store, "alice", key, 1, 2)


def test_list_filtered_and_paged(store):
    old = make(store)
    new = make(store)
    page = docs.list_docs(store, "alice", board="project", limit=1)
    assert [d.id for d in page] == [new]
    assert [d.id for d in docs.list_docs(store, "alice", before=new, status="draft")] == [old]
    assert docs.list_docs(store, "alice", status="approved") == []
    assert docs.list_docs(store, "eve") == []
    with pytest.raises(NotAllowed):
        docs.list_docs(store, "eve", board="project")
    with pytest.raises((NotFound, NotAllowed)):
        docs.read(store, "eve", new)
    with pytest.raises((NotFound, NotAllowed)):
        docs.update(store, "eve", new, "x", 1, "Revise")
    with pytest.raises(NotAllowed):
        docs.create(store, "eve", "project", "Title", "x", "First")


def test_fault_rolls_back(store):
    key = make(store)
    before = docs.read(store, "alice", key)

    def fail(event):
        raise RuntimeError("abort")

    store._event_fault = fail
    with pytest.raises(RuntimeError, match="abort"):
        docs.update(store, "alice", key, "Second", 1, "Revise")
    assert docs.read(store, "alice", key) == before
    assert store._db.execute("SELECT count(*) FROM events WHERE type='doc.update'").fetchone()[0] == 0


def add(store, key, *, actor="alice", text="text", **kw):
    return docs.comment(store, actor, key, text, **kw).data["comment_id"]


def test_comment_freshness_and_delivery(store):
    body = "## <heading>\n\nFirst\n\nSecond\n"
    key = make(store, body)
    head = add(store, key, at="<heading>", text="@bob <literal>")
    add(store, key, at="p2")
    add(store, key)
    notices = store.inbox("bob")
    assert any(e.type == "doc.comment" and e.data["comment_id"] == head for e in notices)
    docs.update(store, "alice", key, body.replace("Second", "Updated"), 1, "Change")
    selected = docs.read(store, "bob", key)
    assert [c.outdated for c in selected.comments] == [False, True, False]
    assert selected.summary.open_comments == 3
    first = selected.comments[0]
    assert (first.anchor, first.quote, first.text, first.version) == ("<heading>", "## <heading>", "@bob <literal>", 1)
    docs.update(store, "alice", key, "Gone", 2, "Change")
    assert docs.comments(store, "alice", key)[0].outdated
    docs.restore(store, "alice", key, 1, 3)
    assert not any(c.outdated for c in docs.comments(store, "alice", key))
    with pytest.raises(InvalidInput):
        add(store, key, at="absent")


def test_anchor_skip_nonparagraphs_and_detect_late_change(store):
    body = "# Title\n- item\n```\n# code\n```\n> quote\n\na | b\n--- | ---\nx | y\n\n" + "x" * 5000
    key = make(store, body)
    add(store, key, at="p1")
    with pytest.raises(InvalidInput):
        add(store, key, at="# code")
    docs.update(store, "alice", key, body + "z", 1, "Change")
    comment = docs.comments(store, "bob", key)[0]
    assert comment.outdated
    assert len(comment.quote) < 5000


def test_comment_seek_and_reply_depth(store):
    key = make(store)
    roots = [add(store, key) for _ in range(51)]
    replies = [add(store, key, reply=roots[0]) for _ in range(21)]
    assert [c.id for c in docs.comments(store, "alice", key, limit=999)] == roots[:50]
    assert [c.id for c in docs.comments(store, "alice", key, after=roots[49])] == roots[50:]
    assert [c.id for c in docs.comments(store, "alice", key, parent=roots[0])] == replies[:20]
    assert [c.id for c in docs.comments(store, "alice", key, parent=roots[0], after=replies[19])] == replies[20:]
    with pytest.raises(InvalidInput):
        add(store, key, reply=replies[0])
    with pytest.raises(NotFound):
        add(store, make(store), reply=roots[0])
    docs.resolve(store, "alice", roots[0])
    assert [c.id for c in docs.comments(store, "alice", key)] == roots[1:]
    assert docs.read(store, "alice", key).summary.open_comments == 50


def test_resolve_roles(store):
    for name in ("charlie", "dan", "lead-agent", "extra"):
        store.join(name, "codex", channels=["project"])
    store.lead_take("lead-agent", "project")
    key = make(store)
    roots = [add(store, key, actor="charlie") for _ in range(4)]
    docs.request_review(store, "alice", key, 1, "bob")
    docs.update(store, "dan", key, "Second", 1, "Polish")
    for who in ("alice", "extra"):
        with pytest.raises(NotAllowed):
            docs.resolve(store, who, roots[0])
    with pytest.raises((NotFound, NotAllowed)):
        docs.resolve(store, "eve", roots[0])
    for who, root in zip(("lead-agent", "charlie", "dan", "bob"), roots, strict=True):
        docs.resolve(store, who, root)
    assert not docs.comments(store, "bob", key)


def test_version_bound_reviews(store):
    key = make(store)
    store.join("peer", "codex", channels=["project"])
    for who in ("alice", "peer", "eve"):
        with pytest.raises(NotAllowed):
            docs.request_review(store, "alice", key, 1, who)
    event = docs.request_review(store, "alice", key, 1, "bob")
    assert "bob" in event.recipients
    assert docs.read(store, "bob", key).summary.status == "in_review"
    with pytest.raises(NotAllowed):
        docs.verdict(store, "alice", key, 1, "pass", "Fine")
    passed = docs.verdict(store, "bob", key, 1, "pass", "Fine")
    assert passed.cause == event.id
    assert docs.read(store, "bob", key).summary.status == "approved"
    docs.update(store, "bob", key, "Now my version", 1, "Change")
    state = docs.read(store, "bob", key).summary
    assert (state.approved_version, state.status, state.review_version) == (1, "draft", None)
    docs.request_review(store, "bob", key, 2, "alice")
    with pytest.raises(StaleVerdict):
        docs.verdict(store, "alice", key, 1, "pass", "Wrong")
    docs.verdict(store, "alice", key, 2, "findings", "Revise")
    assert docs.read(store, "alice", key).summary.status == "draft"
    docs.request_review(store, "bob", key, 2, "alice")
    docs.restore(store, "bob", key, 1, 2)
    with pytest.raises(StaleVerdict):
        docs.verdict(store, "alice", key, 2, "pass", "Late")


def test_index_plans(store):
    key = make(store)
    root = add(store, key)
    queries = []
    store._db.set_trace_callback(queries.append)
    try:
        docs.list_docs(store, "alice", board="project")
        docs.list_docs(store, "alice", board="project", status="draft")
        docs.comments(store, "alice", key)
        docs.comments(store, "alice", key, parent=root)
    finally:
        store._db.set_trace_callback(None)
    plans = [str(r[3]) for q in queries if "ORDER BY" in q for r in store._db.execute("EXPLAIN QUERY PLAN " + q)]
    print("\n".join(plans))
    for index in ("docs_board", "docs_status", "doc_comments_top", "doc_comments_replies"):
        assert any(f"INDEX {index} " in s for s in plans)
    assert all("TEMP B-TREE" not in s for s in plans)


@pytest.fixture
def repo(store, tmp_path):
    import subprocess
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, timeout=5)
        return result.stdout.decode().strip()

    def commit():
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-m", "Synthetic")
        return git("rev-parse", "HEAD")

    git("init")
    (root / "guide.md").write_bytes(b"First\r\n\n")
    (root / "link.md").symlink_to("guide.md")
    (root / "large.md").write_bytes(b"x" * 262145)
    (root / "binary.md").write_bytes(b"\xff")
    first = commit()
    store._db.execute("UPDATE channels SET git_dir=?,repo=? WHERE channel='project'", (str(root / ".git"), str(root)))
    return root, first, commit


def test_repo_snapshot(store, repo):
    root, first, commit = repo
    (root / "guide.md").write_text("Working tree")
    key = make(store, None, path="guide.md", commit_sha=first)
    selected = docs.read(store, "alice", key)
    v = selected.version
    assert selected.body == "First\r\n\n"
    assert (v.source, v.repo, v.path, v.commit_sha) == ("repo", str(root), "guide.md", first)
    second = commit()
    docs.update(store, "alice", key, None, 1, "New commit", path="guide.md", commit_sha=second)
    assert docs.read(store, "alice", key).body == "Working tree"
    with pytest.raises(InvalidInput):
        make(store, "injected", path="guide.md", commit_sha=first)
    with pytest.raises(BoardError):
        docs.create(store, "eve", "other", "Guide", None, "Initial", path="guide.md", commit_sha=first)


@pytest.mark.parametrize("path", ["../guide.md", "/guide.md", "docs/../guide.md", "link.md", "binary.md", "missing.md"])
def test_reject_invalid_repo_source(store, repo, path):
    _, first, _ = repo
    with pytest.raises(BoardError):
        make(store, None, path=path, commit_sha=first)
    assert not docs.list_docs(store, "alice")


def test_reject_large_repo_body(store, repo):
    _, first, _ = repo
    with pytest.raises(TooLarge):
        make(store, None, path="large.md", commit_sha=first)


def test_repo_preflight_before_write_lock_and_fence(store, repo, monkeypatch):
    from agent_board import store_repo
    _, first, _ = repo
    original = store_repo.read_doc_snapshot

    def swap(*args, **kw):
        assert not store._db.in_transaction
        result = original(*args, **kw)
        store._db.execute("UPDATE channels SET repo=NULL WHERE channel='project'")
        return result

    monkeypatch.setattr(store_repo, "read_doc_snapshot", swap)
    with pytest.raises(BoardError):
        make(store, None, path="guide.md", commit_sha=first)
    assert not docs.list_docs(store, "alice")


def test_generic_thread_uses_doc_subject_and_read_scope(store):
    key = make(store)
    event = docs.comment(store, "bob", key, "Looks good")
    assert event.subject == key
    assert event.task_id is None
    for snapshot in (True, False):
        events = store.read_thread("alice", key, snapshot=snapshot)
        assert [e.subject for e in events] == [key, key]
        with pytest.raises(NotAllowed):
            store.read_thread("eve", key, snapshot=snapshot)
    for alias in ("T", "R"):
        with pytest.raises(NotFound):
            store.read_thread("alice", key.replace("DOC-", alias))


def test_generic_post_points_to_doc_command(store):
    key = make(store)
    with pytest.raises(BoardError) as caught:
        store.post("bob", key, "Discussion")
    assert caught.value.code == "use_doc_command"
    assert len(store.read_thread("bob", key)) == 1


def test_document_schema_keeps_v6_event_triggers(store):
    from agent_board.store_schema import EVENT_BOARD_TRIGGERS
    triggers = {row[0] for row in store._db.execute("SELECT sql FROM sqlite_schema WHERE type='trigger'")}
    assert set(EVENT_BOARD_TRIGGERS) <= triggers


@pytest.mark.parametrize("path", [".git", "dir/.Git/sub.md", ".env", "dir/.EnV/sub.md", "dir/.env.sample", "dir/.ENV.sample/sub.md"])
def test_snapshot_rejects_private_components_before_any_repo_io(monkeypatch, path):
    from agent_board import store_repo

    def unexpected(*args, **kw):
        pytest.fail("Invalid path reached repository inspection")

    monkeypatch.setattr(store_repo, "fence_checkout", unexpected)
    monkeypatch.setattr(store_repo.subprocess, "run", unexpected)
    with pytest.raises(InvalidInput):
        store_repo.read_doc_snapshot("unused-root", "unused-git-dir", path, "a" * 40, limit=docs.MAX_BODY_BYTES)


def test_snapshot_refuses_oversized_blob_before_read(monkeypatch):
    from subprocess import CompletedProcess
    from agent_board import store_repo

    sha = "a" * 40
    expected_size = docs.MAX_BODY_BYTES + 1
    calls = []
    metadata = f"100644 blob {'b' * 40} {expected_size}\tsample.md\x00".encode()

    def run(command, **kw):
        if "rev-parse" in command:
            calls.append("commit")
            data = sha.encode()
        elif "ls-tree" in command:
            calls.append("metadata")
            data = metadata
        else:
            pytest.fail("Oversized blob reached a content read")
        return CompletedProcess(command, 0, data)

    monkeypatch.setattr(store_repo, "fence_checkout", lambda *args: store_repo.Checkout("git-dir", None, None))
    monkeypatch.setattr(store_repo.subprocess, "run", run)
    with pytest.raises(TooLarge):
        store_repo.read_doc_snapshot("root", "git-dir", "sample.md", sha, limit=docs.MAX_BODY_BYTES)
    assert calls == ["commit", "metadata"]


@pytest.mark.parametrize("restore", [False, True], ids=["trivial-edit", "restored-body"])
def test_review_rejects_earlier_author_before_first_approval(store, restore):
    key = make(store)
    docs.update(store, "bob", key, "First \n", 1, "Whitespace")
    if restore:
        docs.restore(store, "bob", key, 1, 2)
    with pytest.raises(NotAllowed) as caught:
        docs.request_review(store, "bob", key, 3 if restore else 2, "alice")
    assert caught.value.code == "not_allowed"
    assert docs.read(store, "bob", key).summary.status == "draft"
    assert not store.inbox("alice", event_types=["doc.review.request"])


def test_earlier_author_is_eligible_only_after_approval(store):
    key = make(store)
    docs.request_review(store, "alice", key, 1, "bob")
    docs.verdict(store, "bob", key, 1, "pass", "Verified")
    docs.update(store, "bob", key, "Second", 1, "Edit")
    docs.request_review(store, "bob", key, 2, "alice")
    docs.verdict(store, "alice", key, 2, "pass", "Verified")
    docs.update(store, "alice", key, "Third", 2, "Edit")
    docs.update(store, "bob", key, "Fourth", 3, "Edit")
    with pytest.raises(NotAllowed):
        docs.request_review(store, "bob", key, 4, "alice")
    assert docs.read(store, "bob", key).summary.approved_version == 2


def test_uninvolved_cross_kind_reviewer_can_approve(store):
    store.join("reader", "codex", channels=["project"])
    key = make(store)
    docs.update(store, "bob", key, "Second", 1, "Edit")
    docs.request_review(store, "bob", key, 2, "reader")
    docs.verdict(store, "reader", key, 2, "pass", "Fine")
    assert docs.read(store, "bob", key).summary.approved_version == 2


def test_verdict_rechecks_authorship_of_existing_slot(store):
    store.join("reader", "codex", channels=["project"])
    key = make(store)
    docs.update(store, "bob", key, "Second", 1, "Edit")
    docs.request_review(store, "bob", key, 2, "reader")
    # Model a slot assigned before the stricter eligibility rule.
    store._db.execute("UPDATE docs SET reviewer='alice' WHERE thread_id=?", (int(key[4:]),))
    with pytest.raises(NotAllowed):
        docs.verdict(store, "alice", key, 2, "pass", "Fine")
    assert docs.read(store, "bob", key).summary.status == "in_review"


def test_review_history_uses_author_version_seek(store):
    key = make(store)
    queries = []
    store._db.set_trace_callback(queries.append)
    try:
        docs.request_review(store, "alice", key, 1, "bob")
        docs.verdict(store, "bob", key, 1, "pass", "Fine")
    finally:
        store._db.set_trace_callback(None)
    checks = [q for q in queries if "FROM doc_versions" in q and "author=" in q]
    assert len(checks) == 2
    for q in checks:
        plan = [str(row[3]) for row in store._db.execute("EXPLAIN QUERY PLAN " + q)]
        print("\n".join(plan))
        assert any("COVERING INDEX doc_versions_by_author (doc_id=? AND author=? AND version>?)" in step for step in plan)
        assert any("COVERING INDEX doc_versions_by_source_author (doc_id=? AND source_author=? AND version>?)" in step for step in plan)


def _approve(store, key, version, reviewer="carol"):
    docs.request_review(store, "bob", key, version, reviewer)
    docs.verdict(store, reviewer, key, version, "pass", "Checked")


def _approved_second(store, *, approve_first=False):
    store.join("carol", "cursor", channels=["project"])
    store.join("dave", "claude", channels=["project"])
    key = make(store)
    if approve_first:
        _approve(store, key, 1)
    docs.update(store, "bob", key, "Second", 1, "Edit")
    _approve(store, key, 2)
    return key


@pytest.mark.parametrize("approved_source", [False, True], ids=["unapproved-source", "approved-source"])
@pytest.mark.parametrize("stage", ["request", "verdict"])
def test_source_author_cannot_review_restored_text_after_approval(store, approved_source, stage):
    key = _approved_second(store, approve_first=approved_source)
    docs.restore(store, "dave", key, 1, 2)
    if stage == "verdict":
        docs.request_review(store, "dave", key, 3, "carol")
        # Simulate a slot assigned under the prior eligibility rule.
        store._db.execute("UPDATE docs SET reviewer='alice' WHERE thread_id=?", (int(key[4:]),))
    before = store.read_thread("alice", key)
    with pytest.raises(NotAllowed):
        if stage == "request":
            docs.request_review(store, "dave", key, 3, "alice")
        else:
            docs.verdict(store, "alice", key, 3, "pass", "Checked")
    assert store.read_thread("alice", key) == before
    assert docs.read(store, "alice", key).summary.approved_version == 2


def test_chained_restore_keeps_original_author_through_approval(store):
    key = _approved_second(store)
    docs.restore(store, "dave", key, 1, 2)
    _approve(store, key, 3)
    docs.update(store, "bob", key, "Fourth", 3, "Edit")
    docs.restore(store, "bob", key, 3, 4)
    with pytest.raises(NotAllowed):
        docs.request_review(store, "bob", key, 5, "alice")
    _approve(store, key, 5)
    text = docs.read(store, "alice", key)
    assert text.summary.approved_version == 5 and text.body == "First\n"
    # The later approval resets both authorship windows.
    docs.update(store, "bob", key, "Sixth", 5, "Edit")
    _approve(store, key, 6, "alice")


def test_edit_after_restore_keeps_both_identities_until_approval(store):
    key = _approved_second(store)
    docs.restore(store, "dave", key, 1, 2)
    docs.update(store, "carol", key, "Fourth", 3, "Edit")
    for author in ("alice", "dave"):
        with pytest.raises(NotAllowed):
            docs.request_review(store, "carol", key, 4, author)
    _approve(store, key, 4, "bob")


def test_restore_by_original_author_of_approved_text(store):
    key = _approved_second(store, approve_first=True)
    docs.restore(store, "alice", key, 1, 2)
    docs.update(store, "bob", key, "Fourth", 3, "Edit")
    with pytest.raises(NotAllowed):
        docs.request_review(store, "bob", key, 4, "alice")
    _approve(store, key, 4)


def test_reviewer_may_share_original_kind_if_independent_of_current_writer(store):
    key = _approved_second(store)
    docs.update(store, "alice", key, "Third", 2, "Edit")
    docs.restore(store, "alice", key, 2, 3)
    # Alice (codex) restored Bob's (claude) text. Dave (claude) never wrote it.
    with pytest.raises(NotAllowed):
        docs.request_review(store, "alice", key, 4, "bob")
    _approve(store, key, 4, "dave")


def test_intermediate_restorer_counts_only_within_current_approval_window(store):
    key = _approved_second(store)
    docs.restore(store, "dave", key, 1, 2)
    docs.update(store, "carol", key, "Fourth", 3, "Edit")
    docs.restore(store, "carol", key, 3, 4)
    with pytest.raises(NotAllowed):
        docs.request_review(store, "carol", key, 5, "dave")
    _approve(store, key, 5, "bob")
    docs.update(store, "carol", key, "Sixth", 5, "Edit")
    docs.restore(store, "carol", key, 5, 6)
    with pytest.raises(NotAllowed):
        docs.request_review(store, "carol", key, 7, "alice")
    _approve(store, key, 7, "dave")
