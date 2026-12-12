"""Classify bounded attachment bytes without opening files or decoding images."""

from collections.abc import Callable, Iterator
import json
import re
import struct
from typing import NamedTuple
from unicodedata import category, normalize
import zlib

from .errors import AttachmentTooLarge, AttachmentTypeRefused

MAX_ATTACHMENT_BYTES = 10_000_000
_MAX_FILENAME_BYTES = 120
_MAX_RAW_FILENAME_CHARS = 480
_MAX_IMAGE_PIXELS = 16_000_000
_MAX_ANIMATION_FRAMES = 60
_MAX_ANIMATION_PIXELS = 64_000_000
_MAX_JSON_DEPTH = 64
_MAX_JSON_TOKENS = 100_000
_CREDENTIAL_STEMS = frozenset({"credential", "credentials", "secret", "secrets", "id_dsa", "id_rsa", "id_ecdsa", "id_ed25519"})
_KEY_SUFFIXES = frozenset({"key", "pem", "p12", "pfx"})
_TEXT_TYPES = {
    "md": "text/markdown", "txt": "text/plain", "log": "text/plain",
    "json": "application/json", "csv": "text/csv", "patch": "text/x-diff", "diff": "text/x-diff",
}
_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f\x7f-\x9f]")
_SPACE = re.compile(r"\s*")
_DOCTYPE = re.compile(r"<!doctype\s+([^/\s>]+)", re.ASCII | re.IGNORECASE)
_MARKUP = re.compile(
    r"<(?:html|head|body|title|meta|link|base|script|iframe|style|(?:[\w.-]+:)?svg)(?=[\s/>])",
    re.ASCII | re.IGNORECASE,
)
_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_JSON_ATOM = re.compile(r'[^ \t\r\n{}\[\],:"]+')
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_CHUNK_NAME = re.compile(rb"[A-Za-z]{2}[A-Z][A-Za-z]")
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_GIF_MAGICS = (b"GIF87a", b"GIF89a")
_WEBP_PICTURE = (b"VP8 ", b"VP8L")
_PDF_HEADER_SEARCH_BYTES = 1024
_PDF_WHITESPACE = b"\0\t\n\f\r "
_PDF_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)")
_PDF_FOOTER = re.compile(rb"startxref[ \t]*(?:\r\n?|\n)[ \t]*([0-9]{1,10})[ \t]*(?:\r\n?|\n)%%EOF")
_PDF_OBJECT = re.compile(rb"[0-9]{1,10}\s+[0-9]{1,5}\s+obj(?=[\0\t\n\f\r <])")
_PDF_XREF_TYPE = re.compile(rb"/Type[\0\t\n\f\r ]*/XRef(?=[\0\t\n\f\r /<>])")
_PDF_TRAILER = re.compile(rb"(?:\r|\n)trailer[\0\t\n\f\r ]*<<")
_PDF_STREAM = re.compile(rb">>[\0\t\n\f\r ]*stream(?:\r\n|\n)")
_PDF_STREAM_END = re.compile(rb"(?:\r|\n)endstream[\0\t\n\f\r ]+endobj(?=[\0\t\n\f\r ])")


class AttachmentType(NamedTuple):
    """The normalized display name and canonical media type of admitted bytes."""

    filename: str
    media_type: str


def normalize_filename(filename: str) -> str:
    """Normalize an attachment basename and enforce the preflight naming rules."""
    if len(filename) > _MAX_RAW_FILENAME_CHARS:
        raise AttachmentTypeRefused("Invalid attachment basename length")
    name = normalize("NFC", filename)
    folded = name.casefold()
    stem, separator, suffix = folded.rpartition(".")
    if (not name or name.startswith(".") or "/" in name or "\\" in name
            or any(category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in name)):
        raise AttachmentTypeRefused("Unsafe attachment basename")
    if folded.partition(".")[0] in _CREDENTIAL_STEMS or suffix in _KEY_SUFFIXES:
        raise AttachmentTypeRefused("Credential-like attachment basename")
    if len(name.encode()) > _MAX_FILENAME_BYTES or (separator and not stem.strip()):
        raise AttachmentTypeRefused("Invalid attachment basename length")
    return name


def _after_space(pattern: re.Pattern[str], text: str, offset: int) -> int:
    match = pattern.match(text, offset)
    return match.end() if match else offset


def _markup(text: str, offset: int) -> bool:
    # This is a best-effort document hint. Preview still serves inert text/plain with nosniff.
    while True:
        if text.startswith("<!-->", offset):
            end = offset + len("<!-->")
        elif text.startswith("<!--->", offset):
            end = offset + len("<!--->")
        elif text.startswith(("<!--", "<?xml"), offset):
            closing = "-->" if text.startswith("<!--", offset) else "?>"
            close_at = text.find(closing, offset + 4)
            if close_at == -1:
                return False
            end = close_at + len(closing)
        elif doctype := _DOCTYPE.match(text, offset):
            if doctype[1].lower() in {"html", "svg"}:
                return True
            close_at = text.find(">", doctype.end())
            if close_at == -1:
                return False
            end = close_at + 1
        else:
            return _MARKUP.match(text, offset) is not None
        offset = _after_space(_SPACE, text, end)


def _text(data: bytes, suffix: str) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AttachmentTypeRefused() from None
    offset = _after_space(_SPACE, text, 0)
    if (not text or _TEXT_CONTROL.search(text) or (suffix != "log" and "\x1b" in text)
            or _markup(text, offset) or text.startswith(("%PDF-", "GIF87a", "GIF89a"), offset)
            or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
        raise AttachmentTypeRefused()
    return text


def _invalid_constant(_value: str) -> None:
    raise AttachmentTypeRefused()


def _json(text: str) -> None:
    offset = depth = tokens = 0
    decoder = json.JSONDecoder(parse_int=str, parse_float=str, parse_constant=_invalid_constant)
    try:
        while (offset := _after_space(_JSON_SPACE, text, offset)) < len(text):
            tokens += 1
            if tokens > _MAX_JSON_TOKENS:
                raise AttachmentTypeRefused()
            char = text[offset]
            if char == '"':
                _, offset = decoder.raw_decode(text, offset)
            elif char in "[]{},:":
                depth += (char in "[{") - (char in "]}")
                if not 0 <= depth <= _MAX_JSON_DEPTH:
                    raise AttachmentTypeRefused()
                offset += 1
            else:
                atom = _JSON_ATOM.match(text, offset)
                if atom is None:
                    raise AttachmentTypeRefused()
                offset = atom.end()
        # Bounds are checked before constructing objects. Numeric magnitude is immaterial to admission.
        decoder.decode(text)
    except (ValueError, RecursionError):
        raise AttachmentTypeRefused() from None


def _pixels(width: int, height: int) -> int:
    if width < 1 or height < 1:
        raise AttachmentTypeRefused()
    area = width * height
    if area > _MAX_IMAGE_PIXELS:
        raise AttachmentTooLarge()
    return area


def _animation(frames: int, canvas_pixels: int) -> None:
    if frames > _MAX_ANIMATION_FRAMES or frames * canvas_pixels > _MAX_ANIMATION_PIXELS:
        raise AttachmentTooLarge()


def _png(data: bytes) -> None:
    if not data.startswith(_PNG_MAGIC) or len(data) < 33 or data[8:16] != b"\0\0\0\rIHDR":
        raise AttachmentTypeRefused()
    width, height, depth, color, compression, filters, interlace = struct.unpack_from(">IIBBBBB", data, 16)
    if depth not in _PNG_DEPTHS.get(color, ()) or compression or filters or interlace > 1:
        raise AttachmentTypeRefused()
    _pixels(width, height)
    view = memoryview(data)
    offset = 8
    palette = image_started = has_data = image_ended = False
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + length
        if end + 4 > len(data) or not _PNG_CHUNK_NAME.fullmatch(kind):
            raise AttachmentTypeRefused()
        if zlib.crc32(view[offset + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise AttachmentTypeRefused()
        if kind == b"IEND" and not length and has_data and end + 4 == len(data):
            return
        if kind == b"IDAT":
            if image_ended or (color == 3 and not palette):
                raise AttachmentTypeRefused()
            image_started = True
            has_data |= length > 0
        elif kind == b"PLTE":
            if palette or image_started or color in {0, 4} or not (0 < length <= 768 and length % 3 == 0):
                raise AttachmentTypeRefused()
            if color == 3 and length // 3 > 1 << depth:
                raise AttachmentTypeRefused()
            palette = True
        elif offset != 8 and (kind[:1].isupper() or kind in {b"acTL", b"fcTL", b"fdAT"}):
            raise AttachmentTypeRefused()
        if image_started and kind != b"IDAT":
            image_ended = True
        offset = end + 4
    raise AttachmentTypeRefused()


def _gif_subblocks(data: bytes, offset: int) -> int:
    while offset < len(data):
        length = data[offset]
        offset += 1
        if not length:
            return offset
        offset += length
    raise AttachmentTypeRefused()


def _gif_extension(data: bytes, offset: int) -> int:
    if offset + 2 > len(data):
        raise AttachmentTypeRefused()
    label, length = data[offset:offset + 2]
    if label == 0xf9:
        if length != 4 or data[offset + 6:offset + 7] != b"\0":
            raise AttachmentTypeRefused()
        return offset + 7
    if label == 0xfe or (label == 0xff and length == 11):
        return _gif_subblocks(data, offset + 1)
    raise AttachmentTypeRefused()


def _gif(data: bytes) -> None:
    if not data.startswith(_GIF_MAGICS) or len(data) < 13:
        raise AttachmentTypeRefused()
    canvas_width, canvas_height, flags = struct.unpack_from("<HHB", data, 6)
    canvas_pixels = _pixels(canvas_width, canvas_height)
    global_palette = bool(flags & 0x80)
    offset = 13 + (3 * (2 << (flags & 7)) if global_palette else 0)
    frames = 0
    while offset < len(data):
        kind = data[offset]
        offset += 1
        if kind == 0x3b and frames and offset == len(data):
            return
        if kind == 0x21:
            offset = _gif_extension(data, offset)
            continue
        if kind != 0x2c or offset + 9 > len(data):
            raise AttachmentTypeRefused()
        x, y, width, height, flags = struct.unpack_from("<HHHHB", data, offset)
        _pixels(width, height)
        frames += 1
        _animation(frames, canvas_pixels)
        if x + width > canvas_width or y + height > canvas_height:
            raise AttachmentTypeRefused()
        local_palette = bool(flags & 0x80)
        if not (global_palette or local_palette):
            raise AttachmentTypeRefused()
        offset += 9 + (3 * (2 << (flags & 7)) if local_palette else 0)
        if offset + 1 >= len(data) or not 2 <= data[offset] <= 8 or not data[offset + 1]:
            raise AttachmentTypeRefused()
        offset = _gif_subblocks(data, offset + 1)
    raise AttachmentTypeRefused()


def _jpeg_marker(data: bytes, offset: int) -> tuple[int, int]:
    if data[offset:offset + 1] != b"\xff":
        raise AttachmentTypeRefused()
    while offset < len(data) and data[offset] == 0xff:
        offset += 1
    if offset == len(data):
        raise AttachmentTypeRefused()
    return data[offset], offset + 1


def _jpeg_scan_end(data: bytes, offset: int) -> int:
    while (start := data.find(b"\xff", offset)) != -1:
        marker, offset = _jpeg_marker(data, start)
        if marker and not 0xd0 <= marker <= 0xd7:
            return start
    raise AttachmentTypeRefused()


def _jpeg_frame(data: bytes, start: int, end: int) -> set[int]:
    if end - start < 6:
        raise AttachmentTypeRefused()
    precision, height, width, count = struct.unpack_from(">BHHB", data, start)
    if precision != 8 or count not in {1, 3, 4} or end - start != 6 + 3 * count:
        raise AttachmentTypeRefused()
    _pixels(width, height)
    components = set()
    for offset in range(start + 6, end, 3):
        component, sampling, table = data[offset:offset + 3]
        if component in components or not (1 <= sampling >> 4 <= 4 and 1 <= sampling & 0x0f <= 4) or table > 3:
            raise AttachmentTypeRefused()
        components.add(component)
    return components


def _jpeg(data: bytes) -> None:
    if not data.startswith(b"\xff\xd8"):
        raise AttachmentTypeRefused()
    offset = 2
    components: set[int] = set()
    scanned = False
    while offset < len(data):
        marker, start = _jpeg_marker(data, offset)
        if marker == 0xd9 and scanned:
            return
        if marker < 0xc0 or 0xd0 <= marker <= 0xd9 or marker in {0xdc, 0xde, 0xdf} or start + 2 > len(data):
            raise AttachmentTypeRefused()
        length = struct.unpack_from(">H", data, start)[0]
        end = start + length
        if length < 2 or end > len(data):
            raise AttachmentTypeRefused()
        if marker < 0xd0 and marker not in {0xc4, 0xcc}:
            if components or marker not in {0xc0, 0xc1, 0xc2}:
                raise AttachmentTypeRefused()
            components = _jpeg_frame(data, start + 2, end)
        if marker == 0xda:
            if length < 6:
                raise AttachmentTypeRefused()
            count = data[start + 2]
            scanned_components = set(data[start + 3:start + 3 + count * 2:2])
            if not count or length != 6 + 2 * count or len(scanned_components) != count or not scanned_components <= components:
                raise AttachmentTypeRefused()
            offset = _jpeg_scan_end(data, end)
            if offset == end:
                raise AttachmentTypeRefused()
            scanned = True
        else:
            offset = end
    raise AttachmentTypeRefused()


_RiffChunk = tuple[bytes, int, int]


def _riff_chunks(data: bytes, offset: int, limit: int) -> Iterator[_RiffChunk]:
    while offset + 8 <= limit:
        kind, length = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + length
        offset = end + (length & 1)
        if offset > limit or ((length & 1) and data[end]):
            raise AttachmentTypeRefused()
        yield kind, start, end
    if offset != limit:
        raise AttachmentTypeRefused()


def _webp_dimensions(data: bytes, kind: bytes, start: int, end: int) -> tuple[int, int]:
    if kind == b"VP8L":
        if end - start < 6 or data[start] != 0x2f:
            raise AttachmentTypeRefused()
        flags = struct.unpack_from("<I", data, start + 1)[0]
        if flags >> 29:
            raise AttachmentTypeRefused()
        return 1 + (flags & 0x3fff), 1 + ((flags >> 14) & 0x3fff)
    if end - start < 11 or data[start + 3:start + 6] != b"\x9d\x01\x2a":
        raise AttachmentTypeRefused()
    tag = int.from_bytes(data[start:start + 3], "little")
    if tag & 1 or ((tag >> 1) & 7) > 3 or not tag & 0x10 or not 0 < tag >> 5 <= end - start - 10:
        raise AttachmentTypeRefused()
    width, height = struct.unpack_from("<HH", data, start + 6)
    return width & 0x3fff, height & 0x3fff


def _webp_picture(data: bytes, chunks: Iterator[_RiffChunk], dimensions: tuple[int, int]) -> None:
    image = alpha = False
    for kind, start, end in chunks:
        if kind in _WEBP_PICTURE:
            if image or (alpha and kind != b"VP8 ") or _webp_dimensions(data, kind, start, end) != dimensions:
                raise AttachmentTypeRefused()
            image = True
        elif kind == b"ALPH":
            if image or alpha or end - start < 2:
                raise AttachmentTypeRefused()
            alpha = True
        elif kind in {b"VP8X", b"ANIM", b"ANMF"}:
            raise AttachmentTypeRefused()
    if not image:
        raise AttachmentTypeRefused()


def _u24(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 3], "little")


def _webp_animation(data: bytes, chunks: Iterator[_RiffChunk], width: int, height: int, canvas_pixels: int) -> None:
    settings = False
    frames = 0
    for kind, start, end in chunks:
        if kind == b"ANIM":
            if settings or end - start != 6:
                raise AttachmentTypeRefused()
            settings = True
        elif kind == b"ANMF":
            if not settings or end - start < 16 or data[start + 15] & 0xfc:
                raise AttachmentTypeRefused()
            x, y = 2 * _u24(data, start), 2 * _u24(data, start + 3)
            frame_width, frame_height = 1 + _u24(data, start + 6), 1 + _u24(data, start + 9)
            _pixels(frame_width, frame_height)
            frames += 1
            _animation(frames, canvas_pixels)
            if x + frame_width > width or y + frame_height > height:
                raise AttachmentTypeRefused()
            _webp_picture(data, _riff_chunks(data, start + 16, end), (frame_width, frame_height))
        elif kind in (*_WEBP_PICTURE, b"ALPH", b"VP8X"):
            raise AttachmentTypeRefused()
    if not frames:
        raise AttachmentTypeRefused()


def _webp(data: bytes) -> None:
    if not data.startswith(b"RIFF") or data[8:12] != b"WEBP" or int.from_bytes(data[4:8], "little") != len(data) - 8:
        raise AttachmentTypeRefused()
    chunks = _riff_chunks(data, 12, len(data))
    first = next(chunks, None)
    if first is None:
        raise AttachmentTypeRefused()
    kind, start, end = first
    if kind in _WEBP_PICTURE:
        _pixels(*_webp_dimensions(data, kind, start, end))
        if next(chunks, None) is not None:
            raise AttachmentTypeRefused()
        return
    if kind != b"VP8X" or end - start != 10 or data[start] & 0xc1 or data[start + 1:start + 4] != b"\0\0\0":
        raise AttachmentTypeRefused()
    width, height = 1 + _u24(data, start + 4), 1 + _u24(data, start + 7)
    canvas_pixels = _pixels(width, height)
    if data[start] & 2:
        _webp_animation(data, chunks, width, height, canvas_pixels)
    else:
        _webp_picture(data, chunks, (width, height))


def _pdf_xref(data: bytes, offset: int, footer: int) -> bool:
    if data.startswith(b"xref", offset) and data[offset + 4] in _PDF_WHITESPACE:
        return _PDF_TRAILER.search(data, offset + 4, footer) is not None
    cross_reference = _PDF_OBJECT.match(data, offset, footer)
    if cross_reference is None:
        return False
    stream = _PDF_STREAM.search(data, cross_reference.end(), footer)
    return bool(
        stream and _PDF_XREF_TYPE.search(data, cross_reference.end(), stream.start())
        and _PDF_STREAM_END.search(data, stream.end(), footer)
    )


def _pdf(data: bytes) -> None:
    # Include enough bytes to complete a header that starts on the last allowed byte.
    header = _PDF_HEADER.search(data, 0, _PDF_HEADER_SEARCH_BYTES + 8)
    if header is None or header.start() >= _PDF_HEADER_SEARCH_BYTES:
        raise AttachmentTypeRefused()
    end = len(data.rstrip(_PDF_WHITESPACE))
    footer = data.rfind(b"startxref", header.end(), end)
    if footer == -1 or data[footer - 1] not in b"\r\n":
        raise AttachmentTypeRefused()
    match = _PDF_FOOTER.fullmatch(data, footer, end)
    if match is None:
        raise AttachmentTypeRefused()
    offset = int(match[1])
    # Leading bytes can have been prepended after the cross-reference offsets were written.
    offsets = (offset, offset + header.start()) if header.start() else (offset,)
    if any(header.end() <= position < footer and _pdf_xref(data, position, footer) for position in offsets):
        return
    raise AttachmentTypeRefused()


_FORMATS: dict[str, tuple[str, Callable[[bytes], None]]] = {
    "png": ("image/png", _png), "gif": ("image/gif", _gif),
    "jpg": ("image/jpeg", _jpeg), "jpeg": ("image/jpeg", _jpeg),
    "webp": ("image/webp", _webp), "pdf": ("application/pdf", _pdf),
}


def classify(filename: str, content: bytes) -> AttachmentType:
    """Return the normalized basename and canonical MIME for an accepted attachment."""
    name = normalize_filename(filename)
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise AttachmentTooLarge()
    if not content:
        raise AttachmentTypeRefused()
    _, separator, suffix = name.lower().rpartition(".")
    if not separator:
        raise AttachmentTypeRefused("Unsupported attachment suffix")
    if file_format := _FORMATS.get(suffix):
        mime, verify = file_format
        verify(content)
        return AttachmentType(name, mime)
    if text_mime := _TEXT_TYPES.get(suffix):
        text = _text(content, suffix)
        if suffix == "json":
            _json(text)
        return AttachmentType(name, text_mime)
    raise AttachmentTypeRefused("Unsupported attachment suffix")
