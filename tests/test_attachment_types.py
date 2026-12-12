"""Exercise attachment admission with generated, inert fixture bytes."""

import struct
import zlib

import pytest

from agent_board.attachment_types import classify
from agent_board.errors import AttachmentTooLarge, AttachmentTypeRefused


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def _png(width: int = 1, height: int = 1, extra: bytes = b"") -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + extra
        + _png_chunk(b"IDAT", zlib.compress(b"\x00\x80")) + _png_chunk(b"IEND", b"")
    )


def _gif(width: int = 1, height: int = 1, frames: int = 1, *, left: int = 0) -> bytes:
    screen = struct.pack("<HHBBB", width, height, 0x80, 0, 0)
    palette = b"\x00\x00\x00\xff\xff\xff"
    frame = b"," + struct.pack("<HHHHB", left, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
    return b"GIF89a" + screen + palette + frame * frames + b";"


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return bytes((0xff, marker)) + struct.pack(">H", len(payload) + 2) + payload


def _jpeg(width: int = 1, height: int = 1, marker: int = 0xc0) -> bytes:
    quantization = _jpeg_segment(0xdb, b"\x00" + b"\x01" * 64)
    huffman_tree = b"\x01" + b"\x00" * 16
    huffman = _jpeg_segment(0xc4, b"\x00" + huffman_tree + b"\x10" + huffman_tree)
    frame = _jpeg_segment(marker, struct.pack(">BHHBBBB", 8, height, width, 1, 1, 0x11, 0))
    scan = _jpeg_segment(0xda, b"\x01\x01\x00\x00\x3f\x00")
    return b"\xff\xd8" + quantization + frame + huffman + scan + b"\x3f\xff\xd9"


def _riff_chunk(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("<I", len(payload)) + payload + b"\x00" * (len(payload) % 2)


def _webp(*chunks: bytes) -> bytes:
    payload = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def _vp8l(width: int = 1, height: int = 1) -> bytes:
    # A solid black lossless pixel with five single-symbol prefix codes.
    bits = [(0, 3)]
    for symbol in (0, 0, 0, 255, 0):
        bits.extend(((1, 1), (0, 1), (int(symbol > 1), 1), (symbol, 8 if symbol > 1 else 1)))
    offset = 0
    stream = 0
    for value, length in bits:
        stream |= value << offset
        offset += length
    dimension_bits = (height - 1) << 14 | (width - 1)
    return _riff_chunk(b"VP8L", b"/" + struct.pack("<I", dimension_bits) + stream.to_bytes((offset + 7) // 8, "little"))


def _vp8(width: int = 1, height: int = 1) -> bytes:
    # A VP8 key-frame header and one opaque partition byte for framing tests.
    return _riff_chunk(b"VP8 ", b"\x30\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00")


def _webp_extended(width: int = 1, height: int = 1, *, frames: int | None = None, left: int = 0) -> bytes:
    flags = 2 if frames is not None else 0
    canvas = (
        _riff_chunk(b"VP8X", bytes((flags, 0, 0, 0)) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"))
    )
    if frames is None:
        return _webp(canvas, _vp8l(width, height))
    settings = _riff_chunk(b"ANIM", b"\x00" * 6)
    descriptor = left.to_bytes(3, "little") + b"\x00" * 9 + b"\x64\x00\x00\x00"
    return _webp(canvas, settings, _riff_chunk(b"ANMF", descriptor + _vp8l()) * frames)


def _pdf(eol: bytes = b"\n") -> bytes:
    data = eol.join((
        b"%PDF-1.7",
        b"1 0 obj", b"<< /Type /Catalog /Pages 2 0 R >>", b"endobj",
        b"2 0 obj", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", b"endobj",
        b"3 0 obj", b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1 1] >>", b"endobj", b"",
    ))
    offsets = [data.index(f"{number} 0 obj".encode()) for number in range(1, 4)]
    return data + eol.join((
        b"xref", b"0 4", b"0000000000 65535 f ", *(f"{offset:010d} 00000 n ".encode() for offset in offsets),
        b"trailer", b"<< /Size 4 /Root 1 0 R >>", b"startxref", str(len(data)).encode(), b"%%EOF", b"",
    ))


def _pdf_xref_stream() -> bytes:
    data = _pdf().partition(b"xref")[0]
    offsets = [data.index(f"{number} 0 obj".encode()) for number in range(1, 4)] + [len(data)]
    references = b"\x00\x00\x00\x00\x00\xff\xff" + b"".join(struct.pack(">BIH", 1, offset, 0) for offset in offsets)
    return b"\n".join((
        data.rstrip(b"\n"), b"4 0 obj",
        b"<< /Type /XRef /Size 5 /Root 1 0 R /W [1 4 2] /Length " + str(len(references)).encode() + b" >>",
        b"stream", references, b"endstream", b"endobj", b"startxref", str(len(data)).encode(), b"%%EOF", b"",
    ))


@pytest.mark.parametrize(("filename", "data", "mime"), [
    ("note.md", b"# Report\n", "text/markdown"),
    ("note.TXT", "aé\tline\r\n".encode(), "text/plain"),
    ("trace.log", b"an ordinary log line\n", "text/plain"),
    ("records.csv", b"name,value\na,1\n", "text/csv"),
    ("delta.diff", b"--- file\n+++ file\n", "text/x-diff"),
    ("delta.patch", b"--- file\n+++ file\n", "text/x-diff"),
    ("record.json", b'{"item":[0,true,null,"a"]}', "application/json"),
    ("pixel.png", _png(), "image/png"),
    ("pixel.GIF", _gif(), "image/gif"),
    ("animated.gif", _gif(frames=2), "image/gif"),
    ("pixel.jpg", _jpeg(), "image/jpeg"),
    ("pixel.jpeg", _jpeg(), "image/jpeg"),
    ("pixel.webp", _webp(_vp8l()), "image/webp"),
    ("lossy.webp", _webp(_vp8()), "image/webp"),
    ("extended.webp", _webp_extended(), "image/webp"),
    ("animated.webp", _webp_extended(frames=2), "image/webp"),
    ("document.pdf", _pdf(), "application/pdf"),
    ("document-crlf.pdf", _pdf(b"\r\n"), "application/pdf"),
    ("document-stream.pdf", _pdf_xref_stream(), "application/pdf"),
])
def test_classifies_generated_supported_files(filename: str, data: bytes, mime: str) -> None:
    assert classify(filename, data) == (filename, mime)


def test_basename_preflight_can_run_without_file_bytes() -> None:
    from agent_board.attachment_types import normalize_filename

    assert normalize_filename("Re\u0301sume\u0301.md") == "Résumé.md"
    with pytest.raises(AttachmentTypeRefused):
        normalize_filename("credentials.json")


def test_normalizes_basename_and_counts_encoded_bytes() -> None:
    assert classify("Re\u0301sume\u0301.md", b"inert") == ("Résumé.md", "text/markdown")
    name = "é" * 57 + "ab.txt"
    assert len(name.encode()) == 120
    assert classify(name, b"inert") == (name, "text/plain")
    with pytest.raises(AttachmentTypeRefused):
        classify("é" + name, b"inert")


@pytest.mark.parametrize("filename", [
    "", ".", "..", ".hidden.txt", "dir/file.txt", "dir\\file.txt", "file\x00.txt", "file\t.txt",
    "file\u202e.txt", "file\u2066.txt", "file\u2028.txt", "file\ud800.txt", " .txt", "CREDENTIALS.JSON", "secrets.txt",
    "id_rsa.txt", "id_ecdsa.txt", "id_ed25519.txt", "public.key", "certificate.pem", "identity.p12",
    "identity.pfx", "diagram.svg", "archive.zip", "report.html", "file.exe", "no-suffix",
])
def test_refuses_disallowed_names_without_echoing_them(filename: str) -> None:
    with pytest.raises(AttachmentTypeRefused) as failure:
        classify(filename, b"sample")
    assert failure.value.code == "attachment_type_refused"
    assert not failure.value.details
    if filename:
        assert filename not in str(failure.value)


def test_rejects_empty_files_and_enforces_exact_file_byte_cap() -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify("empty.txt", b"")
    assert classify("limit.txt", b"x" * 10_000_000) == ("limit.txt", "text/plain")
    with pytest.raises(AttachmentTooLarge) as failure:
        classify("large.txt", b"x" * 10_000_001)
    assert failure.value.code == "attachment_too_large"


@pytest.mark.parametrize(("filename", "data"), [
    ("text.txt", b"prefix\x00suffix"),
    ("text.txt", b"prefix\xffsuffix"),
    ("text.txt", "prefix\u0085suffix".encode()),
    ("text.md", b"\xef\xbb\xbf\n<!-- harmless note -->\n<!DOCTYPE HTML>\n<html><p>Hello</p></html>"),
    ("text.txt", b"<title>Typical standalone document</title><p>Sample</p>"),
    ("picture.txt", b'<?xml version="1.0"?>\r\n<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
    ("picture.png", b"<html><p>Hello</p></html>"),
    ("picture.png", b"<svg/>"),
    ("picture.txt", _pdf()),
    ("picture.txt", b"GIF89a"),
    ("picture.gif", _png()),
    ("picture.png", _gif()),
    ("record.json", b'{"a":NaN}'),
    ("record.json", b'{"a":Infinity}'),
    ("record.json", b'[1,]'),
    ("record.json", b'{"a":"\\q"}'),
    ("record.json", b'{} {}'),
    ("record.json", b"[" * 65 + b"0" + b"]" * 65),
    ("record.json", b"[" + b"0," * 50_000 + b"0]"),
    ("picture.png", _png()[:26]),
    ("picture.png", _png(extra=_png_chunk(b"acTL", struct.pack(">II", 1, 0)))),
    ("picture.png", _png(extra=_png_chunk(b"fcTL", b""))),
    ("picture.png", _png(extra=_png_chunk(b"fdAT", b""))),
    ("picture.png", _png(extra=_png_chunk(b"IDAT", b"") + _png_chunk(b"tEXt", b"Paint\0Blue"))),
    ("picture.png", _png()[:-3]),
    ("picture.png", _png() + b"extra"),
    ("picture.png", _png()[:-1] + b"\x00"),
    ("picture.gif", _gif()[:11]),
    ("picture.gif", _gif()[:-2]),
    ("picture.gif", _gif(left=1)),
    ("picture.gif", _gif(frames=0)),
    ("picture.jpg", _jpeg()[:12]),
    ("picture.jpg", _jpeg(marker=0xc3)),
    ("picture.jpg", _jpeg()[:-2]),
    ("picture.jpg", _jpeg() + b"extra"),
    ("picture.jpg", _jpeg()[:-2] + _jpeg_segment(0xdc, b"\x00\x01") + b"\xff\xd9"),
    ("picture.jpg", b"\xff\xd8\xff\xd9"),
    ("picture.webp", _webp(_vp8l())[:15]),
    ("picture.webp", _webp(_vp8l())[:-1]),
    ("picture.webp", _webp(_vp8l()) + b"extra"),
    ("picture.webp", _webp_extended(frames=1, left=1)),
    ("picture.webp", _webp_extended(frames=0)),
    ("picture.webp", _webp(_riff_chunk(b"VP8L", b"\x00" * 8))),
    ("report.pdf", _pdf()[:15]),
    ("report.pdf", b"%PDF-1.7\nstartxref\n0\n%%EOF\n"),
    ("report.pdf", _pdf().replace(b"startxref", b"wrongxref")),
    ("report.pdf", _pdf() + b"trailing stuff"),
    ("report.pdf", _pdf_xref_stream().replace(b"endstream", b"missingxx")),
])
def test_refuses_invalid_or_mislabelled_content(filename: str, data: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify(filename, data)


@pytest.mark.parametrize(("filename", "data"), [
    ("picture.png", _png(4001, 4000)),
    ("picture.gif", _gif(4001, 4000)),
    ("picture.gif", _gif(frames=61)),
    ("picture.gif", _gif(4000, 4000, frames=5)),
    ("picture.jpeg", _jpeg(4001, 4000)),
    ("picture.webp", _webp(_vp8l(4001, 4000))),
    ("picture.webp", _webp(_vp8(4001, 4000))),
    ("picture.webp", _webp_extended(4001, 4000, frames=1)),
    ("picture.webp", _webp_extended(frames=61)),
    ("picture.webp", _webp_extended(4000, 4000, frames=5)),
])
def test_refuses_images_above_pixel_or_frame_caps(filename: str, data: bytes) -> None:
    with pytest.raises(AttachmentTooLarge):
        classify(filename, data)


@pytest.mark.parametrize(("filename", "data"), [
    ("picture.gif", _gif(frames=60)),
    ("picture.gif", _gif(4000, 4000, frames=4)),
    ("picture.webp", _webp_extended(frames=60)),
    ("picture.webp", _webp_extended(4000, 4000, frames=4)),
    ("nested.json", b"[" * 64 + b"0" + b"]" * 64),
    ("tokens.json", b"[" + b"0," * 49_998 + b"[]]"),
])
def test_accepts_images_and_json_at_their_limits(filename: str, data: bytes) -> None:
    assert classify(filename, data)[0] == filename
