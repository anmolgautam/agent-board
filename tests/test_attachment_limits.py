"""Exercise attachment boundaries and reconcile the per-board usage ledger."""

from types import SimpleNamespace

import pytest

from agent_board import attachment_files, store_attachments
from agent_board.errors import AttachmentQuotaExceeded, AttachmentTooLarge
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER


@pytest.mark.parametrize("sizes", [(1,) * 5, (10_000_000, 10_000_000, 5_000_000)], ids=["file_count", "event_bytes"])
def test_attachment_bundle_boundary_at_staging_and_post(board, sizes):
    task = board.create()
    store = board.store
    bundle = [(f"file-{index}.txt", bytes([97 + index]) * size) for index, size in enumerate(sizes)]
    extra = ("extra.txt", b"x")

    with store.stage_attachments(bundle) as staged:
        posted = store.post(BUILDER, task, "At the bundle boundary", attachments=staged)
        before = store.read_thread(BUILDER, task)
        with pytest.raises(AttachmentTooLarge), store.stage_attachments([*bundle, extra]):
            pass

        # Stage the extra file on its own, then exercise the independent write-time guard.
        with store.stage_attachments([extra]) as additional, pytest.raises(AttachmentTooLarge):
            store.post(BUILDER, task, "Over the bundle boundary", attachments=staged + additional)

    assert store.read_thread(BUILDER, task) == before
    assert [item.byte_size for item in store.attachment_metadata(BUILDER, posted.id)] == list(sizes)
    assert _ledger(store) == {"#ctx-fix": (sum(sizes), len(sizes))}


def test_board_live_reference_quota_is_shared_across_tasks(board, monkeypatch):
    assert store_attachments.MAX_BOARD_REFS == 10_000
    monkeypatch.setattr(store_attachments, "MAX_BOARD_REFS", 3)
    store = board.store
    first, second = board.create(), board.create()
    store.join("other-lead", "claude", channels=["other"])
    store.coordinator_take("other-lead", "other")
    other = store.create_task("other-lead", "other", "Another board").task_id

    with store.stage_attachments([("shared.txt", b"shared")]) as staged:
        store.post(BUILDER, first, "First reference", attachments=staged)
        store.post(BUILDER, second, "Second reference", attachments=staged)
        store.post(BUILDER, second, "Third reference", attachments=staged)
        before = store.read_thread(BUILDER, first)
        with pytest.raises(AttachmentQuotaExceeded):
            store.post(BUILDER, first, "Over the reference quota", attachments=staged)
        assert store.read_thread(BUILDER, first) == before
        assert _ledger(store) == {"#ctx-fix": (18, 3)}

        store.post("other-lead", other, "Independent quota", attachments=staged)
        assert _ledger(store) == {"#ctx-fix": (18, 3), "other": (6, 1)}

        store.task_cancel(COORDINATOR, first, "Finished")
        board.clock.advance(30 * 86_400)
        preview = store.prune_attachments(OWNER, first)
        assert len(preview.references) == 1
        store.prune_attachments(OWNER, first, confirm=preview.token)
        store.post(BUILDER, second, "Use the released quota", attachments=staged)
        assert _ledger(store) == {"#ctx-fix": (18, 3), "other": (6, 1)}


def test_stage_keeps_disk_reserve_after_the_write(tmp_path, monkeypatch):
    disk = attachment_files.BlobFiles(tmp_path / "board.db")
    block_size = 4096
    reserve = 250_000_000
    blocks_available = reserve // block_size + 1
    space = SimpleNamespace(f_bavail=blocks_available, f_frsize=block_size)
    monkeypatch.setattr(attachment_files.os, "fstatvfs", lambda _fd: space)
    body = b"x" * (blocks_available * block_size - reserve)

    with disk.stage(body) as staged:
        assert staged.byte_size == len(body)

    with pytest.raises(AttachmentQuotaExceeded), disk.stage(body + b"x"):
        pass
    assert not list((disk.root / "staging").iterdir())


@pytest.mark.parametrize("length", [0, 10_000_001], ids=["empty", "over_limit"])
def test_stage_rejects_file_lengths_outside_the_boundary(tmp_path, length):
    disk = attachment_files.BlobFiles(tmp_path / "board.db")
    with pytest.raises(AttachmentTooLarge), disk.stage(b"x" * length):
        pass
    assert not disk.root.exists()


def _ledger(store):
    return {row[0]: (row[1], row[2]) for row in store._db.execute(
        "SELECT channel, live_bytes, live_count FROM attachment_board_usage"
    )}


def _recompute_usage(store):
    return {row[0]: (row[1], row[2]) for row in store._db.execute(
        """SELECT t.channel,
                  COALESCE(SUM(a.byte_size) FILTER (WHERE a.pruned_at IS NULL), 0),
                  COUNT(*) FILTER (WHERE a.pruned_at IS NULL)
           FROM attachments a
           JOIN events e ON e.id = a.event_id
           JOIN threads t ON t.id = e.thread_id
           WHERE t.kind = 'task'
           GROUP BY t.channel"""
    )}


def test_usage_reconciles_with_task_events_replay_and_prunes(board):
    task, claim = board.start()
    survivor = board.create()
    store = board.store
    store.join("other-lead", "claude", channels=["other"])
    store.coordinator_take("other-lead", "other")
    other = store.create_task("other-lead", "other", "Another board").task_id

    def reconcile(expected):
        assert _ledger(store) == _recompute_usage(store) == expected

    reconcile({})
    with store.stage_attachments([("shared.txt", b"shared")]) as staged:
        source = store.post(BUILDER, task, "Start")
        post = store.post(BUILDER, task, "Attachment", cause=source.id, attachments=staged)
        assert store.post(BUILDER, task, "Attachment", cause=source.id, attachments=staged).id == post.id
        reconcile({"#ctx-fix": (6, 1)})

        question = store.ask(BUILDER, task, REVIEWER, "Evidence?", cause=post.id, attachments=staged)
        store.answer(REVIEWER, question.data["question_id"], "See attachment", cause=question.id, attachments=staged)
        request = store.review_request(BUILDER, task, claim.id, "a" * 40)
        store.verdict(REVIEWER, task, "a" * 40, "findings", "Follow up", cause=request.id, attachments=staged)
        reconcile({"#ctx-fix": (24, 4)})

        with store.stage_attachments([("extra.txt", b"abc")]) as extra:
            store.post(BUILDER, survivor, "Retain these", attachments=staged + extra)
        other_post = store.post("other-lead", other, "Other board", attachments=staged)
        reconcile({"#ctx-fix": (33, 6), "other": (6, 1)})

    for closed_task, removed_count, removed_bytes, remaining in [
        (task, 4, 24, (9, 2)),
        (survivor, 2, 9, (0, 0)),
    ]:
        store.task_cancel(COORDINATOR, closed_task, "Finished")
        board.clock.advance(30 * 86_400)
        preview = store.prune_attachments(OWNER, closed_task)
        assert (len(preview.references), preview.logical_bytes) == (removed_count, removed_bytes)
        store.prune_attachments(OWNER, closed_task, confirm=preview.token)
        reconcile({"#ctx-fix": remaining, "other": (6, 1)})

    other_meta, = store.attachment_metadata("other-lead", other_post.id)
    _, stream = store.open_attachment("other-lead", other_meta.id)
    with stream:
        assert stream.read() == b"shared"
