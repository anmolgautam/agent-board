"""Pure LF-preserving comparisons of immutable Markdown revisions."""

from collections.abc import Iterator
from json.encoder import encode_basestring
from typing import Literal, TypedDict

from .doc_parser import DOC_SOURCE_BYTES

DOC_DIFF_LINES = 20_000
DOC_DIFF_WORK = 120_000
DOC_DIFF_PAIRS = 120_000
DOC_DIFF_OUTPUT_LINES = 40_000
DOC_DIFF_BYTES = 5 * 1024 * 1024

type Tag = Literal["same", "add", "del"]
type Step = tuple[Tag, str]


class DiffLine(TypedDict):
    """One exact LF field with its role in the edit stream."""

    tag: Tag
    text: str


class Hunk(TypedDict):
    """A complete ordered line stream."""

    lines: list[DiffLine]


class Comparison(TypedDict):
    """Pure fields for a comparison, before adding scoped version links."""

    status: Literal["equal", "changed", "too_large"]
    hunks: list[Hunk]


class _Limit(Exception):
    pass


def _reverse_trace(a: list[str], b: list[str]) -> list[list[int]] | None:
    # Myers frontier at distance d, indexed by (diagonal + d) // 2.
    # Each entry gives the furthest x from the END. This lets the forward
    # walk choose deletion whenever both edits give a shortest script.
    n, m = len(a), len(b)
    trace: list[list[int]] = []
    work = 0
    prev = [0]
    for d in range(n + m + 1):
        row: list[int] = []
        for p in range(d + 1):
            work += 1
            if work > DOC_DIFF_WORK:
                return None
            if p == 0:
                x = prev[0]
            elif p == d:
                x = prev[-1] + 1
            else:
                x = max(prev[p - 1] + 1, prev[p])
            y = x - (2 * p - d)
            while x < n and y < m and a[n - 1 - x] is b[m - 1 - y]:
                work += 1
                if work > DOC_DIFF_WORK:
                    return None
                x += 1
                y += 1
            if x >= n and y >= m:
                return trace
            row.append(x)
        trace.append(row)
        prev = row
    return None


def _lcs(a: list[str], b: list[str]) -> list[int]:
    n, m = len(a), len(b)
    if n * m > DOC_DIFF_PAIRS:
        raise _Limit
    stride = m + 1
    grid = [0] * ((n + 1) * stride)
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            k = i * stride + j
            grid[k] = grid[k + stride + 1] + 1 if a[i] is b[j] else max(grid[k + stride], grid[k + 1])
    return grid


def _middle(a: list[str], b: list[str]) -> Iterator[Step]:
    if not a or not b or set(a).isdisjoint(b):
        for line in a:
            yield "del", line
        for line in b:
            yield "add", line
        return
    trace = _reverse_trace(a, b)
    grid = _lcs(a, b) if trace is None else []
    n, m = len(a), len(b)
    i = j = 0
    while i < n and j < m:
        if a[i] is b[j]:
            yield "same", a[i]
            i += 1
            j += 1
            continue
        if trace is not None:
            row = trace.pop()
            remaining = n - i - 1
            diagonal = remaining - (m - j)
            depth = len(row) - 1
            delete = -depth <= diagonal <= depth and row[(diagonal + depth) // 2] >= remaining
        else:
            k = i * (m + 1) + j
            delete = grid[k + m + 1] >= grid[k + 1]
        if delete:
            yield "del", a[i]
            i += 1
        else:
            yield "add", b[j]
            j += 1
    for k in range(i, n):
        yield "del", a[k]
    for k in range(j, m):
        yield "add", b[k]


def _steps(old: str, new: str) -> Iterator[Step]:
    pool: dict[str, str] = {}
    a = [pool.setdefault(v, v) for v in old.split("\n")]
    b = [pool.setdefault(v, v) for v in new.split("\n")]
    n, m = len(a), len(b)
    start = 0
    while start < n and start < m and a[start] is b[start]:
        yield "same", a[start]
        start += 1
    while n > start and m > start and a[n - 1] is b[m - 1]:
        n -= 1
        m -= 1
    yield from _middle(a[start:n], b[start:m])
    for i in range(n, len(a)):
        yield "same", a[i]


def compare(old: str, new: str, *, envelope_bytes: int = 0) -> Comparison:
    """Compare stored UTF-8 text without normalization. A limit discards all hunks.

    envelope_bytes reserves extra compact-JSON bytes for the route's metadata.
    The wall-clock deadline is owned by the worker caller.
    """
    # Equality of valid stored strings is equality of their UTF-8 encoding.
    if old == new:
        return Comparison(status="equal", hunks=[])
    large = Comparison(status="too_large", hunks=[])
    for value in (old, new):
        if len(value) > DOC_SOURCE_BYTES or len(value.encode()) > DOC_SOURCE_BYTES or value.count("\n") >= DOC_DIFF_LINES:
            return large
    size = len('{"status":"changed","hunks":[{"lines":[]}]}') + max(0, envelope_bytes)
    lines: list[DiffLine] = []
    try:
        for tag, text in _steps(old, new):
            size += len('{"tag":"","text":}') + len(tag) + len(encode_basestring(text).encode()) + bool(lines)
            if size > DOC_DIFF_BYTES or len(lines) >= DOC_DIFF_OUTPUT_LINES:
                return large
            lines.append(DiffLine(tag=tag, text=text))
    except _Limit:
        return large
    return Comparison(status="changed", hunks=[Hunk(lines=lines)])
