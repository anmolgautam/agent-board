"""Attachment file failure and recovery tests in a temporary board directory."""

from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import traceback

import pytest

from agent_board import attachment_files
from agent_board.attachment_files import BlobFiles, SweepResult
from agent_board.errors import AttachmentUnavailable


def _path(disk: BlobFiles, content: bytes) -> Path:
    key = sha256(content).hexdigest()
    return disk.root / "sha256" / key[:2] / key


def _publish(disk: BlobFiles, content: bytes) -> Path:
    with disk.stage(content) as staged:
        disk.publish(staged)
    return _path(disk, content)


def test_sweep_skips_and_counts_irregular_shards(tmp_path):
    with closing(BlobFiles(tmp_path / "board.db")) as disk:
        valid = _publish(disk, b"orphan")
        bad_name = next(name for name in ("ab", "cd") if name != valid.parent.name)
        irregular = valid.parent.parent / bad_name
        irregular.mkdir()
        irregular.chmod(0o755)
        untouched = irregular / (bad_name + "0" * 62)
        untouched.write_bytes(b"leave in unexpected directory")

        result = disk.cleanup(staging=False, eligible=lambda name: True, cutoff=float("inf"))

        assert result == SweepResult(examined=3, removed=1, complete=True)
        assert untouched.is_file()
        assert not valid.exists()


def test_sweep_restarts_after_an_iterator_failure(tmp_path, monkeypatch):
    with closing(BlobFiles(tmp_path / "board.db")) as disk:
        orphan = _publish(disk, b"orphan")
        scan = disk.entries

        def interrupted_scan(*, staging):
            yield None
            raise AttachmentUnavailable("Synthetic interrupted scan")

        monkeypatch.setattr(disk, "entries", interrupted_scan)
        with pytest.raises(AttachmentUnavailable, match="interrupted scan"):
            disk.cleanup(staging=False, eligible=lambda name: True, cutoff=float("inf"))

        monkeypatch.setattr(disk, "entries", scan)
        result = disk.cleanup(staging=False, eligible=lambda name: True, cutoff=float("inf"))
        assert result == SweepResult(examined=2, removed=1, complete=True)
        assert not orphan.exists()


@pytest.mark.parametrize("error", [TimeoutError("caller timed out"), OSError("caller failed")])
def test_stage_preserves_caller_errors(tmp_path, error):
    disk = BlobFiles(tmp_path / "board.db")
    with pytest.raises(type(error)) as failure, disk.stage(b"payload"):
        raise error
    assert failure.value is error
    assert not list((disk.root / "staging").iterdir())


@pytest.mark.parametrize("raise_inside", [False, True])
def test_stage_cleanup_tolerates_a_disappearing_file(tmp_path, raise_inside):
    disk = BlobFiles(tmp_path / "board.db")
    caller_error = ValueError("caller failed")

    def stage_and_remove():
        with disk.stage(b"payload") as staged:
            (disk.root / "staging" / staged.name).unlink()
            if raise_inside:
                raise caller_error

    if raise_inside:
        with pytest.raises(ValueError) as failure:
            stage_and_remove()
        assert failure.value is caller_error
    else:
        stage_and_remove()


def test_missing_blob_emits_only_its_code_and_hides_the_digest(tmp_path, caplog):
    disk = BlobFiles(tmp_path / "board.db")
    content = b"missing bytes"
    target = _publish(disk, content)
    target.unlink()
    digest = bytes.fromhex(target.name)

    with pytest.raises(AttachmentUnavailable) as failure:
        disk.open(digest, len(content))

    assert target.name not in "".join(traceback.format_exception(failure.value))
    assert failure.value.__cause__ is None
    assert [record.getMessage() for record in caplog.records] == ["attachment_unavailable"]
    assert all(record.exc_info is None for record in caplog.records)


def test_descriptor_checks_metadata_before_hashing_and_keeps_the_open_file(tmp_path, monkeypatch):
    disk = BlobFiles(tmp_path / "board.db")
    content = b"the bytes in the opened inode"
    target = _publish(disk, content)
    digest = bytes.fromhex(target.name)

    with monkeypatch.context() as scoped:
        def forbid_hash(*args, **kwargs):
            pytest.fail("opening the descriptor must not hash the content")

        scoped.setattr(attachment_files, "file_digest", forbid_hash)
        with pytest.raises(AttachmentUnavailable):
            disk.open_descriptor(digest, len(content) + 1)
        stream = disk.open_descriptor(digest, len(content))
    with stream:
        target.unlink()
        stream.seek(4)
        assert disk.verify(stream, digest) is stream
        assert stream.tell() == 0
        assert stream.read() == content


def test_verify_closes_a_failed_descriptor_and_logs_only_the_code(tmp_path, caplog):
    disk = BlobFiles(tmp_path / "board.db")
    target = _publish(disk, b"original")
    digest = bytes.fromhex(target.name)
    target.chmod(0o600)
    target.write_bytes(b"modified")
    target.chmod(0o400)

    stream = disk.open_descriptor(digest, 8)
    with pytest.raises(AttachmentUnavailable):
        disk.verify(stream, digest)

    assert stream.closed
    assert [record.getMessage() for record in caplog.records] == ["attachment_unavailable"]
    assert all(record.exc_info is None for record in caplog.records)


def test_publish_reuses_healthy_bytes_across_instances_without_hashing_under_writer(tmp_path, monkeypatch):
    database = tmp_path / "board.db"
    content = b"already published"
    target = _publish(BlobFiles(database), content)
    inode = target.stat().st_ino
    new_disk = BlobFiles(database)

    with new_disk.stage(content) as staged:
        synced_inodes = []
        fsync = os.fsync

        def forbid_hash(*args, **kwargs):
            pytest.fail("publishing inside the writer must not hash file bytes")

        def record_sync(fd):
            synced_inodes.append(os.fstat(fd).st_ino)
            fsync(fd)

        monkeypatch.setattr(attachment_files, "file_digest", forbid_hash)
        monkeypatch.setattr(os, "fsync", record_sync)
        new_disk.publish(staged)
        assert target.stat().st_ino == inode
        assert target.parent.stat().st_ino in synced_inodes


def test_publish_validates_staged_metadata_before_repair(tmp_path):
    disk = BlobFiles(tmp_path / "board.db")
    target = _publish(disk, b"original")
    target.unlink()
    with disk.stage(b"original") as staged:
        source = disk.root / "staging" / staged.name
        info = source.stat()
        source.chmod(0o600)
        source.write_bytes(b"modified")
        os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns - 1_000_000_000))
        source.chmod(0o400)
        with pytest.raises(AttachmentUnavailable):
            disk.publish(staged)
    assert not target.exists()
