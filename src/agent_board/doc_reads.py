"""Scoped document reads on a supplied SQLite connection.

Pass a verified BoardScope and the selected board on every call. Collection
limits count returned rows, including optional caller-requested lookahead.
Cursors here are decoded, exclusive keys. The caller signs and fits pages.
"""

from bisect import bisect_right
from collections.abc import Iterator, Mapping
from hashlib import sha256
from types import MappingProxyType
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from heapq import merge
from itertools import islice
import json
from pathlib import PureWindowsPath
import re
import sqlite3

from . import doc_parser
from . import store_discussion  # noqa: F401 - Initialize the discussion/thread import cycle in the same order as store.py.
from .errors import Busy, BoardError, InvalidInput, NotFound
from .path_policy import forbidden_path_part
from .store_common import _id_number
from .store_threads import AllBoards, BoardScope, Boards

DOC_PAGE_DEFAULT = 20
DOC_PAGE_MAX = 50
DOC_REPLY_MAX = 20


class InvalidCursor(BoardError):
    """The supplied seek key has no visible document."""

    code = "invalid_cursor"


class InconsistentDocument(BoardError):
    """Stored history cannot supply a required row."""

    code = "internal_error"


@dataclass(frozen=True, slots=True)
class DocSummary:
    """Current public document metadata."""

    id: str
    title: str
    board: str
    space: str | None
    status: str
    current_version: str
    approved_version: str | None
    review_version: str | None
    reviewer: str | None
    updated_at: datetime
    open_comments: int
    has_resolved_comments: bool


@dataclass(frozen=True, slots=True)
class DocVersion:
    """Public revision metadata with validated repository provenance."""

    version: str
    author: str
    reason: str
    cause: str | None
    created_at: datetime
    source: str
    repo: str | None
    path: str | None
    commit_sha: str | None


@dataclass(frozen=True, slots=True)
class Source:
    """Immutable raw text and its identity for parsing outside the reader pool."""

    doc_id: str
    version: str
    body: str
    sha256: str


@contextmanager
def _snapshot(db: sqlite3.Connection) -> Iterator[None]:
    if db.in_transaction:
        yield
    else:
        db.execute("BEGIN")
        try:
            yield
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")


def _rows(db: sqlite3.Connection, sql: str, *params: str | int) -> list[sqlite3.Row]:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    try:
        return cursor.execute(sql, params).fetchall()
    finally:
        cursor.close()


def _limit(size: int, maximum: int = DOC_PAGE_MAX) -> None:
    if type(size) is not int or not 1 <= size <= maximum + 1:
        raise InvalidInput()


def _channels(scope: BoardScope, board: str | None) -> tuple[str, ...] | None:
    if not isinstance(scope, (AllBoards, Boards)):
        raise InvalidInput()
    if board is not None:
        if isinstance(scope, Boards) and board not in scope.channels:
            raise NotFound()
        return (board,)
    return None if isinstance(scope, AllBoards) else tuple(sorted(scope.channels))


def _get(db: sqlite3.Connection, scope: BoardScope, board: str | None, doc_id: str, *, seek: bool = False) -> sqlite3.Row:
    number = _id_number(doc_id, "DOC-")
    channels = _channels(scope, board)
    sql = "SELECT thread_id,space FROM docs WHERE thread_id=?" if seek else "SELECT thread_id,current_version,channel FROM docs WHERE thread_id=?"
    args: tuple[str | int, ...] = (number,)
    if channels is not None:
        if len(channels) == 1:
            sql += " AND channel=?"
            args += (channels[0],)
        else:
            sql += " AND channel IN (SELECT value FROM json_each(?))"
            args += (json.dumps(channels),)
    rows = _rows(db, sql, *args)
    if not rows:
        if seek:
            raise InvalidCursor()
        raise NotFound()
    return rows[0]


type _Key = tuple[bool, str, int]


def _keys(db: sqlite3.Connection, channel: str | None, seek: sqlite3.Row | None, limit: int) -> list[_Key]:
    sql = "SELECT space,thread_id FROM docs INDEXED BY "
    args: tuple[str | int, ...] = ()
    if channel is None:
        sql += "docs_space WHERE "
    else:
        sql += "docs_channel_space WHERE channel=? AND "
        args = (channel,)
    keys: list[_Key] = []

    def partition(clause: str, *cursor: str | int) -> None:
        if len(keys) < limit:
            rows = _rows(db, sql + clause + " ORDER BY space,thread_id LIMIT ?", *args, *cursor, limit - len(keys))
            keys.extend((row["space"] is None, row["space"] or "", row["thread_id"]) for row in rows)

    if seek is None:
        partition("space IS NOT NULL")
    elif seek["space"] is not None:
        # Split the tuple comparison so long runs of the same space seek on id.
        partition("space=? AND thread_id>?", seek["space"], seek["thread_id"])
        partition("space>?", seek["space"])
    partition("space IS NULL AND thread_id>?", seek["thread_id"] if seek is not None and seek["space"] is None else 0)
    return keys


def _summaries(db: sqlite3.Connection, ids: list[int]) -> list[DocSummary]:
    if not ids:
        return []
    rows = _rows(
        db,
        """
        SELECT d.thread_id,d.title,d.channel,d.space,d.status,d.current_version,d.approved_version,d.review_version,
               d.reviewer,v.created_at,d.open_comments,EXISTS (
                   SELECT 1 FROM doc_comments AS c INDEXED BY doc_roots_status
                   WHERE c.doc_id=d.thread_id AND c.parent_id IS NULL AND c.status='resolved'
               ) AS resolved
        FROM json_each(?) AS keys
        CROSS JOIN docs d ON d.thread_id=keys.value
        CROSS JOIN doc_versions v ON v.doc_id=d.thread_id AND v.version=d.current_version
    """,
        json.dumps(ids),
    )
    projected = {
        r["thread_id"]: DocSummary(
            f"DOC-{r['thread_id']}",
            r["title"],
            r["channel"],
            r["space"],
            r["status"],
            str(r["current_version"]),
            str(r["approved_version"]) if r["approved_version"] is not None else None,
            str(r["review_version"]) if r["review_version"] is not None else None,
            r["reviewer"],
            datetime.fromtimestamp(r["created_at"], UTC),
            r["open_comments"],
            bool(r["resolved"]),
        )
        for r in rows
    }
    if len(projected) != len(ids):
        raise InconsistentDocument()
    return [projected[i] for i in ids]


def read_docs(db: sqlite3.Connection, scope: BoardScope, *, board: str | None = None, before: str | None = None, limit: int = DOC_PAGE_DEFAULT) -> list[DocSummary]:
    """Seek visible documents by binary space, null last, then numeric ID."""
    _limit(limit)
    channels = _channels(scope, board)
    with _snapshot(db):
        if board is not None and not _rows(db, "SELECT 1 FROM channels WHERE channel=?", board):
            raise NotFound()
        seek = _get(db, scope, board, before, seek=True) if before is not None else None
        keys: list[_Key] = []
        for channel in (None,) if channels is None else channels:
            keys = list(islice(merge(keys, _keys(db, channel, seek, limit)), limit))
        return _summaries(db, [key[-1] for key in keys])


def read_doc(db: sqlite3.Connection, scope: BoardScope, doc_id: str, *, board: str | None = None) -> DocSummary:
    """Read a pinned visible summary independently of pagination."""
    with _snapshot(db):
        return _summaries(db, [_get(db, scope, board, doc_id)["thread_id"]])[0]


_METADATA = """
    SELECT v.version,v.author,v.reason,v.cause,v.created_at,v.source,
           CASE WHEN v.source='repo' AND v.repo<>'' AND v.repo=(
               SELECT repo FROM channels WHERE channel=? AND git_dir<>''
           ) THEN v.channel END AS label,
           v.path,v.commit_sha
    FROM doc_versions v WHERE v.doc_id=?
"""
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _valid_path(path: str | None) -> bool:
    if not isinstance(path, str) or not path.strip() or len(path.encode()) > 4096:
        return False
    if not path.isprintable() or "\\" in path or PureWindowsPath(path).drive:
        return False
    return not any(forbidden_path_part(part) for part in path.split("/"))


def _metadata(row: sqlite3.Row) -> DocVersion:
    repo, path, commit = row["label"], row["path"], row["commit_sha"]
    if repo is None or not _valid_path(path) or not isinstance(commit, str) or not _SHA.fullmatch(commit):
        repo = path = commit = None
    cause = row["cause"]
    if cause is not None:
        try:
            _id_number(cause, "e-")
        except InvalidInput:
            cause = None
    return DocVersion(str(row["version"]), row["author"], row["reason"], cause, datetime.fromtimestamp(row["created_at"], UTC), row["source"], repo, path, commit)


def read_versions(
    db: sqlite3.Connection, scope: BoardScope, doc_id: str, *, board: str | None = None, before: str | None = None, limit: int = DOC_PAGE_DEFAULT
) -> list[DocVersion]:
    """Seek revision metadata in descending numeric order."""
    _limit(limit)
    with _snapshot(db):
        doc = _get(db, scope, board, doc_id)
        args = (_id_number(before, ""),) if before is not None else ()
        clause = " AND v.version<?" if args else ""
        return [_metadata(row) for row in _rows(db, _METADATA + clause + " ORDER BY v.version DESC LIMIT ?", doc["channel"], doc["thread_id"], *args, limit)]


def read_version(db: sqlite3.Connection, scope: BoardScope, doc_id: str, version: str, *, board: str | None = None) -> DocVersion:
    """Read metadata for one revision in the scoped document."""
    with _snapshot(db):
        doc = _get(db, scope, board, doc_id)
        rows = _rows(db, _METADATA + " AND v.version=?", doc["channel"], doc["thread_id"], _id_number(version, ""))
        if not rows:
            raise NotFound()
        return _metadata(rows[0])


def read_source(db: sqlite3.Connection, scope: BoardScope, doc_id: str, version: str | None = None, *, board: str | None = None) -> Source:
    """Materialize one immutable body, defaulting to the current revision."""
    with _snapshot(db):
        doc = _get(db, scope, board, doc_id)
        v = _id_number(version, "") if version is not None else doc["current_version"]
        rows = _rows(db, "SELECT body,sha256 FROM doc_versions WHERE doc_id=? AND version=?", doc["thread_id"], v)
        if not rows:
            if version is None:
                raise InconsistentDocument()
            raise NotFound()
        return Source(doc_id, str(v), rows[0]["body"], rows[0]["sha256"])


def read_pair(db: sqlite3.Connection, scope: BoardScope, doc_id: str, old: str, new: str, *, board: str | None = None) -> tuple[str, str]:
    """Read both sides of a comparison in one snapshot, in the requested order."""
    with _snapshot(db):
        number = _get(db, scope, board, doc_id)["thread_id"]
        a, b = _id_number(old, ""), _id_number(new, "")
        rows = _rows(db, "SELECT version,body FROM doc_versions WHERE doc_id=? AND version IN (?,?)", number, a, b)
        bodies = {r["version"]: r["body"] for r in rows}
        if a not in bodies or b not in bodies:
            raise NotFound()
        return bodies[a], bodies[b]


type _Identity = tuple[str, str]


@dataclass(frozen=True, slots=True)
class AnchorMap:
    """A prepared index of unique legacy identities in one immutable source."""

    doc_id: str
    version: str
    sha256: str
    canonical: Mapping[_Identity, str]
    aliases: Mapping[str, tuple[_Identity, ...]]
    ordered: tuple[str, ...]


def prepare_anchors(source: Source, *, parsed: doc_parser.ParsedBody | None = None) -> AnchorMap:
    """Translate unique historical keys at complete logical extents, outside the read transaction."""
    if sha256(source.body.encode()).hexdigest() != source.sha256:
        raise InconsistentDocument()
    extents = (parsed if parsed is not None else doc_parser.parse(source.body)).extents
    by_range: dict[tuple[int, int], str | None] = {}
    for anchor, extent in extents.items():
        by_range[extent] = anchor if extent not in by_range else None
    candidates: dict[str, tuple[str, str] | None] = {}
    if by_range:
        for block in doc_parser.legacy_blocks(source.body):
            target = by_range.get((block.start, block.end))
            if block.key in candidates or target is None:
                candidates[block.key] = None
            else:
                candidates[block.key] = (sha256(block.text.encode()).hexdigest(), target)
    canonical: dict[_Identity, str] = {}
    aliases: dict[str, tuple[_Identity, ...]] = {}
    for key, value in candidates.items():
        if value is not None:
            digest, target = value
            identity = (key, digest)
            canonical[identity] = target
            aliases[target] = (*aliases.get(target, ()), identity)
    return AnchorMap(source.doc_id, source.version, source.sha256, MappingProxyType(canonical), MappingProxyType(aliases), tuple(sorted(aliases)))


def _revalidate(db: sqlite3.Connection, scope: BoardScope, board: str | None, doc_id: str, version: str | None, view: AnchorMap) -> tuple[int, int]:
    doc = _get(db, scope, board, doc_id)
    number = doc["thread_id"]
    v = _id_number(version, "") if version is not None else doc["current_version"]
    rows = _rows(db, "SELECT sha256 FROM doc_versions WHERE doc_id=? AND version=?", number, v)
    if not rows:
        if version is None:
            raise InconsistentDocument()
        raise NotFound()
    if doc_id != view.doc_id:
        raise InvalidInput()
    if view.version != str(v):
        if version is None:
            raise Busy()
        raise InvalidInput()
    if view.sha256 != rows[0]["sha256"]:
        raise InconsistentDocument()
    return number, v


@dataclass(frozen=True, slots=True)
class DocThread:
    """A root in the viewed revision's context."""

    id: str
    version: str
    anchor: str | None
    view_anchor: str | None
    anchor_moved: bool
    quote: str | None
    author: str
    text: str
    created_at: datetime
    status: str
    reply_count: int


@dataclass(frozen=True, slots=True)
class DocReply:
    """One reply in a visible document."""

    id: str
    author: str
    text: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Marker:
    """Current root counts on one canonical block of the original revision."""

    anchor: str
    open: int
    total: int


def _root(db: sqlite3.Connection, doc: int, root: str) -> int:
    key = _id_number(root, "C-")
    if not _rows(db, "SELECT id FROM doc_comments WHERE id=? AND doc_id=? AND parent_id IS NULL", key, doc):
        raise NotFound()
    return key


def _anchor(anchor: str) -> None:
    if len(anchor) > 128 or not re.fullmatch(r"(?:doc-heading-[a-z0-9]+(?:-[a-z0-9]+)*|p[1-9][0-9]*)", anchor):
        raise InvalidInput()


# The range is identical for both marker aggregation and an anchored root page.
_ELIGIBLE = "FROM doc_comments INDEXED BY doc_roots_anchor WHERE parent_id IS NULL AND doc_id=? AND version=? AND anchor={key} AND quote_sha256={digest}"
_ANCHOR_KEYS = "SELECT id " + _ELIGIBLE.format(key="?", digest="?")
_MARKER_COUNTS = (
    "SELECT ordinal, (SELECT json_array(count(*),count(*) FILTER (WHERE status='open')) "  # noqa: S608 - Only trusted aliases enter the predicate.
    + _ELIGIBLE.format(key="aliases.legacy", digest="aliases.digest")
    + ") AS totals FROM aliases"
)


def _root_keys(db: sqlite3.Connection, doc: int, v: int, view: AnchorMap, anchor: str | None, status: str | None, after: int, limit: int) -> list[int]:
    args = (status,) if status is not None else ()
    tail = (" AND status=?" if args else "") + " AND id>? ORDER BY id LIMIT ?"
    if anchor is None:
        index = "doc_roots_status" if args else "doc_roots"
        sql = "SELECT id FROM doc_comments INDEXED BY " + index + " WHERE parent_id IS NULL AND doc_id=?" + tail  # noqa: S608 - Static index and predicate, bound values.
        return [row["id"] for row in _rows(db, sql, doc, *args, after, limit)]
    ids: list[int] = []
    for key, digest in view.aliases.get(anchor, ()):
        ids.extend(row["id"] for row in _rows(db, _ANCHOR_KEYS + tail, doc, v, key, digest, *args, after, limit))
    return sorted(ids)[:limit]


_ROOT_FIELDS = "c.version,c.anchor,c.quote,c.quote_sha256,c.status,"
_FIELDS = "c.id,c.author,json_extract(e.data,'$.text') AS text,e.created_at"
_JOIN = """
    FROM json_each(?) keys
    CROSS JOIN doc_comments c ON c.id=keys.value AND c.doc_id=?
    CROSS JOIN events e ON e.id=c.event_id AND e.thread_id=c.doc_id AND e.type='doc.comment'
"""


def _comments(db: sqlite3.Connection, doc: int, keys: list[int], *, roots: bool) -> list[sqlite3.Row]:
    if not keys:
        return []
    fields = (_ROOT_FIELDS if roots else "") + _FIELDS
    rows = _rows(db, "SELECT " + fields + _JOIN, json.dumps(keys), doc)
    if len(rows) != len(keys) or any(not isinstance(row["text"], str) for row in rows):
        raise InconsistentDocument()
    by_id = {row["id"]: row for row in rows}
    return [by_id[key] for key in keys]


def _reply_counts(db: sqlite3.Connection, doc: int, keys: list[int]) -> dict[int, int]:
    if not keys:
        return {}
    rows = _rows(
        db,
        """SELECT parent_id,count(*) AS n FROM doc_comments INDEXED BY doc_comments_replies
                     WHERE parent_id IN (SELECT value FROM json_each(?)) AND doc_id=?
                     GROUP BY parent_id""",
        json.dumps(keys),
        doc,
    )
    return {r["parent_id"]: r["n"] for r in rows}


def read_threads(
    db: sqlite3.Connection,
    scope: BoardScope,
    doc_id: str,
    view: AnchorMap,
    *,
    board: str | None = None,
    version: str | None = None,
    anchor: str | None = None,
    status: str | None = None,
    root: str | None = None,
    before: str | None = None,
    limit: int = DOC_PAGE_DEFAULT,
) -> list[DocThread]:
    """Read roots in ascending ID order or pin one root. Prepare the viewed version first.

    Version alone keeps the entire discussion. For a default-current request
    whose version changed during preparation, Busy allows a fresh preparation.
    """
    _limit(limit)
    if status not in (None, "open", "resolved") or (root is not None and (status is not None or anchor is not None or before is not None)):
        raise InvalidInput()
    if anchor is not None:
        if version is None:
            raise InvalidInput()
        _anchor(anchor)
    cursor = _id_number(before, "C-") if before is not None else 0
    with _snapshot(db):
        doc, v = _revalidate(db, scope, board, doc_id, version, view)
        keys = [_root(db, doc, root)] if root is not None else _root_keys(db, doc, v, view, anchor, status, cursor, limit)
        counts = _reply_counts(db, doc, keys)
        result = []
        for row in _comments(db, doc, keys, roots=True):
            eligible = row["version"] == v and row["anchor"] is not None
            key = view.canonical.get((row["anchor"], row["quote_sha256"])) if eligible else None
            result.append(
                DocThread(
                    f"C-{row['id']}",
                    str(row["version"]),
                    key,
                    key,
                    eligible and key is None,
                    row["quote"],
                    row["author"],
                    row["text"],
                    datetime.fromtimestamp(row["created_at"], UTC),
                    row["status"],
                    counts.get(row["id"], 0),
                )
            )
        return result


def read_replies(
    db: sqlite3.Connection, scope: BoardScope, doc_id: str, root: str, *, board: str | None = None, before: str | None = None, limit: int = DOC_REPLY_MAX
) -> list[DocReply]:
    """Seek a bounded page of replies to a scoped top-level comment."""
    _limit(limit, DOC_REPLY_MAX)
    cursor = _id_number(before, "C-") if before is not None else 0
    with _snapshot(db):
        doc = _get(db, scope, board, doc_id)["thread_id"]
        parent = _root(db, doc, root)
        keys = [
            r["id"]
            for r in _rows(
                db,
                """SELECT id FROM doc_comments INDEXED BY doc_comments_replies
                                           WHERE parent_id=? AND doc_id=? AND id>? ORDER BY id LIMIT ?""",
                parent,
                doc,
                cursor,
                limit,
            )
        ]
        return [DocReply(f"C-{r['id']}", r["author"], r["text"], datetime.fromtimestamp(r["created_at"], UTC)) for r in _comments(db, doc, keys, roots=False)]


def _markers(db: sqlite3.Connection, doc: int, v: int, view: AnchorMap, anchors: tuple[str, ...]) -> Iterator[Marker]:
    # A heading has at most two legacy aliases. Bind literals so an embedded
    # NUL in a historical heading survives all supported SQLite versions.
    args: list[str | int] = []
    for i, key in enumerate(anchors):
        for legacy, digest in view.aliases[key]:
            args.extend((i, legacy, digest))
    sql = "WITH aliases(ordinal,legacy,digest) AS (VALUES " + ",".join(["(?,?,?)"] * (len(args) // 3)) + ") " + _MARKER_COUNTS
    totals = [0] * len(anchors)
    opened = [0] * len(anchors)
    for row in _rows(db, sql, *args, doc, v):
        total, n_open = json.loads(row["totals"])
        totals[row["ordinal"]] += total
        opened[row["ordinal"]] += n_open
    for key, total, n_open in zip(anchors, totals, opened, strict=True):
        if total:
            yield Marker(key, n_open, total)


_MARKER_BATCH = 128


def read_markers(
    db: sqlite3.Connection,
    scope: BoardScope,
    doc_id: str,
    version: str,
    view: AnchorMap,
    *,
    board: str | None = None,
    before: str | None = None,
    limit: int = DOC_PAGE_DEFAULT,
) -> list[Marker]:
    """Seek sparse canonical anchors on one revision and count exactly their mapped roots."""
    _limit(limit)
    if before is not None:
        _anchor(before)
    with _snapshot(db):
        doc, v = _revalidate(db, scope, board, doc_id, version, view)
        i = bisect_right(view.ordered, before) if before is not None else 0
        result: list[Marker] = []
        batch = limit
        while i < len(view.ordered) and len(result) < limit:
            anchors = view.ordered[i : i + batch]
            result.extend(islice(_markers(db, doc, v, view, anchors), limit - len(result)))
            i += batch
            batch = min(2 * batch, _MARKER_BATCH)
        return result
