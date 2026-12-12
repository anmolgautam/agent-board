"""Custody of immutable attachment bytes for one SQLite board database."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager, ExitStack, suppress
from dataclasses import dataclass
from hashlib import file_digest, sha256
from io import BufferedReader
import logging
import os
from pathlib import Path
from secrets import token_hex
import stat
from typing import BinaryIO, cast

from .errors import AttachmentQuotaExceeded, AttachmentTooLarge, AttachmentUnavailable

MAX_FILE_BYTES = 10_000_000
DISK_RESERVE_BYTES = 250_000_000
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_UNAVAILABLE = "Attachment unavailable"
_LOG = logging.getLogger(__name__)

type _FileIdentity = tuple[int, int, int]
type _Fingerprint = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class StagedBlob:
    """A private, flushed snapshot valid only inside its staging context."""

    name: str
    digest: bytes
    byte_size: int
    identity: _FileIdentity
    existing: _Fingerprint | None


class _MissingAttachment(AttachmentUnavailable):
    pass


@contextmanager
def _filesystem() -> Iterator[None]:
    try:
        yield
    except FileNotFoundError:
        raise _MissingAttachment(_UNAVAILABLE) from None
    except OSError:
        raise AttachmentUnavailable(_UNAVAILABLE) from None


def _close_fd(fd: int) -> None:
    with suppress(OSError):
        os.close(fd)


@contextmanager
def _directory(parent: int, name: str, *, create: bool) -> Iterator[int]:
    with _filesystem():
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            else:
                os.fsync(parent)
        fd = os.open(name, _DIRECTORY, dir_fd=parent)
    try:
        with _filesystem():
            info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise AttachmentUnavailable(_UNAVAILABLE)
        yield fd
    finally:
        _close_fd(fd)


def _unlink(directory: int, name: str) -> None:
    with _filesystem(), suppress(FileNotFoundError):
        os.unlink(name, dir_fd=directory)


@contextmanager
def _temporary(directory: int, name: str) -> Iterator[None]:
    try:
        yield
    except BaseException:
        with suppress(AttachmentUnavailable):
            _unlink(directory, name)
        raise
    else:
        _unlink(directory, name)


def _identity(info: os.stat_result) -> _FileIdentity:
    # A staged inode's ctime changes as publication adds and removes hard links.
    return info.st_dev, info.st_ino, info.st_mtime_ns


def _fingerprint(info: os.stat_result) -> _Fingerprint:
    return (*_identity(info), info.st_ctime_ns)


def _valid_blob(info: os.stat_result, byte_size: int) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o400 and info.st_size == byte_size)


def _open_blob(directory: int, name: str, byte_size: int) -> tuple[BinaryIO, os.stat_result]:
    with _filesystem(), ExitStack() as cleanup:
        fd = os.open(name, _READ, dir_fd=directory)
        cleanup.callback(_close_fd, fd)
        info = os.fstat(fd)
        if not _valid_blob(info, byte_size):
            raise AttachmentUnavailable(_UNAVAILABLE)
        stream = os.fdopen(fd, "rb")
        cleanup.pop_all()
    return stream, info


def _children(directory: int) -> Iterator[os.DirEntry[str]]:
    with _filesystem():
        entries = os.scandir(directory)
    with entries:
        while True:
            with _filesystem():
                entry = next(entries, None)
            if entry is None:
                return
            yield entry


class BlobFiles:
    """Publish and read content-addressed files beside one database."""

    def __init__(self, database: Path) -> None:
        self._scans: dict[bool, Generator[tuple[int, str] | None]] = {}
        self._last_published: tuple[bytes, _Fingerprint] | None = None
        self.root = database.with_name("blobs" if database.name == "board.db" else database.name + ".blobs")

    @contextmanager
    def _at(self, *components: str, create: bool = False) -> Iterator[int]:
        with ExitStack() as stack:
            with _filesystem():
                parent = os.open(self.root.parent, _DIRECTORY)
            stack.callback(_close_fd, parent)
            for name in (self.root.name, *components):
                parent = stack.enter_context(_directory(parent, name, create=create))
            yield parent

    def _check_existing(self, digest: bytes, byte_size: int) -> _Fingerprint | None:
        key = digest.hex()
        try:
            with self._at("sha256", key[:2]) as directory:
                stream, info = _open_blob(directory, key, byte_size)
        except _MissingAttachment:
            return None
        except AttachmentUnavailable as error:
            _LOG.warning("%s", error.code)
            return None
        with stream:
            try:
                self.verify(stream, digest)
            except AttachmentUnavailable:
                return None
            with _filesystem():
                after = _fingerprint(os.fstat(stream.fileno()))
        return after if after == _fingerprint(info) else None

    @contextmanager
    def stage(self, content: bytes) -> Iterator[StagedBlob]:
        """Snapshot a bounded file before acquiring the SQLite writer."""
        if not 0 < len(content) <= MAX_FILE_BYTES:
            raise AttachmentTooLarge("Attachment is empty or too large")
        with self._at("staging", create=True) as directory:
            with _filesystem():
                space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize - len(content) < DISK_RESERVE_BYTES:
                raise AttachmentQuotaExceeded("Attachment disk reserve reached")
            name = token_hex(16)
            with _filesystem():
                fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            with _temporary(directory, name):
                with _filesystem(), ExitStack() as cleanup:
                    cleanup.callback(_close_fd, fd)
                    file = os.fdopen(fd, "wb")
                    cleanup.pop_all()
                    with file:
                        file.write(content)
                        file.flush()
                        os.fchmod(fd, 0o400)
                        os.fsync(fd)
                        identity = _identity(os.fstat(fd))
                digest = sha256(content).digest()
                existing = self._check_existing(digest, len(content))
                yield StagedBlob(name, digest, len(content), identity, existing)

    def publish(self, staged: StagedBlob) -> None:
        """Reuse verified bytes or atomically replace the object inside the writer."""
        if (len(staged.digest) != 32 or not 0 < staged.byte_size <= MAX_FILE_BYTES
                or not _is_hex(staged.name, 32)):
            raise AttachmentUnavailable(_UNAVAILABLE)
        key = staged.digest.hex()
        with self._at("staging") as source, self._at("sha256", key[:2], create=True) as dest:
            with _filesystem():
                candidate = os.stat(staged.name, dir_fd=source, follow_symlinks=False)
            if not _valid_blob(candidate, staged.byte_size) or _identity(candidate) != staged.identity:
                raise AttachmentUnavailable(_UNAVAILABLE)
            try:
                with _filesystem():
                    target = os.stat(key, dir_fd=dest, follow_symlinks=False)
            except _MissingAttachment:
                target = None
            if target is not None and _valid_blob(target, staged.byte_size):
                current = _fingerprint(target)
                if current == staged.existing or (staged.digest, current) == self._last_published:
                    with _filesystem():
                        os.fsync(dest)
                    return

            # Keep the original staging name for retries or a failed writer transaction.
            temporary = token_hex(16)
            with _filesystem():
                os.link(staged.name, temporary, src_dir_fd=source, dst_dir_fd=source, follow_symlinks=False)
            with _temporary(source, temporary), _filesystem():
                os.replace(temporary, key, src_dir_fd=source, dst_dir_fd=dest)
                os.fsync(dest)
            with _filesystem():
                target = os.stat(key, dir_fd=dest, follow_symlinks=False)
            self._last_published = staged.digest, _fingerprint(target)

    def open_descriptor(self, digest: bytes, byte_size: int) -> BinaryIO:
        """Open an owned stream at offset zero after checking file metadata only."""
        try:
            if len(digest) != 32 or not 0 < byte_size <= MAX_FILE_BYTES:
                raise AttachmentUnavailable(_UNAVAILABLE)
            key = digest.hex()
            with self._at("sha256", key[:2]) as directory:
                stream, _ = _open_blob(directory, key, byte_size)
        except AttachmentUnavailable as error:
            _LOG.warning("%s", error.code)
            raise
        return stream

    def verify(self, stream: BinaryIO, digest: bytes) -> BinaryIO:
        """Return the same stream rewound after hashing, or close it on failure."""
        try:
            with _filesystem():
                stream.seek(0)
                # The descriptor opened by _open_blob is buffered and supports readinto.
                if file_digest(cast(BufferedReader, stream), "sha256").digest() != digest:
                    raise AttachmentUnavailable(_UNAVAILABLE)
                stream.seek(0)
        except BaseException as error:
            with suppress(OSError):
                stream.close()
            if isinstance(error, AttachmentUnavailable):
                _LOG.warning("%s", error.code)
            raise
        return stream

    def open(self, digest: bytes, byte_size: int) -> BinaryIO:
        """Return a verified descriptor which remains valid through concurrent unlink."""
        return self.verify(self.open_descriptor(digest, byte_size), digest)

    def remove(self, digest: bytes) -> None:
        """Unlink an unreferenced digest under the retained database writer lock."""
        if len(digest) != 32:
            raise AttachmentUnavailable(_UNAVAILABLE)
        key = digest.hex()
        with suppress(_MissingAttachment), self._at("sha256", key[:2]) as dest, _filesystem():
            os.unlink(key, dir_fd=dest)
            os.fsync(dest)

    def entries(self, *, staging: bool) -> Generator[tuple[int, str] | None]:
        """Walk one private namespace incrementally, counting shard and irregular entries."""
        with ExitStack() as stack:
            try:
                root = stack.enter_context(self._at("staging" if staging else "sha256"))
            except _MissingAttachment:
                return
            for entry in _children(root):
                if staging:
                    yield (root, entry.name) if _is_hex(entry.name, 32) else None
                    continue
                yield None
                if not _is_hex(entry.name, 2):
                    continue
                with ExitStack() as shard:
                    try:
                        directory = shard.enter_context(_directory(root, entry.name, create=False))
                    except AttachmentUnavailable:
                        continue
                    for item in _children(directory):
                        if _is_hex(item.name, 64) and item.name.startswith(entry.name):
                            yield directory, item.name
                        else:
                            yield None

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
        while examined < min(50, limit) and has_time():
            try:
                item = next(stream)
            except StopIteration:
                self._scans.pop(staging)
                return SweepResult(examined, removed, True)
            except BaseException:
                self._scans.pop(staging)
                raise
            examined += 1
            if item is None:
                continue
            directory, name = item
            try:
                with _filesystem():
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mtime > cutoff:
                    continue
                if eligible(name):
                    with _filesystem():
                        os.unlink(name, dir_fd=directory)
                        os.fsync(directory)
                    removed += 1
            except _MissingAttachment:
                continue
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
