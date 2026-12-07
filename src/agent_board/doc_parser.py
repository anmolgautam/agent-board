"""Pure document projections with separate display and historical comment identities."""

from collections.abc import Iterator
from dataclasses import dataclass
from json import JSONEncoder
from json.encoder import encode_basestring
from typing import Literal, TypedDict
import re

from . import render


@dataclass(frozen=True, slots=True)
class LegacyBlock:
    """A D1 key, unsubstituted quote source and inclusive one-based logical line range."""

    key: str
    text: str
    start: int
    end: int


def legacy_blocks(body: str) -> Iterator[LegacyBlock]:
    """Walk stored Markdown using the frozen D1 comment boundaries from dd1cb80."""
    lines = body.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = paragraph = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if render._FENCE.match(line):
            while i < len(lines) and not render._FENCE_CLOSE.match(lines[i]):
                i += 1
            i += 1
        elif heading := render._DOC_HEADING.match(line):
            yield LegacyBlock(line, line, i, i)
            title = heading[2].strip()
            if not re.fullmatch(r"p[0-9]+", title):
                yield LegacyBlock(title, line, i, i)
        elif not render._doc_block_start(line):
            if i < len(lines) and "|" in line and "-" in lines[i]:
                fields = render._table_cells(line)
                delimiter = render._table_cells(lines[i], require_pipe=False)
                if fields and delimiter and len(fields) == len(delimiter) and all(map(render._DOC_DELIMITER.fullmatch, delimiter)):
                    i += 1
                    stop = min(len(lines), i + render._DOC_ROWS)
                    while i < stop and not render._doc_block_start(lines[i]) and render._table_cells(lines[i]):
                        i += 1
                    continue
            start = i - 1
            while i < len(lines) and not render._doc_block_start(lines[i]):
                i += 1
            paragraph += 1
            yield LegacyBlock(f"p{paragraph}", "\n".join(lines[start:i]), start + 1, i)


DOC_SOURCE_BYTES = 256 * 1024
DOC_BODY_BYTES = 4 * 1024 * 1024
DOC_BLOCK_BYTES = 256 * 1024
DOC_TABLE_COLUMNS = 32
DOC_TABLE_ROWS = 200
DOC_LIST_DEPTH = 8
DOC_LIST_ITEMS = 2_000
DOC_INLINE_RUNS = 4_000
_LABEL_LENGTH = 200

type Kind = Literal["heading", "paragraph", "quote", "code", "list", "table"]
type TextKind = Literal["text", "bold", "italic", "code"]


class Source(TypedDict):
    """Inclusive raw LF line numbers, starting at one."""

    start: int
    end: int


class TextRun(TypedDict):
    """Inline text and its display style."""

    kind: TextKind
    text: str


class IdRun(TypedDict):
    """A candidate reference requiring scoped resolution before publication."""

    kind: Literal["id"]
    id: str


type Run = TextRun | IdRun


class _Base(TypedDict):
    anchor: str
    source: Source


class Heading(_Base):
    """A heading with a globally reserved slug."""

    kind: Literal["heading"]
    level: int
    text: str


class Prose(_Base):
    """Inline content for a paragraph or quote."""

    kind: Literal["paragraph", "quote"]
    runs: list[Run]


class ListItem(TypedDict):
    """One ordered or bulleted item at a one-based depth."""

    depth: int
    ordered: bool
    runs: list[Run]


class Listing(_Base):
    """A contiguous group of list items."""

    kind: Literal["list"]
    ordered: bool
    items: list[ListItem]


class Table(_Base):
    """A table with plain cells normalized to the header width."""

    kind: Literal["table"]
    header: list[str]
    rows: list[list[str]]


class Code(_Base):
    """The language and contents of a fenced code block."""

    kind: Literal["code"]
    lang: str
    text: str


class RawCard(_Base):
    """An oversized block with a raw range and optional heading details."""

    kind: Literal["raw_card"]
    original_kind: Kind
    level: int | None
    label: str | None


type Block = Heading | Prose | Listing | Table | Code | RawCard


@dataclass(slots=True)
class ParsedBody:
    """Display blocks and a separate map of their inclusive logical line ranges."""

    status: Literal["ready", "raw_only"]
    blocks: list[Block]
    extents: dict[str, tuple[int, int]]


_JSON = JSONEncoder(ensure_ascii=False, separators=(",", ":"))
_INLINE = re.compile(
    r"(?P<literal>\[[^\[\]\n]*\]\([^()\n]*\)|(?i:https?://|mailto:)[^\s<>]+)"
    r"|`(?P<code>[^`\n]+)`|\*\*(?P<bold>(?=\S)[^*]+)\*\*|\*(?P<italic>(?=\S)[^*]+)\*"
    r"|(?<![\w/#?=:@.-])(?P<id>(?:T|DOC-)(?P<number>[1-9][0-9]{0,18}))(?![\w/])"
)


def _price(value: object) -> int:
    return len(_JSON.encode(value).encode())


def _string_size(text: str) -> int:
    return len(encode_basestring(text).encode()) - 2


class _Overflow(Exception):
    pass


class _Budget:
    def __init__(self) -> None:
        self.size = 0
        self.runs = 0

    def charge(self, bytes_: int) -> None:
        self.size += bytes_
        if self.size > DOC_BLOCK_BYTES:
            raise _Overflow

    def append(self, target: list[Run], run: Run) -> None:
        self.runs += 1
        if self.runs > DOC_INLINE_RUNS:
            raise _Overflow
        if run["kind"] == "id":
            size = len('{"kind":"id","id":""}') + len(run["id"])
        else:
            size = len('{"kind":"","text":""}') + len(run["kind"]) + _string_size(run["text"])
        self.charge(size + bool(target))
        target.append(run)


def _inline(text: str, out: list[Run], budget: _Budget) -> None:
    end = 0
    for m in _INLINE.finditer(text):
        run: Run
        if m["literal"]:
            continue
        if m["id"]:
            if int(m["number"]) > 2**63 - 1:
                continue
            run = IdRun(kind="id", id=m["id"])
        elif m["code"]:
            run = TextRun(kind="code", text=m["code"])
        elif m["bold"]:
            run = TextRun(kind="bold", text=m["bold"])
        else:
            run = TextRun(kind="italic", text=m["italic"])
        if m.start() > end:
            budget.append(out, TextRun(kind="text", text=text[end : m.start()]))
        budget.append(out, run)
        end = m.end()
    if end < len(text):
        budget.append(out, TextRun(kind="text", text=text[end:]))


def _cells(text: str) -> Iterator[str]:
    text = text.strip()
    start = 0
    escaped = False
    for index, ch in enumerate(text):
        if ch == "|" and not escaped:
            if index:
                yield text[start:index].strip().replace(r"\|", "|")
            start = index + 1
        escaped = ch == "\\" and not escaped
    if start < len(text):
        yield text[start:].strip().replace(r"\|", "|")


def _row(text: str) -> bool:
    if "|" not in text or text.strip() == "|":
        return False
    escaped = False
    for ch in text:
        if ch == "|" and not escaped:
            return True
        escaped = ch == "\\" and not escaped
    return False


def _table(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines) or "-" not in lines[i + 1] or not _row(lines[i]):
        return False
    width = sum(1 for _ in _cells(lines[i]))
    for cell in _cells(lines[i + 1]):
        if not render._DOC_DELIMITER.fullmatch(cell):
            return False
        width -= 1
    return width == 0


def _extent(lines: list[str], i: int) -> tuple[Kind, int]:
    line = lines[i]
    j = i + 1
    n = len(lines)
    if render._FENCE.match(line):
        while j < n and not render._FENCE_CLOSE.match(lines[j]):
            j += 1
        return "code", min(j + 1, n)
    if render._DOC_HEADING.match(line):
        return "heading", j
    if line.startswith(">"):
        while j < n and lines[j].startswith(">"):
            j += 1
        return "quote", j
    if render._LIST_ITEM.match(line):
        while j < n and render._LIST_ITEM.match(lines[j]):
            j += 1
        return "list", j
    if _table(lines, i):
        j += 1
        while j < n and not render._doc_block_start(lines[j]) and _row(lines[j]):
            j += 1
        return "table", j
    while j < n and not render._doc_block_start(lines[j]):
        j += 1
    return "paragraph", j


def _fields(line: str) -> list[str]:
    fields: list[str] = []
    for field in _cells(line):
        if len(fields) == DOC_TABLE_COLUMNS:
            raise _Overflow
        fields.append(field)
    return fields


def _display(
    lines: list[str],
    i: int,
    j: int,
    kind: Kind,
    base: _Base,
    title: str,
    level: int,
    budget: _Budget,
) -> Block:
    if kind == "heading":
        heading = Heading(**base, kind="heading", text="", level=level)
        budget.charge(_price(heading) + _string_size(title))
        heading["text"] = title
        return heading
    if kind == "code":
        lang = lines[i].lstrip()[3:].strip()
        code = Code(**base, kind="code", lang="", text="")
        budget.charge(_price(code) + _string_size(lang))
        stop = j - 1 if j > i + 1 and render._FENCE_CLOSE.match(lines[j - 1]) else j
        for k in range(i + 1, stop):
            budget.charge(_string_size(lines[k]) + 2 * (k > i + 1))
        code["lang"], code["text"] = lang, "\n".join(lines[i + 1 : stop])
        return code
    if kind == "table":
        if j - i - 2 > DOC_TABLE_ROWS:
            raise _Overflow
        header = _fields(lines[i])
        width = len(header)
        table = Table(**base, kind="table", header=header, rows=[])
        budget.charge(_price(table))
        for k in range(i + 2, j):
            fields = _fields(lines[k])[:width]
            fields += [""] * (width - len(fields))
            budget.charge(_price(fields) + bool(table["rows"]))
            table["rows"].append(fields)
        return table
    if kind == "list":
        if j - i > DOC_LIST_ITEMS:
            raise _Overflow
        listing = Listing(**base, kind="list", ordered=not lines[i].lstrip().startswith("-"), items=[])
        budget.charge(_price(listing))
        indents: list[int] = []
        for k in range(i, j):
            m = render._LIST_ITEM.match(lines[k])
            if m is None:
                raise ValueError("Invalid list extent")
            indent = len(m[1].expandtabs(4))
            while indents and indents[-1] > indent:
                indents.pop()
            if not indents or indents[-1] < indent:
                indents.append(indent)
            if len(indents) > DOC_LIST_DEPTH:
                raise _Overflow
            item = ListItem(depth=len(indents), ordered=m[2] != "-", runs=[])
            budget.charge(_price(item) + bool(listing["items"]))
            _inline(m[3], item["runs"], budget)
            listing["items"].append(item)
        return listing
    prose = Prose(**base, kind=kind, runs=[])
    source = base["source"]
    budget.charge(
        len('{"anchor":"","source":{"start":,"end":},"kind":"","runs":[]}') + len(base["anchor"]) + len(str(source["start"])) + len(str(source["end"])) + len(kind)
    )
    text = "\n".join(s[1:].lstrip(" ") if kind == "quote" else s.strip() for s in lines[i:j])
    _inline(text, prose["runs"], budget)
    return prose


def parse(body: str, *, envelope_bytes: int = 0) -> ParsedBody:
    """Parse stored Markdown. Reserve extra compact-JSON route bytes with envelope_bytes.

    Only status and blocks are wire fields. Extents are logical coordinates for
    legacy mapping. The caller resolves candidate IDs in scope and prices the
    final response after that transformation.
    """
    raw_only = ParsedBody("raw_only", [], {})
    remaining = DOC_BODY_BYTES - len('{"status":"ready","blocks":[]}') - max(0, envelope_bytes)
    if remaining < 0 or len(body) > DOC_SOURCE_BYTES or len(body.encode("utf-8", "replace")) > DOC_SOURCE_BYTES:
        return raw_only
    lines: list[str] = []
    raw: list[int] = []
    normalized = body.removeprefix("\ufeff").replace("\r\n", "\n")
    for line_no, line in enumerate(normalized.split("\n"), 1):
        for part in line.split("\r"):
            lines.append(render._DOC_CONTROL.sub("\ufffd", part))
            raw.append(line_no)
    anchors = render._DocAnchors()
    out = ParsedBody("ready", [], {})
    i = counter = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        kind, j = _extent(lines, i)
        title = ""
        level = 0
        if kind == "heading":
            level = len(lines[i]) - len(lines[i].lstrip("#"))
            title = lines[i][level:].strip()
            # Bound canonical reordering of combining marks in NFKD. CGJ has
            # combining class zero and disappears in reserve's ASCII projection.
            slug_input = title
            if len(title) > 128 and not title.isascii():
                slug_input = "\u034f".join(title[k : k + 128] for k in range(0, len(title), 128))
            anchor = anchors.reserve(slug_input)
        else:
            counter += 1
            anchor = f"p{counter}"
        base = _Base(source=Source(start=raw[i], end=raw[j - 1]), anchor=anchor)
        budget = _Budget()
        try:
            block = _display(lines, i, j, kind, base, title, level, budget)
            size = budget.size
        except _Overflow:
            block = RawCard(**base, kind="raw_card", original_kind=kind, level=level or None, label=title[:_LABEL_LENGTH] if level else None)
            size = _price(block)
        remaining -= size + bool(out.blocks)
        if remaining < 0:
            return raw_only
        out.blocks.append(block)
        out.extents[anchor] = (i + 1, j)
        i = j
    return out
