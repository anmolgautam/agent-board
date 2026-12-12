"""Snapshot regular attachment sources and publish private caller-owned copies."""

from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
import os
from pathlib import Path
import secrets
import stat
import tempfile

from .attachment_envelope import FileBytes
from .attachment_types import MAX_ATTACHMENT_BYTES, classify, normalize_filename
from .errors import AttachmentTooLarge, AttachmentTypeRefused, InvalidInput
from .paths import LocalFiles
from .store_attachments import MAX_EVENT_BYTES, MAX_FILES

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_SOURCE_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW


@contextmanager
def _directory(path: Path, *, source: bool) -> Iterator[int]:
    absolute = path.absolute()
    if source and any(part.startswith(".") and part != ".." for part in absolute.parts):
        raise AttachmentTypeRefused("Hidden attachment path")
    fd = os.open(absolute.anchor, _DIRECTORY_FLAGS)
    try:
        for part in absolute.parts[1:]:
            child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _version(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _snapshot(path: Path, remaining: int) -> tuple[str, bytes]:
    name = normalize_filename(path.name)
    try:
        with _directory(path.parent, source=True) as parent, ExitStack() as opened:
            fd = os.open(path.name, _SOURCE_FLAGS, dir_fd=parent)
            opened.callback(os.close, fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise AttachmentTypeRefused("Regular attachment file required")
            with os.fdopen(fd, "rb", closefd=False) as source:
                if before.st_size > min(MAX_ATTACHMENT_BYTES, remaining):
                    raise AttachmentTooLarge()
                data = source.read(before.st_size + 1)
                if len(data) != before.st_size or _version(os.fstat(fd)) != _version(before):
                    raise InvalidInput("Attachment changed while reading")
    except OSError:
        raise LocalFiles() from None
    name, _ = classify(name, data)
    return name, data


@contextmanager
def snapshot_files(paths: Sequence[Path]) -> Iterator[FileBytes]:
    """Keep complete immutable file snapshots in flag order throughout a request."""
    if not paths:
        raise InvalidInput()
    if len(paths) > MAX_FILES:
        raise AttachmentTooLarge()
    files: list[tuple[str, bytes]] = []
    remaining = MAX_EVENT_BYTES
    for path in paths:
        name, content = _snapshot(path, remaining)
        files.append((name, content))
        remaining -= len(content)
    yield tuple(files)


def _publish(parent: int, name: str, content: bytes) -> None:
    temporary = ".attachment-" + secrets.token_hex(16)
    fd = os.open(temporary, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Link inside the verified directory so an existing name always survives.
        os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=parent)


def extract_file(out_dir: Path | None, filename: str, content: bytes) -> Path:
    """Publish a complete bounded download without replacing an existing file."""
    name = normalize_filename(filename)
    if not content or len(content) > MAX_ATTACHMENT_BYTES:
        raise InvalidInput("Invalid attachment download length")
    try:
        directory = (Path(tempfile.mkdtemp(prefix="board-attachment-", dir=Path(tempfile.gettempdir()).resolve(strict=True)))
                     if out_dir is None else out_dir.absolute())
    except OSError:
        raise LocalFiles() from None
    try:
        with _directory(directory, source=False) as parent:
            _publish(parent, name, content)
    except OSError:
        if out_dir is None:
            with suppress(OSError):
                directory.rmdir()
        raise LocalFiles() from None
    return directory / name
