"""Versioned attachment envelope shared by the Unix client and request worker."""

from collections.abc import Sequence
import json
from typing import BinaryIO

from .attachment_types import MAX_ATTACHMENT_BYTES, normalize_filename
from .errors import AttachmentTooLarge, InvalidInput
from .store_attachments import MAX_EVENT_BYTES, MAX_FILES

MEDIA_TYPE = "application/vnd.agent-board.attachments.v1"
MANIFEST_LIMIT = 65536
MAX_BODY = 4 + MANIFEST_LIMIT + MAX_EVENT_BYTES
FileBytes = tuple[tuple[str, bytes], ...]
ManifestEntries = tuple[tuple[str, int], ...]


def encode(fields: dict[str, object], files: Sequence[tuple[str, bytes]]) -> tuple[bytes, ...]:
    """Produce reusable chunks whose sum is the exact HTTP content length."""
    entries = [{"filename": name, "byte_size": len(content)} for name, content in files]
    _entries(entries)
    manifest = json.dumps({"fields": fields, "files": entries}, separators=(",", ":")).encode()
    if len(manifest) > MANIFEST_LIMIT:
        raise AttachmentTooLarge()
    return (len(manifest).to_bytes(4, "big"), manifest, *(content for _, content in files))


def _entries(raw: object) -> ManifestEntries:
    if not isinstance(raw, list) or not raw:
        raise InvalidInput()
    if len(raw) > MAX_FILES:
        raise AttachmentTooLarge()
    result = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"filename", "byte_size"}:
            raise InvalidInput()
        name, size = entry["filename"], entry["byte_size"]
        if not isinstance(name, str) or type(size) is not int or size <= 0:
            raise InvalidInput()
        if size > MAX_ATTACHMENT_BYTES:
            raise AttachmentTooLarge()
        result.append((normalize_filename(name), size))
    if sum(size for _, size in result) > MAX_EVENT_BYTES:
        raise AttachmentTooLarge()
    return tuple(result)


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidInput()
    return result


def _exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise InvalidInput("Incomplete attachment envelope")
    return data


def read_manifest(stream: BinaryIO, content_length: int) -> tuple[dict[str, object], ManifestEntries]:
    """Validate all declarations before any attachment bytes are read."""
    if content_length < 4:
        raise InvalidInput()
    length = int.from_bytes(_exact(stream, 4), "big")
    if length > MANIFEST_LIMIT:
        raise AttachmentTooLarge()
    if length > content_length - 4:
        raise InvalidInput()
    try:
        manifest = json.loads(_exact(stream, length).decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, RecursionError) as error:
        raise InvalidInput() from error
    if not isinstance(manifest, dict) or set(manifest) != {"fields", "files"} or not isinstance(manifest["fields"], dict):
        raise InvalidInput()
    entries = _entries(manifest["files"])
    if 4 + length + sum(size for _, size in entries) != content_length:
        raise InvalidInput("Attachment sizes do not match the request length")
    return manifest["fields"], entries


def read_files(stream: BinaryIO, entries: ManifestEntries) -> FileBytes:
    """Read the ordered file bodies declared by a validated manifest."""
    return tuple((name, _exact(stream, size)) for name, size in entries)
