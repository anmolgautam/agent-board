"""Custody of immutable attachment bytes for one SQLite board database."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from hashlib import file_digest, sha256
import os
from pathlib import Path
from secrets import token_hex
import stat
from typing import BinaryIO

from .errors import AttachmentQuotaExceeded, AttachmentTooLarge, AttachmentUnavailable

MAX_FILE_BYTES = 10_000_000
DISK_RESERVE_BYTES = 250_000_000
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@dataclass(frozen=True, slots=True)
class StagedBlob:
    """A private, flushed snapshot valid only inside its staging context."""

    name: str
    digest: bytes
    byte_size: int


@contextmanager
def _directory(parent: int, name: str, *, create: bool) -> Iterator[int]:
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        else:
            os.fsync(parent)
    fd = os.open(name, _DIRECTORY, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise AttachmentUnavailable("Attachment storage unavailable")
        yield fd
    finally:
        os.close(fd)


class BlobFiles:
    """Publish and read content-addressed files beside one database."""

    def __init__(self, database: Path) -> None:
        self._scans: dict[bool, Generator[tuple[int, str] | None]] = {}
        self.root = database.with_name("blobs" if database.name == "board.db" else database.name + ".blobs")

    @contextmanager
    def _at(self, *components: str, create: bool = False) -> Iterator[int]:
        try:
            with ExitStack() as stack:
                parent = os.open(self.root.parent, _DIRECTORY)
                stack.callback(os.close, parent)
                for name in (self.root.name, *components):
                    parent = stack.enter_context(_directory(parent, name, create=create))
                yield parent
        except OSError as exc:
            raise AttachmentUnavailable("Attachment storage unavailable") from exc

    @contextmanager
    def stage(self, content: bytes) -> Iterator[StagedBlob]:
        """Snapshot a bounded file before acquiring the SQLite writer."""
        if not 0 < len(content) <= MAX_FILE_BYTES:
            raise AttachmentTooLarge("Attachment is empty or too large")
        with self._at("staging", create=True) as directory:
            space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize - len(content) < DISK_RESERVE_BYTES:
                raise AttachmentQuotaExceeded("Attachment disk reserve reached")
            name = token_hex(16)
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as file:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
                yield StagedBlob(name, sha256(content).digest(), len(content))
            finally:
                os.unlink(name, dir_fd=directory)

    def publish(self, staged: StagedBlob) -> None:
        """Publish without replacing an existing object, inside the writer transaction."""
        key = staged.digest.hex()
        with self._at("staging") as source, self._at("sha256", key[:2], create=True) as dest:
            fd = os.open(staged.name, _READ, dir_fd=source)
            try:
                os.fchmod(fd, 0o400)
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(staged.name, key, src_dir_fd=source, dst_dir_fd=dest, follow_symlinks=False)
            except FileExistsError:
                with self.open(staged.digest, staged.byte_size):
                    pass
            os.fsync(dest)

    def open(self, digest: bytes, byte_size: int) -> BinaryIO:
        """Return a verified descriptor which remains valid through concurrent unlink."""
        key = digest.hex()
        if len(digest) != 32 or not 0 < byte_size <= MAX_FILE_BYTES:
            raise AttachmentUnavailable("Attachment unavailable")
        with self._at("sha256", key[:2]) as directory, ExitStack() as stack:
            fd = os.open(key, _READ, dir_fd=directory)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o400 or info.st_size != byte_size):
                raise AttachmentUnavailable("Attachment unavailable")
            with os.fdopen(fd, "rb", closefd=False) as check:
                if file_digest(check, "sha256").digest() != digest:
                    raise AttachmentUnavailable("Attachment unavailable")
            os.lseek(fd, 0, os.SEEK_SET)
            return os.fdopen(os.dup(fd), "rb")

    def remove(self, digest: bytes) -> None:
        """Unlink an unreferenced digest under the retained database writer lock."""
        if len(digest) != 32:
            raise AttachmentUnavailable("Attachment unavailable")
        key = digest.hex()
        try:
            with self._at("sha256", key[:2]) as dest:
                try:
                    os.unlink(key, dir_fd=dest)
                except FileNotFoundError:
                    return
                os.fsync(dest)
        except AttachmentUnavailable as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise

    def entries(self, *, staging: bool) -> Generator[tuple[int, str] | None]:
        """Walk one private namespace incrementally, counting shard and irregular entries."""
        try:
            if staging:
                with self._at("staging") as root, os.scandir(root) as children:
                    for entry in children:
                        yield (root, entry.name) if _is_hex(entry.name, 32) else None
                return
            with self._at("sha256") as root, os.scandir(root) as shards:
                for shard in shards:
                    yield None
                    if not _is_hex(shard.name, 2) or not shard.is_dir(follow_symlinks=False):
                        continue
                    with _directory(root, shard.name, create=False) as directory, os.scandir(directory) as items:
                        for item in items:
                            if _is_hex(item.name, 64) and item.name.startswith(shard.name):
                                yield directory, item.name
                            else:
                                yield None
        except AttachmentUnavailable as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise

    def cleanup(
        self, *, staging: bool, eligible: Callable[[str], bool], cutoff: float,
        limit: int = 50, has_time: Callable[[], bool] = lambda: True,
    ) -> SweepResult:
        """Inspect at most 50 entries, retaining open traversal state for the next call."""
        stream = self._scans.get(staging)
        if stream is None:
            stream = self.entries(staging=staging)
            self._scans[staging] = stream
        examined = removed = 0
        try:
            while examined < min(50, limit) and has_time():
                item = next(stream)
                examined += 1
                if item is None:
                    continue
                directory, name = item
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mtime > cutoff:
                        continue
                    if eligible(name):
                        os.unlink(name, dir_fd=directory)
                        os.fsync(directory)
                        removed += 1
                except FileNotFoundError:
                    continue
        except StopIteration:
            self._scans.pop(staging)
            return SweepResult(examined, removed, True)
        return SweepResult(examined, removed, False)

    def close(self) -> None:
        """Release any retained directory descriptors."""
        for stream in self._scans.values():
            stream.close()
        self._scans.clear()


@dataclass(frozen=True, slots=True)
class SweepResult:
    """Counts for one bounded directory window."""

    examined: int
    removed: int
    complete: bool


def _is_hex(value: str, length: int) -> bool:
    return len(value) == length and all(char in "0123456789abcdef" for char in value)
