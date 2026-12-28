"""File custody, transaction and storage-contract tests with isolated boards."""

from contextlib import ExitStack
from hashlib import sha256
import stat

import pytest

from agent_board import attachment_files
from agent_board.errors import BoardError
from waits import MUST_HAPPEN


def test_file_custody_publishes_immutable_bytes_and_reuses_digest(tmp_path):
    disk = attachment_files.BlobFiles(tmp_path / "board.db")
    expected = b"test document\n"
    digest = sha256(expected).digest()
    with ExitStack() as stack:
        first = stack.enter_context(disk.stage(expected))
        second = stack.enter_context(disk.stage(expected))
        assert first.digest == second.digest == digest
        disk.publish(first)
        target = tmp_path / "blobs" / "sha256" / digest.hex()[:2] / digest.hex()
        inode = target.stat().st_ino
        disk.publish(second)
        assert target.stat().st_ino == inode
        assert stat.S_IMODE(target.stat().st_mode) == 0o400
        with disk.open(digest, len(expected)) as stream:
            assert stream.read() == expected
    assert not list((tmp_path / "blobs" / "staging").iterdir())
    assert disk.root != attachment_files.BlobFiles(tmp_path / "other.db").root


def test_read_of_changed_content_fails_closed_then_valid_upload_repairs_it(tmp_path):
    disk = attachment_files.BlobFiles(tmp_path / "board.db")
    original = b"original"
    corrupt = b"modified"
    with disk.stage(original) as staged:
        disk.publish(staged)
    digest = staged.digest
    target = disk.root / "sha256" / digest.hex()[:2] / digest.hex()
    target.chmod(0o600)
    target.write_bytes(corrupt)
    target.chmod(0o400)
    with pytest.raises(BoardError, match="unavailable"):
        disk.open(digest, len(original))

    with disk.open_descriptor(digest, len(original)) as old:
        with disk.stage(original) as replacement:
            disk.publish(replacement)
        assert old.read() == corrupt
    with disk.open(digest, len(original)) as stream:
        assert stream.read() == original


def test_absent_blob_read_does_not_initialize_a_directory(tmp_path):
    disk = attachment_files.BlobFiles(tmp_path / "board.db")
    with pytest.raises(BoardError):
        disk.open(bytes(32), 1)
    assert not disk.root.exists()


def test_post_attachment_is_atomic_and_replay_compares_ordered_content(board):
    from agent_board.errors import CauseReused
    from conftest import BUILDER

    task = board.create()
    store = board.store
    cause = store.post(BUILDER, task, "original")
    blobs = [("first.txt", b"hello"), ("second.txt", b"hello")]
    with store.stage_attachments(blobs) as staged:
        event = store.post(BUILDER, task, "result", cause=cause.id, attachments=staged)
    with store.stage_attachments(blobs) as staged:
        assert store.post(BUILDER, task, "result", cause=cause.id, attachments=staged).id == event.id
    with store.stage_attachments(list(reversed(blobs))) as staged, pytest.raises(CauseReused):
        store.post(BUILDER, task, "result", cause=cause.id, attachments=staged)
    with pytest.raises(CauseReused):
        store.post(BUILDER, task, "result", cause=cause.id)
    metas = store.attachment_metadata(BUILDER, event.id)
    assert [m.filename for m in metas] == ["first.txt", "second.txt"]
    _, stream = store.open_attachment(BUILDER, metas[0].id)
    with stream:
        assert stream.read() == b"hello"
    with store._read():
        assert tuple(store._db.execute("SELECT live_bytes,live_count FROM attachment_board_usage").fetchone()) == (10, 2)


def test_quota_failure_rolls_back_event_inbox_and_question(board, monkeypatch):
    from conftest import BUILDER, REVIEWER
    from agent_board.errors import AttachmentQuotaExceeded

    task = board.create()
    s = board.store
    monkeypatch.setattr(s, "attachment_quota_bytes", 3)
    def counts():
        return tuple(s._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("events", "inbox", "questions", "attachments", "attachment_board_usage"))
    before = counts()
    with s.stage_attachments([("a.log", b"four")]) as staged, pytest.raises(AttachmentQuotaExceeded):
        s.ask(BUILDER, task, REVIEWER, "read?", attachments=staged)
    assert counts() == before


@pytest.mark.parametrize("value", ["0", "-1", "100000000001", "1.0", "１２", " 12", ""])
def test_invalid_quota_configuration_refuses_store(tmp_path, monkeypatch, value):
    from agent_board.store import Store

    monkeypatch.setenv("BOARD_ATTACHMENT_QUOTA_BYTES", value)
    with pytest.raises(BoardError, match="BOARD_ATTACHMENT_QUOTA_BYTES"):
        Store(tmp_path / "board.db")
    assert not (tmp_path / "board.db").exists()


def test_configured_quota_and_default(tmp_path, monkeypatch):
    from contextlib import closing
    from agent_board.store import Store

    monkeypatch.delenv("BOARD_ATTACHMENT_QUOTA_BYTES", raising=False)
    with closing(Store(tmp_path / "default.db")) as store:
        assert store.attachment_quota_bytes == 1_000_000_000
    monkeypatch.setenv("BOARD_ATTACHMENT_QUOTA_BYTES", "1024")
    with closing(Store(tmp_path / "custom.db")) as store:
        assert store.attachment_quota_bytes == 1024


def test_prune_needs_eligible_age_owner_and_matching_plan(board):
    from conftest import BUILDER, COORDINATOR, OWNER
    from agent_board.errors import InvalidInput, NotAllowed

    s = board.store
    first, second = board.create(), board.create()
    events = []
    from agent_board.store_attachments import Prepared

    with s.blobs.stage(b"retained") as blob:
        files = (Prepared("shared.txt", "text/plain", blob),)
        for task in (first, second):
            events.append(s.post(BUILDER, task, "review", attachments=files))
    s.task_cancel(COORDINATOR, first, "complete")
    assert s.prune_attachments(OWNER, first).references == ()
    board.clock.advance(30 * 86400)
    with pytest.raises(NotAllowed):
        s.prune_attachments(BUILDER, first)
    preview = s.prune_attachments(OWNER, first)
    assert preview.references == ("a-1",)
    assert preview.logical_bytes == 8
    assert preview.token
    with pytest.raises(InvalidInput):
        s.prune_attachments(OWNER, first, confirm="different")
    s.prune_attachments(OWNER, first, confirm=preview.token)
    meta = s.attachment_metadata(BUILDER, events[0].id)[0]
    assert meta.availability == "pruned"
    with pytest.raises(BoardError, match="unavailable"):
        s.open_attachment(BUILDER, meta.id)
    _, stream = s.open_attachment(BUILDER, "a-2")
    with stream:
        assert stream.read() == b"retained"
    assert tuple(s._db.execute("SELECT live_bytes,live_count FROM attachment_board_usage").fetchone()) == (8, 1)
    assert s.prune_attachments(OWNER, first).references == ()
    s.task_cancel(COORDINATOR, second, "complete")
    board.clock.advance(30 * 86400)
    s.prune_attachments(OWNER, second, confirm=s.prune_attachments(OWNER, second).token)
    assert not list(s.blobs.root.glob("sha256/*/*"))


def test_orphan_sweep_resumes_without_deleting_live_or_fresh_objects(board):
    import os
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER

    s = board.store
    task = board.create()
    for i in range(65):
        with s.blobs.stage(f"sample {i}".encode()) as blob:
            if i == 0:
                s.post(BUILDER, task, "live", attachments=[Prepared("live.txt", "text/plain", blob)])
                live = blob.digest.hex()
            else:
                s.blobs.publish(blob)
    objects = list(s.blobs.root.glob("sha256/*/*"))
    assert len(objects) == 65
    recent = next(p for p in objects if p.name != live)
    for path in objects:
        stamp = board.clock.now() if path == recent else board.clock.now() - 90000
        os.utime(path, (stamp, stamp))
    removed = 0
    for _ in range(12):
        result = s.sweep_attachment_orphans()
        assert result.examined <= 50
        removed += result.removed
        if result.complete:
            break
    assert result.complete and removed == 63
    assert {p.name for p in s.blobs.root.glob("sha256/*/*")} == {live, recent.name}


def test_startup_cleanup_can_be_called_without_creating_blob_storage(board):
    assert not board.store.blobs.root.exists()
    result = board.store.clean_attachment_staging()
    assert result.removed == 0
    assert not board.store.blobs.root.exists()


def test_startup_sweeps_beyond_first_window_and_second_store_leaves_it_alone(board):
    import os
    from contextlib import closing
    from agent_board.store import Store

    s = board.store
    for i in range(55):
        with s.blobs.stage(str(i).encode()) as blob:
            s.blobs.publish(blob)
    objects = list(s.blobs.root.glob("sha256/*/*"))
    for path in objects:
        os.utime(path, (board.clock.now() - 90000,) * 2)
    with closing(Store(board.path)):
        assert all(p.exists() for p in objects)
    result = s.attachment_startup_maintenance()
    assert result.complete and result.removed == 55 and result.examined > 50
    assert not list(s.blobs.root.glob("sha256/*/*"))


def test_question_answer_and_review_persist_metadata_and_check_parent_visibility(board):
    from agent_board.errors import CauseReused, NotFound
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER, REVIEWER

    s = board.store
    task, claim = board.start()
    origin = s.post(BUILDER, task, "request")
    with s.blobs.stage(b"hello") as file:
        files = (Prepared("note.txt", "text/plain", file),)
        q = s.ask(BUILDER, task, REVIEWER, "Evidence?", cause=origin.id, attachments=files)
        answer = s.answer(REVIEWER, q.data["question_id"], "See note", cause=q.id, attachments=files)
        request = s.review_request(BUILDER, task, claim.id, "a" * 40)
        verdict = s.verdict(REVIEWER, task, "a" * 40, "pass", "Good", cause=request.id, attachments=files)
        for event in (q, answer, verdict):
            assert s.attachment_metadata(REVIEWER, event.id)[0].filename == "note.txt"
        assert s.verdict(REVIEWER, task, "a" * 40, "pass", "Good", cause=request.id, attachments=files).id == verdict.id
        with pytest.raises(CauseReused):
            s.verdict(REVIEWER, task, "a" * 40, "pass", "Good", cause=request.id)
    s.join("different-board", "codex", channels=["elsewhere"])
    with pytest.raises(NotFound, match="Unknown attachment"):
        s.open_attachment("different-board", "a-1")
    with pytest.raises(NotFound, match="Unknown attachment"):
        s.open_attachment("different-board", "a-9999")


def test_partial_publication_rolls_back_records_with_a_recoverable_orphan(board, monkeypatch):
    from agent_board.errors import AttachmentUnavailable
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER

    s = board.store
    task = board.create()
    def count():
        return tuple(s._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("events", "inbox", "attachments", "attachment_board_usage"))
    before = count()
    publish = s.blobs.publish

    def fail_second(snapshot):
        if snapshot.byte_size == 2:
            raise AttachmentUnavailable("test")
        publish(snapshot)

    monkeypatch.setattr(s.blobs, "publish", fail_second)
    with s.blobs.stage(b"1") as first, s.blobs.stage(b"22") as second:
        with pytest.raises(AttachmentUnavailable):
            s.post(BUILDER, task, "two files", attachments=(Prepared("a.txt", "text/plain", first),
                                                           Prepared("b.txt", "text/plain", second)))
    assert count() == before
    assert len(list(s.blobs.root.glob("sha256/*/*"))) == 1


def test_store_backup_pairs_database_with_immutable_blob_tree(board, tmp_path):
    import shutil
    import sqlite3
    from contextlib import closing
    from agent_board.store import Store
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER

    s = board.store
    task = board.create()
    with s.blobs.stage(b"snapshot") as file:
        event = s.post(BUILDER, task, "saved", attachments=[Prepared("doc.txt", "text/plain", file)])
    dest = tmp_path / "restored" / board.path.name
    dest.parent.mkdir(mode=0o700)
    with closing(sqlite3.connect(dest)) as target:
        s._db.backup(target)
    shutil.copytree(s.blobs.root, attachment_files.BlobFiles(dest).root)
    with closing(Store(dest)) as restored:
        meta, = restored.attachment_metadata(BUILDER, event.id)
        record, stream = restored.open_attachment(BUILDER, meta.id)
        assert record == meta
        with stream:
            assert stream.read() == b"snapshot"


def test_owner_scoped_lookup_never_opens_bytes_for_a_hidden_board(board, monkeypatch):
    from agent_board.errors import NotFound
    from agent_board.store_attachments import Prepared, open_scoped_attachment
    from agent_board.store_threads import Boards
    from conftest import BUILDER

    s = board.store
    task = board.create()
    with s.blobs.stage(b"test result") as file:
        s.post(BUILDER, task, "result", attachments=[Prepared("result.txt", "text/plain", file)])
    with s._read():
        record, stream = open_scoped_attachment(s._db, s.blobs, Boards(frozenset({"#ctx-fix"})), "a-1")
        with stream:
            assert record.filename == "result.txt"
            assert stream.read() == b"test result"
    monkeypatch.setattr(s.blobs, "open", lambda *args: pytest.fail("Opened hidden file"))
    for attachment_id in ("a-1", "a-999"):
        with s._read(), pytest.raises(NotFound, match="Unknown attachment"):
            open_scoped_attachment(s._db, s.blobs, Boards(frozenset({"elsewhere"})), attachment_id)


def test_concurrent_writers_cannot_both_spend_the_last_quota(board):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier
    from agent_board.errors import AttachmentQuotaExceeded
    from agent_board.store import Store
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER

    task = board.create()
    ready = Barrier(2)

    def write(index):
        with closing(Store(board.path)) as store:
            store.attachment_quota_bytes = 7
            with store.blobs.stage(b"example") as file:
                ready.wait(timeout=MUST_HAPPEN)
                try:
                    store.post(BUILDER, task, f"post {index}", attachments=[Prepared("a.txt", "text/plain", file)])
                except AttachmentQuotaExceeded:
                    return "over quota"
                return "committed"

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(write, [1, 2])) == ["committed", "over quota"]
    assert tuple(board.store._db.execute("SELECT live_bytes,live_count FROM attachment_board_usage").fetchone()) == (7, 1)


def test_room_attachment_refused_and_plain_post_unchanged(board):
    from agent_board.errors import AttachmentsScopeUnsupported
    from agent_board.store_attachments import Prepared
    from conftest import COORDINATOR
    from test_store_rooms import room

    s = board.store
    subject = room(s, "#ctx-fix")
    before = s.post(COORDINATOR, subject, "ordinary room text")
    with s.blobs.stage(b"notes") as file, pytest.raises(AttachmentsScopeUnsupported):
        s.post(COORDINATOR, subject, "with note", attachments=[Prepared("note.txt", "text/plain", file)])
    assert s.read_thread(COORDINATOR, subject)[-1].id == before.id


def test_prune_pages_over_many_attachments_without_skipping_an_event(board):
    from agent_board.store_attachments import Prepared
    from conftest import BUILDER, COORDINATOR, OWNER

    s = board.store
    task = board.create()
    with s.blobs.stage(b"ref") as file:
        bundle = [Prepared(f"log{i}.txt", "text/plain", file) for i in range(5)]
        for i in range(12):
            s.post(BUILDER, task, f"event {i}", attachments=bundle)
    s.task_cancel(COORDINATOR, task, "finished")
    board.clock.advance(30 * 86400)
    first = s.prune_attachments(OWNER, task)
    assert len(first.references) == 50 and first.next_cursor is not None
    s.prune_attachments(OWNER, task, confirm=first.token)
    second = s.prune_attachments(OWNER, task, cursor=first.next_cursor)
    assert len(second.references) == 10 and second.next_cursor is None
    assert set(first.references).isdisjoint(second.references)
    s.prune_attachments(OWNER, task, cursor=first.next_cursor, confirm=second.token)
    assert tuple(s._db.execute("SELECT live_bytes,live_count FROM attachment_board_usage").fetchone()) == (0, 0)


def test_expired_startup_time_budget_returns_without_deleting_files(board):
    from collections import deque

    s = board.store
    times = deque([0.0, 3.0])
    result = s.attachment_startup_maintenance(monotonic=times.popleft)
    assert not result.complete and result.examined == result.removed == 0
    assert not s.blobs.root.exists()
