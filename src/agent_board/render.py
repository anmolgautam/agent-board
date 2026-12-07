"""Safe Markdown to HTML for thread text and documents.

Supports paragraphs, ``#``-``###`` headings, ``-`` and ``1.`` lists (nested by
indentation), inline code, fenced code blocks, bold and italic. Everything is
HTML-escaped before any tag is added. Message mode emits no links or images.
Document mode also renders tables, heading anchors and visible Board links
with caller-provided paths.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from html import escape
import re
from unicodedata import normalize
from urllib.parse import unquote

from .colours import colour_mentions

MAX_INPUT_BYTES = 64 * 1024

_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(?=\S)([^*]+?)\*\*")
_ITALIC = re.compile(r"\*(?=\S)([^*]+?)\*")
_HEADING = re.compile(r"^(#{1,3})[ \t]+(.*)$")
_LIST_ITEM = re.compile(r"^([ \t]*)(-|\d+\.)[ \t]+(.*)$")
_FENCE = re.compile(r"^[ \t]*```")
_FENCE_CLOSE = re.compile(r"^[ \t]*```[ \t]*$")
_PLACEHOLDER = re.compile(r"\x00(\d+)\x00")


def _emphasis(escaped: str) -> str:
    escaped = _BOLD.sub(r"<strong>\1</strong>", escaped)
    return _ITALIC.sub(r"<em>\1</em>", escaped)


def _inline(
    text: str,
    *,
    links: Mapping[str, str] | None = None,
    output: _DocOutput | None = None,
    known: frozenset[str] = frozenset(),
) -> str:
    codes: list[str] = []

    def stash(match: re.Match[str]) -> str:
        codes.append(f"<code>{escape(match.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = _CODE_SPAN.sub(stash, text.replace("\x00", ""))
    if links and output is not None:
        text = _link_references(text, links, codes, output)
    emphasised = colour_mentions(_emphasis(escape(text)), known)
    return _PLACEHOLDER.sub(lambda m: codes[int(m.group(1))], emphasised)


def _render_list(lines: list[str], *, inline: Callable[[str], str] = _inline, max_depth: int | None = None) -> str:
    html: list[str] = []
    stack: list[tuple[int, str]] = []  # (indent, tag)

    def close_top() -> None:
        html.append(f"</li></{stack.pop()[1]}>")

    items: list[tuple[int, str, str]] = []  # (indent, tag, text)
    for line in lines:
        m = _LIST_ITEM.match(line)
        if m is None:  # indented continuation of the previous item
            indent, tag, text = items[-1]
            items[-1] = (indent, tag, f"{text}\n{line.strip()}")
            continue
        indent = len(m.group(1).expandtabs(4))
        items.append((indent, "ul" if m.group(2) == "-" else "ol", m.group(3)))
    for indent, tag, text in items:
        while stack and indent < stack[-1][0]:
            close_top()
        if stack and indent == stack[-1][0]:
            if stack[-1][1] == tag:
                html.append("</li>")
            else:
                close_top()
                html.append(f"<{tag}>")
                stack.append((indent, tag))
        elif max_depth is not None and len(stack) >= max_depth:
            html.append("</li>")
        else:
            html.append(f"<{tag}>")
            stack.append((indent, tag))
        html.append(f"<li>{inline(text)}")
    while stack:
        close_top()
    return "".join(html)


def render_markdown(text: str, *, known: frozenset[str] = frozenset()) -> str:
    """Return safe HTML for ``text``; oversize input becomes escaped plain text."""
    inline = partial(_inline, known=known)
    if len(text.encode("utf-8", "replace")) > MAX_INPUT_BYTES:
        return f"<pre>{escape(text)}</pre>"
    # Split on \n only: str.splitlines() would also break on U+2028 and similar.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif _FENCE.match(line):
            i += 1
            code: list[str] = []
            while i < len(lines) and not _FENCE_CLOSE.match(lines[i]):
                code.append(lines[i])
                i += 1
            if i >= len(lines) and code and not code[-1]:
                code.pop()  # unclosed fence: the input's final newline is not a blank line
            i += 1  # closing fence (or end of input when unclosed)
            body = "".join(f"{c}\n" for c in code)
            blocks.append(f"<pre><code>{escape(body)}</code></pre>")
        elif (h := _HEADING.match(line)) is not None:
            level = len(h.group(1))
            blocks.append(f"<h{level}>{inline(h.group(2).strip())}</h{level}>")
            i += 1
        elif _LIST_ITEM.match(line):
            items: list[str] = []
            while i < len(lines) and (
                _LIST_ITEM.match(lines[i])
                or (lines[i][:1] in (" ", "\t") and lines[i].strip() and not _FENCE.match(lines[i]))
            ):
                items.append(lines[i])
                i += 1
            blocks.append(_render_list(items, inline=inline))
        else:
            para: list[str] = []
            while (
                i < len(lines)
                and lines[i].strip()
                and not _FENCE.match(lines[i])
                and not _HEADING.match(lines[i])
                and not _LIST_ITEM.match(lines[i])
            ):
                para.append(lines[i].strip())
                i += 1
            blocks.append(f"<p>{inline(chr(10).join(para))}</p>")
    return "\n".join(blocks)


_BLOCK_MARKER = re.compile(r"^(?:#{1,6}[ \t]+|[-*+][ \t]+|\d+\.[ \t]+)")
_SEVERITY = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+\.)[ \t]+)?(?:\*\*)?(P[0-3])\b")
_EXCERPT_LINES = 200


def render_inline(text: str, *, known: frozenset[str] = frozenset()) -> str:
    """Return safe one-line HTML for ``text``: inline code, bold and italic only."""
    return _inline(" ".join(text.split("\n"))[:MAX_INPUT_BYTES], known=known)


def excerpt(text: str, *, limit: int = 140) -> str:
    """Return the first text line of ``text`` without block markers, cut to ``limit`` characters."""
    for line in text.replace("\r", "\n").split("\n", _EXCERPT_LINES)[:_EXCERPT_LINES]:
        stripped = _BLOCK_MARKER.sub("", line.strip(), count=1).strip()
        if stripped and not stripped.startswith("```"):
            if len(stripped) > limit:
                return stripped[:limit - 1].rstrip() + "…"
            return stripped
    return ""


def finding_severities(text: str) -> dict[str, int]:
    """Count findings by severity, from lines that start with P0 to P3 (optionally as a list item)."""
    counts: dict[str, int] = {}
    for line in text[:MAX_INPUT_BYTES].split("\n"):
        match = _SEVERITY.match(line)
        if match is not None:
            counts[match.group(1)] = counts.get(match.group(1), 0) + 1
    return dict(sorted(counts.items()))


MAX_DOC_BYTES = 256 * 1024
# Rich HTML is capped at 1 MiB. Escaped <pre> can reach ~1.5 MiB for an
# in-limit document (six bytes per source byte, plus the wrapper).
_DOC_OUTPUT_BYTES = 4 * MAX_DOC_BYTES
_DOC_LINK_BYTES = 128 * 1024
_DOC_ROUTE_CHARS = 256
_DOC_COLUMNS = 32
_DOC_ROWS = 200
_DOC_LIST_DEPTH = 8
_DOC_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*)$")
_DOC_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b\u200e-\u200f"
    r"\u202a-\u202e\u2060\u2066-\u2069\ud800-\udfff\ufeff]"
)
_DOC_SLUG_SEPARATOR = re.compile(r"[^a-z0-9]+")
_DOC_REFERENCE = re.compile(r"(?<![\w/#?=:@.-])(?:[TR]|[eQD]-)[1-9][0-9]{0,18}(?![\w/])")
_DOC_ROUTE = re.compile(r"/[a-zA-Z0-9._~/%?&=#,+-]*")
_DOC_DELIMITER = re.compile(r":?-+:?")


def _safe_doc_route(route: str) -> bool:
    if len(route) > _DOC_ROUTE_CHARS or "//" in route or not _DOC_ROUTE.fullmatch(route):
        return False
    # Validate escaped characters as well as literal ones before producing an href.
    decoded = unquote(route)
    return bool(_DOC_ROUTE.fullmatch(decoded)) and "//" not in decoded and "%" not in decoded


class _DocOutputLimit(Exception):
    pass


class _DocOutput:
    def __init__(self) -> None:
        self.remaining = _DOC_OUTPUT_BYTES
        self.link_bytes = 0

    def link(self, html: str) -> None:
        self.link_bytes += len(html)  # Validated route and identifier are ASCII.
        if self.link_bytes > _DOC_LINK_BYTES:
            raise _DocOutputLimit

    def record(self, html: str) -> str:
        self.remaining -= len(html.encode("utf-8"))
        if self.remaining < 0:
            raise _DocOutputLimit
        return html


def _link_references(text: str, links: Mapping[str, str], slots: list[str], output: _DocOutput) -> str:
    def link(match: re.Match[str]) -> str:
        identifier = match.group()
        route = links.get(identifier)
        if route is None or not _safe_doc_route(route):
            return identifier
        anchor = f'<a href="{escape(route)}">{identifier}</a>'
        output.link(anchor)
        slots.append(anchor)
        return f"\x00{len(slots) - 1}\x00"

    return _DOC_REFERENCE.sub(link, text)


class _DocAnchors:
    def __init__(self) -> None:
        self._used: set[str] = set()
        self._next: dict[str, int] = {}

    def reserve(self, title: str) -> str:
        ascii_text = normalize("NFKD", title.casefold()).encode("ascii", "ignore").decode()
        slug = _DOC_SLUG_SEPARATOR.sub("-", ascii_text).strip("-")[:64].rstrip("-")
        base = f"doc-heading-{slug or 'section'}"
        anchor = base
        if anchor in self._used:
            number = self._next.get(base, 2)
            while f"{base}-{number}" in self._used:
                number += 1
            self._next[base] = number + 1
            anchor = f"{base}-{number}"
        self._used.add(anchor)
        return anchor


def _table_cells(line: str, *, require_pipe: bool = True) -> list[str] | None:
    fields: list[str] = []
    start = 0
    escaped = False
    has_pipe = False
    line = line.strip()
    for index, character in enumerate(line):
        if character == "|" and not escaped:
            has_pipe = True
            if index > 0:
                fields.append(line[start:index].strip().replace(r"\|", "|"))
            start = index + 1
            if len(fields) > _DOC_COLUMNS:
                return None
        escaped = character == "\\" and not escaped
    if not has_pipe and require_pipe:
        return None
    if start < len(line):
        fields.append(line[start:].strip().replace(r"\|", "|"))
    return fields if 0 < len(fields) <= _DOC_COLUMNS else None


def _table_row(fields: list[str], alignment: list[str], tag: str, inline: Callable[[str], str]) -> str:
    cells = []
    for index, align in enumerate(alignment):
        attr = f' align="{align}"' if align else ""
        value = fields[index] if index < len(fields) else ""
        cells.append(f"<{tag}{attr}>{inline(value)}</{tag}>")
    return f"<tr>{''.join(cells)}</tr>"


def _doc_table(
    lines: list[str], index: int, inline: Callable[[str], str], output: _DocOutput,
) -> tuple[str, int] | None:
    if index + 1 >= len(lines) or "|" not in lines[index] or "-" not in lines[index + 1]:
        return None
    fields = _table_cells(lines[index])
    delimiter = _table_cells(lines[index + 1], require_pipe=False)
    if not fields or not delimiter or len(fields) != len(delimiter) or not all(map(_DOC_DELIMITER.fullmatch, delimiter)):
        return None
    alignment = []
    for cell in delimiter:
        if cell.startswith(":") and cell.endswith(":"):
            alignment.append("center")
        elif cell.startswith(":"):
            alignment.append("left")
        elif cell.endswith(":"):
            alignment.append("right")
        else:
            alignment.append("")
    heading = output.record(f'<table><thead>{_table_row(fields, alignment, "th", inline)}</thead><tbody>')
    body: list[str] = []
    index += 2
    while index < len(lines) and len(body) < _DOC_ROWS:
        if _doc_block_start(lines[index]):
            break
        row = _table_cells(lines[index])
        if row is None:
            break
        body.append(output.record(_table_row(row, alignment, "td", inline)))
        index += 1
    closing = output.record("</tbody></table>")
    return f"{heading}{''.join(body)}{closing}", index


def _doc_code(lines: list[str], index: int) -> tuple[str, int]:
    start = index + 1
    index = start
    while index < len(lines) and not _FENCE_CLOSE.match(lines[index]):
        index += 1
    end = index
    if end == len(lines) and end > start and not lines[end - 1]:
        end -= 1
    body = "".join(f"{line}\n" for line in lines[start:end])
    return f"<pre><code>{escape(body)}</code></pre>", index + 1


def _doc_block_start(line: str) -> bool:
    return not line.strip() or bool(
        _FENCE.match(line) or _DOC_HEADING.match(line) or _LIST_ITEM.match(line) or line.startswith(">")
    )


def render_doc(text: str, *, links: Mapping[str, str] | None = None) -> str:
    """Render Markdown documents with safe headings, tables and explicit visible-ID links."""
    normalized = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _DOC_CONTROL.sub("\ufffd", normalized)
    if len(text.encode("utf-8", "replace")) > MAX_DOC_BYTES:
        return f"<pre>{escape(cleaned)}</pre>"
    try:
        return _render_doc(cleaned, links)
    except _DocOutputLimit:
        return f"<pre>{escape(cleaned)}</pre>"


def _render_doc(cleaned: str, links: Mapping[str, str] | None) -> str:
    output = _DocOutput()
    inline = partial(_inline, links=links, output=output)
    anchors = _DocAnchors()
    lines = cleaned.split("\n")
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if blocks:
            output.record("\n")
        if _FENCE.match(line):
            block, i = _doc_code(lines, i)
        elif (heading := _DOC_HEADING.match(line)) is not None:
            level = len(heading[1])
            title = heading[2].strip()
            block = f'<h{level} id="{anchors.reserve(title)}">{inline(title)}</h{level}>'
            i += 1
        elif line.startswith(">"):
            start = i
            while i < len(lines) and lines[i].startswith(">"):
                i += 1
            quote = "\n".join(line[1:].lstrip(" ") for line in lines[start:i])
            block = f"<blockquote><p>{inline(quote)}</p></blockquote>"
        elif _LIST_ITEM.match(line):
            start = i
            while i < len(lines) and _LIST_ITEM.match(lines[i]):
                i += 1
            block = _render_list(lines[start:i], inline=inline, max_depth=_DOC_LIST_DEPTH)
        elif (table := _doc_table(lines, i, inline, output)) is not None:
            block, i = table
            blocks.append(block)
            continue
        else:
            start = i
            i += 1
            while i < len(lines) and not _doc_block_start(lines[i]):
                i += 1
            paragraph = "\n".join(line.strip() for line in lines[start:i])
            block = f"<p>{inline(paragraph)}</p>"
        blocks.append(output.record(block))
    return "\n".join(blocks)
