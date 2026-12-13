from io import BytesIO
import json

import pytest

from agent_board import attachment_envelope as envelope
from agent_board.errors import AttachmentTooLarge, InvalidInput


def test_manifest_and_file_bytes_round_trip_in_declared_order():
    files = (("one.md", b"one"), ("two.txt", b"two"))
    body = b"".join(envelope.encode({"text": "Please read"}, files))
    stream = BytesIO(body)
    fields, entries = envelope.read_manifest(stream, len(body))
    assert fields == {"text": "Please read"}
    assert envelope.read_files(stream, entries) == files
    assert stream.read() == b""


def test_oversize_prefix_is_refused_before_manifest_is_read():
    stream = BytesIO((65537).to_bytes(4, "big") + b"unused")
    with pytest.raises(AttachmentTooLarge):
        envelope.read_manifest(stream, len(stream.getvalue()))
    assert stream.tell() == 4


@pytest.mark.parametrize("change", ["extra", "boolean-length", "trailing", "empty"])
def test_invalid_declarations_are_refused_before_file_bytes(change):
    manifest = {"fields": {"text": "hello"}, "files": [{"filename": "note.md", "byte_size": 2}]}
    if change == "extra":
        manifest["extra"] = 1
    if change == "boolean-length":
        manifest["files"][0]["byte_size"] = True
    if change == "empty":
        manifest["files"] = []
    encoded = json.dumps(manifest).encode()
    stream = BytesIO(len(encoded).to_bytes(4, "big") + encoded + b"ok")
    with pytest.raises(InvalidInput):
        envelope.read_manifest(stream, len(stream.getvalue()) + (change == "trailing"))
    assert stream.tell() <= 4 + len(encoded)


def test_short_file_stream_fails_the_bundle():
    with pytest.raises(InvalidInput):
        envelope.read_files(BytesIO(b"a"), (("note.md", 2),))
