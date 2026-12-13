"""Exercise attachment admission with generated, inert fixture bytes."""

import struct
import zlib

import pytest

from agent_board.attachment_types import classify
from agent_board.errors import AttachmentTooLarge, AttachmentTypeRefused


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def _png(width: int = 1, height: int = 1, extra: bytes = b"", *, depth: int = 8, color: int = 0,
         compression: int = 0, filtering: int = 0, interlace: int = 0, pixel: bytes = b"\x80") -> bytes:
    header = struct.pack(">IIBBBBB", width, height, depth, color, compression, filtering, interlace)
    return (
        b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + extra
        + _png_chunk(b"IDAT", zlib.compress(b"\x00" + pixel)) + _png_chunk(b"IEND", b"")
    )


def _gif(width: int = 1, height: int = 1, frames: int = 1, *, left: int = 0, extensions: bytes = b"") -> bytes:
    screen = struct.pack("<HHBBB", width, height, 0x80, 0, 0)
    palette = b"\x00\x00\x00\xff\xff\xff"
    frame = b"," + struct.pack("<HHHHB", left, 0, 1, 1, 0) + b"\x02\x02\x44\x01\x00"
    return b"GIF89a" + screen + palette + extensions + frame * frames + b";"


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


def _vp8l(width: int = 1, height: int = 1, *, version: int = 0) -> bytes:
    # A solid black lossless pixel with five single-symbol prefix codes.
    bits = [(0, 3)]
    for symbol in (0, 0, 0, 255, 0):
        bits.extend(((1, 1), (0, 1), (int(symbol > 1), 1), (symbol, 8 if symbol > 1 else 1)))
    offset = 0
    stream = 0
    for value, length in bits:
        stream |= value << offset
        offset += length
    dimension_bits = version << 29 | (height - 1) << 14 | (width - 1)
    return _riff_chunk(b"VP8L", b"/" + struct.pack("<I", dimension_bits) + stream.to_bytes((offset + 7) // 8, "little"))


def _vp8(width: int = 1, height: int = 1, *, tag: int = 0x30) -> bytes:
    # A VP8 key-frame header and one opaque partition byte for framing tests.
    return _riff_chunk(b"VP8 ", tag.to_bytes(3, "little") + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00")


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


def _pdf(eol: bytes = b"\n", *, prefix: bytes = b"") -> bytes:
    data = prefix + eol.join((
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


def _jpeg_scan_with_restart() -> bytes:
    # Two grayscale MCUs. A length-eight DC code aligns an all-ones amplitude
    # on a byte boundary, and the DRI segment puts a restart between the MCUs.
    quantization = _jpeg_segment(0xdb, b"\x00" + b"\x01" * 64)
    frame = _jpeg_segment(0xc0, struct.pack(">BHHBBBB", 8, 1, 16, 1, 1, 0x11, 0))
    dc_tree = b"\x00" + b"\x00" * 7 + b"\x01" + b"\x00" * 8 + b"\x08"
    ac_tree = b"\x10\x01" + b"\x00" * 16
    huffman = _jpeg_segment(0xc4, dc_tree + ac_tree)
    interval = _jpeg_segment(0xdd, b"\x00\x01")
    scan = _jpeg_segment(0xda, b"\x01\x01\x00\x00\x3f\x00")
    mcu = b"\x00\xff\x00\x7f"
    return b"\xff\xd8" + quantization + frame + huffman + interval + scan + mcu + b"\xff\xd0" + mcu + b"\xff\xff\xd9"


_GIF_LOOP = b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
_GIF_GRAPHIC_CONTROL = b"!\xf9\x04\x00\x0a\x00\x00\x00"
_GIF_COMMENT = b"!\xfe\x05inert\x00"


def test_real_shaped_animated_gif_with_extensions() -> None:
    extensions = _GIF_LOOP + _GIF_COMMENT
    still = _gif(frames=1)
    frame = still[19:-1]
    animation = still[:19] + extensions + (_GIF_GRAPHIC_CONTROL + frame) * 2 + b";"
    assert classify("loop.gif", animation) == ("loop.gif", "image/gif")


@pytest.mark.parametrize("extensions", [
    b"!\x90\x00",                          # Unknown extension label
    b"!\xff\x0aNETSCAPE2.\x03\x01\x00\x00\x00",  # Framed sub-blocks, wrong app header size
    _GIF_LOOP[:-1],                        # Sub-block terminator missing
    _GIF_GRAPHIC_CONTROL.replace(b"\x04", b"\x03"),
    _GIF_GRAPHIC_CONTROL[:-1] + b"\x01",    # Graphics control must close with zero
    _GIF_COMMENT[:-1],
    b"!",
])
def test_gif_rejects_malformed_extension_records(extensions: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify("loop.gif", _gif(extensions=extensions))


def test_gif_requires_a_final_trailer() -> None:
    assert classify("pixel.gif", _gif()).media_type == "image/gif"
    for data in (_gif()[:-1], _gif() + b"\x00", _gif()[:-1] + b"!", _gif()[:-1] + b"\x00"):
        with pytest.raises(AttachmentTypeRefused):
            classify("pixel.gif", data)


def test_jpeg_accepts_stuffed_bytes_restart_markers_and_fill() -> None:
    assert classify("scan.jpeg", _jpeg_scan_with_restart()) == ("scan.jpeg", "image/jpeg")


@pytest.mark.parametrize("data", [
    _jpeg_scan_with_restart().replace(b"\xff\x00", b"\xff\x05", 1),
    _jpeg()[:-3] + b"\xff\xd9",   # Empty scan
    _jpeg()[:-2] + _jpeg_segment(0xc0, struct.pack(">BHHBBBB", 8, 1, 1, 1, 1, 0x11, 0)) + b"\xff\xd9",
    _jpeg().replace(_jpeg_segment(0xc0, struct.pack(">BHHBBBB", 8, 1, 1, 1, 1, 0x11, 0)),
                    _jpeg_segment(0xc0, b"\x08\x00\x01\x00\x01")),
    _jpeg().replace(b"\x08\x00\x01\x00\x01\x01\x01\x11\x00", b"\x0c\x00\x01\x00\x01\x01\x01\x11\x00"),
    _jpeg().replace(_jpeg_segment(0xc0, struct.pack(">BHHBBBB", 8, 1, 1, 1, 1, 0x11, 0)),
                    _jpeg_segment(0xc0, struct.pack(">BHHB", 8, 1, 1, 2) + b"\x01\x11\x00\x02\x11\x00")),
    _jpeg().replace(b"\x08\x00\x01\x00\x01\x01\x01\x11\x00", b"\x08\x00\x01\x00\x01\x01\x01\x00\x00"),
    _jpeg().replace(b"\x08\x00\x01\x00\x01\x01\x01\x11\x00", b"\x08\x00\x01\x00\x01\x01\x01\x11\x04"),
    _jpeg().replace(_jpeg_segment(0xc0, struct.pack(">BHHBBBB", 8, 1, 1, 1, 1, 0x11, 0)),
                    _jpeg_segment(0xc0, struct.pack(">BHHB", 8, 1, 1, 3) + b"\x01\x11\x00" * 3)),
    _jpeg().replace(b"\x01\x01\x00\x00\x3f\x00", b"\x01\x02\x00\x00\x3f\x00"),  # SOS component absent from SOF
    _jpeg().replace(_jpeg_segment(0xda, b"\x01\x01\x00\x00\x3f\x00"),
                    _jpeg_segment(0xda, b"\x02\x01\x00\x01\x00\x00\x3f\x00")),  # Same component twice
    _jpeg().replace(_jpeg_segment(0xda, b"\x01\x01\x00\x00\x3f\x00"), _jpeg_segment(0xda, b"\x01")),
])
def test_jpeg_rejects_inconsistent_frame_and_scan_headers(data: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify("scan.jpeg", data)


_PNG_PALETTE = _png_chunk(b"PLTE", b"\x00\x00\x00\xff\xff\xff")


@pytest.mark.parametrize("data", [
    _png(depth=1, pixel=b"\x80"),
    _png(depth=8, color=2, pixel=b"\x00\x10\x20"),
    _png(depth=8, color=3, extra=_PNG_PALETTE, pixel=b"\x01"),
    _png(depth=8, color=4, pixel=b"\x00\xff"),
    _png(depth=8, color=6, pixel=b"\x00\x10\x20\xff"),
    _png(interlace=1),
    _png(extra=_png_chunk(b"tEXt", b"Name\x00Sample") + _png_chunk(b"aBCD", b"")),
])
def test_png_accepts_supported_headers_palette_and_ancillary_chunks(data: bytes) -> None:
    assert classify("pixel.png", data) == ("pixel.png", "image/png")


@pytest.mark.parametrize("data", [
    _png(depth=3),
    _png(depth=4, color=2),
    _png(depth=16, color=3, extra=_PNG_PALETTE),
    _png(depth=2, color=4),
    _png(depth=1, color=6),
    _png(color=5),
    _png(compression=1),
    _png(filtering=1),
    _png(interlace=2),
    _png(extra=_png_chunk(b"aExt", b"")),     # Lowercase reserved third character
    _png(extra=_png_chunk(b"1BCD", b"")),
    _png(extra=_png_chunk(b"ABCD", b"")),     # Unknown critical chunk
    _png(color=3),                           # Indexed color must have a palette
    _png(extra=_PNG_PALETTE),                # Grayscale must not have a palette
    _png(color=3, extra=_png_chunk(b"PLTE", b"\x00")),
    _png(color=3, depth=1, extra=_png_chunk(b"PLTE", b"\xde\x80\x00" * 3)),
    _png(color=3, extra=_PNG_PALETTE * 2),
])
def test_png_rejects_unsupported_headers_and_chunk_layouts(data: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify("pixel.png", data)


def _vp8x(flags: int = 0, *, width: int = 1, height: int = 1, reserved: bytes = b"\x00\x00\x00") -> bytes:
    dimensions = (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return _riff_chunk(b"VP8X", bytes((flags,)) + reserved + dimensions)


def _webp_frame(picture: bytes, *, flags: int = 0) -> bytes:
    return _riff_chunk(b"ANMF", b"\x00" * 12 + b"\x64\x00\x00" + bytes((flags,)) + picture)


_WEBP_ALPHA = _riff_chunk(b"ALPH", b"\x00\xff")
_WEBP_ANIM = _riff_chunk(b"ANIM", b"\x00" * 6)
_WEBP_FRAME = _webp_frame(_vp8l())
_WEBP_EXIF = _riff_chunk(b"EXIF", b"inert")


@pytest.mark.parametrize("data", [
    _webp(_vp8x(0x08), _vp8l(), _WEBP_EXIF),                     # Zero padding on an odd chunk
    _webp(_vp8x(0x10), _WEBP_ALPHA, _vp8()),                     # Lossy picture with alpha
    _webp(_vp8x(2), _WEBP_ANIM, _WEBP_FRAME),
    _webp(_vp8x(2), _WEBP_ANIM, _webp_frame(_vp8l(), flags=3)),  # Defined frame flags
])
def test_webp_accepts_supported_padding_alpha_and_animation_records(data: bytes) -> None:
    assert classify("pixel.webp", data) == ("pixel.webp", "image/webp")


@pytest.mark.parametrize("data", [
    _webp(_vp8x(0x08), _vp8l(), _WEBP_EXIF[:-1] + b"\x01"),
    _webp(_vp8x(), _vp8l(), b"extra"),
    _webp(_vp8l(version=1)),
    _webp(_vp8(tag=0x31)),                 # Interframe tag
    _webp(_vp8(tag=0x38)),                 # Unsupported tag version
    _webp(_vp8(tag=0x20)),                 # Hidden frame
    _webp(_vp8(tag=0x50)),                 # Partition beyond record boundary
    _webp(_vp8x(0x10), _vp8(), _WEBP_ALPHA),
    _webp(_vp8x(0x10), _WEBP_ALPHA, _WEBP_ALPHA, _vp8()),
    _webp(_vp8x(0x10), _WEBP_ALPHA, _vp8l()),
    _webp(_vp8l(), _vp8l()),
    _webp(_vp8x(), _vp8l(), _vp8l()),
    _webp(_vp8x(), _vp8l(), _WEBP_FRAME),   # ANMF without the animation flag
    _webp(_vp8x(width=2), _vp8l()),        # Picture disagrees with canvas
    _webp(_vp8x(2), _WEBP_ANIM, _webp_frame(_vp8l(2, 1))),
    _webp(_vp8x(2), _WEBP_FRAME),          # Missing ANIM
    _webp(_vp8x(2), _WEBP_ANIM, _WEBP_ANIM, _WEBP_FRAME),
    _webp(_vp8x(2), _riff_chunk(b"ANIM", b"\x00" * 5), _WEBP_FRAME),
    _webp(_vp8x(2), _WEBP_ANIM, _webp_frame(_vp8l(), flags=4)),
    _webp(_vp8x(1), _vp8l()),
    _webp(_vp8x(0x40), _vp8l()),
    _webp(_vp8x(reserved=b"\x01\x00\x00"), _vp8l()),
])
def test_webp_rejects_inconsistent_riff_headers_and_records(data: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify("pixel.webp", data)


@pytest.mark.parametrize(("filename", "data", "mime"), [
    ("terminal.log", b"\x1b[32mcomplete\x1b[0m\f", "text/plain"),
    ("licence.txt", b"Page one\fPage two", "text/plain"),
    ("licence.md", b"<div>Read me</div>\f<p>Second paragraph.</p>", "text/markdown"),
    ("table.csv", b"a,b\n1,2\f", "text/csv"),
    ("change.patch", b"--- old\f\n+++ new\n", "text/x-diff"),
    ("record.json", b'{"text":"line\\f","text":"other"}', "application/json"),
    ("motion.jpeg", _jpeg() + b"ordinary appended phone metadata", "image/jpeg"),
    ("offset.pdf", b" " * 1023 + _pdf(), "application/pdf"),
    ("offset.pdf", b" " * 20 + _pdf_xref_stream(), "application/pdf"),
    ("offset.pdf", _pdf(prefix=b"Generated prefix\n"), "application/pdf"),
    ("comment.md", b"<!--><!---># Header", "text/markdown"),
])
def test_reviewed_compatibility_cases(filename: str, data: bytes, mime: str) -> None:
    result = classify(filename, data)
    assert (result.filename, result.media_type) == (filename, mime)


@pytest.mark.parametrize(("filename", "data"), [
    ("escape.txt", b"a\x1b"),
    ("escape.md", b"a\x1b"),
    ("escape.log", b"a\x1c"),
    ("escape.json", b"\x1b{}"),
    ("raw-separator.json", b'{"a":"x\f"}'),
    ("empty.txt", b"\xef\xbb\xbf"),
    ("empty.json", b"\xef\xbb\xbf"),
    ("too-late.pdf", b" " * 1024 + _pdf()),
    ("markup.md", b"<!--><html><title>Inert sample</title></html>"),
    ("markup.md", b"<!---><svg></svg>"),
    ("markup.md", b'<!DOCTYPE root SYSTEM "ordinary"><svg></svg>'),
])
def test_reviewed_refusal_cases(filename: str, data: bytes) -> None:
    with pytest.raises(AttachmentTypeRefused):
        classify(filename, data)


def test_raw_name_ceiling_applies_before_normalizing(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_board import attachment_types

    def unexpected_normalization(form: str, filename: str) -> str:
        pytest.fail("oversized raw filename reached Unicode normalization")

    monkeypatch.setattr(attachment_types, "normalize", unexpected_normalization)
    with pytest.raises(AttachmentTypeRefused):
        attachment_types.normalize_filename("x" * 477 + ".txt")
