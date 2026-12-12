"""Store attachment metadata validation, snapshot lifetime and database isolation."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

from agent_board import attachment_files
from agent_board.errors import AttachmentsScopeUnsupported, AttachmentTypeRefused, InvalidInput
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR
from test_store_rooms import room


def test_store_rechecks_a_prepared_display_name(board):
    store = board.store
    task = board.create()
    with store.stage_attachments([("sample.txt", b"sample")]) as (file,):
        with pytest.raises(AttachmentTypeRefused):
            store.post(BUILDER, task, "sample", attachments=[replace(file, filename="folder/sample.txt")])
    assert store._db.execute("SELECT count(*) FROM attachments").fetchone()[0] == 0


def test_store_verifies_open_file_outside_shared_read_lock(board, monkeypatch):
    store = board.store
    task = board.create()
    with store.stage_attachments([("sample.txt", b"sample")]) as files:
        event = store.post(BUILDER, task, "sample", attachments=files)
    attachment, = store.attachment_metadata(BUILDER, event.id)
    real_read = store._read
    real_digest = attachment_files.file_digest
    inside_snapshot = False
    checks = []

    @contextmanager
    def checked_snapshot():
        nonlocal inside_snapshot
        with real_read() as now:
            inside_snapshot = True
            try:
                yield now
            finally:
                inside_snapshot = False

    def checked_digest(*args, **kwargs):
        checks.append(inside_snapshot)
        return real_digest(*args, **kwargs)

    monkeypatch.setattr(store, "_read", checked_snapshot)
    monkeypatch.setattr(attachment_files, "file_digest", checked_digest)
    _, stream = store.open_attachment(BUILDER, attachment.id)
    with stream:
        assert stream.read() == b"sample"
    assert checks == [False]


def test_memory_database_refused_without_leaving_attachment_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(InvalidInput, match="SQLite file with WAL"):
        Store(":memory:")
    assert list(tmp_path.iterdir()) == []


def test_room_replay_keeps_attachment_scope_error(board):
    store = board.store
    subject = room(store, "#ctx-fix")
    cause = store.post(COORDINATOR, subject, "original")
    store.post(COORDINATOR, subject, "follow-up", cause=cause.id)
    with store.stage_attachments([("sample.txt", b"sample")]) as files:
        with pytest.raises(AttachmentsScopeUnsupported):
            store.post(COORDINATOR, subject, "follow-up", cause=cause.id, attachments=files)
