"""Owner-scoped, bounded document reads for the browser."""

from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from hashlib import sha256
from time import monotonic
from urllib.parse import urlencode
from datetime import datetime
import json
import re
import sqlite3
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Query, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from .. import doc_parser, doc_compare
from .. import doc_reads as reads
from ..store_common import _id_number
from .scope import board_scope_clause
from .context import ApiContext, OwnerContext
from .errors import ApiError
from .pagination import BoardFilter, BoardPageQuery, Page, fit_page

router = APIRouter(prefix="/docs")

_COMPUTE_SECONDS = 0.5


def _bounded(value: str) -> str:
    # Field patterns restrict the suffix to 19 ASCII digits before this check.
    if int(value.rsplit("-", 1)[-1]) >= 2**63:
        raise ValueError("Identifier outside range")
    return value


DocId = Annotated[str, Field(pattern=r"^DOC-[1-9][0-9]{0,18}$"), AfterValidator(_bounded)]
Revision = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$"), AfterValidator(_bounded)]
CommentId = Annotated[str, Field(pattern=r"^C-[1-9][0-9]{0,18}$"), AfterValidator(_bounded)]
_CAUSE = re.compile(r"(e-|T|Q-|D-|DOC-|C-)([1-9][0-9]{0,18})")


class BoardQuery(BaseModel):
    """Optional board to intersect with the authenticated visibility."""

    model_config = ConfigDict(extra="forbid")
    board: BoardFilter | None = None


_Board = Annotated[BoardQuery, Query()]
_Paging = Annotated[BoardPageQuery, Query()]


class _Projection(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_row(cls, row: object) -> Self:
        """Validate a stored projection without exposing rejected values."""
        try:
            return cls.model_validate(row)
        except ValidationError:
            raise ApiError("internal_error") from None


class DocSummary(_Projection):
    """Current document metadata without its body."""

    id: DocId
    title: str
    board: str
    space: str | None
    status: Literal["draft", "in_review", "approved", "superseded"]
    current_version: Revision
    approved_version: Revision | None
    review_version: Revision | None
    reviewer: str | None
    updated_at: datetime
    open_comments: int
    has_resolved_comments: bool


class DocVersion(_Projection):
    """Metadata and public provenance for a pinned revision."""

    version: Revision
    author: str
    reason: str
    cause: doc_parser.Run | None
    created_at: datetime
    source: Literal["upload", "repo", "restore"]
    repo: str | None
    path: str | None
    commit_sha: str | None


class DocPage(Page[DocSummary]):
    """Documents ordered by space then identifier."""


class DocVersionPage(Page[DocVersion]):
    """Revisions in descending numeric order."""


def _cursor(ctx: ApiContext, endpoint: str, query: BoardPageQuery, **filters: str | None) -> tuple[str | None, Callable[[str], str]]:
    return ctx.cursors.page(
        scope=ctx.scope,
        endpoint=endpoint,
        filters={"board": query.board, **filters},
        direction="desc" if endpoint == "doc_versions" else "asc",
        before=query.before,
        key_type=str,
    )


def _valid_cause(value: object) -> str | None:
    if isinstance(value, str) and (m := _CAUSE.fullmatch(value)) and int(m[2]) < 2**63:
        return value
    return None


def _versions(db: sqlite3.Connection, context: ApiContext, board: str | None, doc_id: str, rows: list[reads.DocVersion]) -> list[DocVersion]:
    if not rows:
        return []
    # D2b already authorized these exact versions in this snapshot. Its default
    # cause projection only includes event IDs. Fetch the wider REST field once.
    # Drive each composite-key lookup from the bounded page of revisions.
    causes = {
        str(v): _valid_cause(c)
        for v, c in db.execute(
            "SELECT version,cause FROM json_each(?) CROSS JOIN doc_versions ON doc_id=? AND version=json_each.value",
            (json.dumps([int(row.version) for row in rows]), _id_number(doc_id, "DOC-")),
        )
    }
    visible = _references(db, context, board, {v for v in causes.values() if v is not None})

    def run(value: str | None) -> doc_parser.Run | None:
        if value is None:
            return None
        if value in visible:
            return doc_parser.IdRun(kind="id", id=value)
        return doc_parser.TextRun(kind="text", text=value)

    return [DocVersion.from_row({**asdict(row), "cause": run(causes[row.version])}) for row in rows]


@router.get("", operation_id="listDocs")
async def list_docs(context: OwnerContext, query: _Paging) -> DocPage:
    """List visible document summaries."""
    key, sign = _cursor(context, "docs", query)

    def project(db: sqlite3.Connection) -> DocPage:
        rows = reads.read_docs(db, context.scope, board=query.board, before=key, limit=query.limit + 1)
        return fit_page(
            [DocSummary.from_row(x) for x in rows], limit=query.limit, cursor_for=lambda x: sign(x.id), build=lambda items, c: DocPage(items=items, next_cursor=c)
        )

    return await context.read(project)


@router.get("/{doc_id}", operation_id="getDoc")
async def get_doc(context: OwnerContext, doc_id: DocId, query: _Board) -> DocSummary:
    """Read a pinned summary."""
    return await context.read(lambda db: DocSummary.from_row(reads.read_doc(db, context.scope, doc_id, board=query.board)))


@router.get("/{doc_id}/versions", operation_id="listDocVersions")
async def list_versions(context: OwnerContext, doc_id: DocId, query: _Paging) -> DocVersionPage:
    """List revision metadata, newest first."""
    key, sign = _cursor(context, "doc_versions", query, doc_id=doc_id)

    def project(db: sqlite3.Connection) -> DocVersionPage:
        rows = reads.read_versions(db, context.scope, doc_id, board=query.board, before=key, limit=query.limit + 1)
        if key is not None and not db.execute("SELECT 1 FROM doc_versions WHERE doc_id=? AND version=?", (_id_number(doc_id, "DOC-"), int(key))).fetchone():
            raise ApiError("invalid_cursor")
        return fit_page(
            _versions(db, context, query.board, doc_id, rows),
            limit=query.limit,
            cursor_for=lambda x: sign(x.version),
            build=lambda items, c: DocVersionPage(items=items, next_cursor=c),
        )

    return await context.read(project)


@router.get("/{doc_id}/versions/{version}", operation_id="getDocVersion")
async def get_version(context: OwnerContext, doc_id: DocId, version: Revision, query: _Board) -> DocVersion:
    """Read metadata for a pinned revision."""
    return await context.read(lambda db: _versions(db, context, query.board, doc_id, [reads.read_version(db, context.scope, doc_id, version, board=query.board)])[0])


class DocBody(BaseModel):
    """One complete display body or a link to its exact source."""

    version: Revision
    status: Literal["ready", "raw_only"]
    blocks: list[doc_parser.Block]
    raw: str


class DocDiff(BaseModel):
    """Complete comparison of two pinned revisions."""

    old: Revision = Field(alias="from")
    new: Revision = Field(alias="to")
    status: Literal["equal", "changed", "too_large"]
    hunks: list[doc_compare.Hunk]
    from_raw: str
    to_raw: str


class DiffQuery(BoardQuery):
    """Required ordered comparison pair."""

    old: Revision = Field(alias="from")
    new: Revision = Field(alias="to")


@dataclass
class _Work:
    # One wall-clock budget across all compute stages, starting on admission.
    ctx: ApiContext
    deadline: float | None = None

    async def run[T](self, fn: Callable[[], T]) -> T:
        def guarded() -> T:
            if self.deadline is None:
                self.deadline = monotonic() + _COMPUTE_SECONDS
            if monotonic() >= self.deadline:
                raise ApiError("busy")
            result = fn()
            if monotonic() >= self.deadline:
                raise ApiError("busy")
            return result

        return await self.ctx.compute(guarded)


@dataclass(frozen=True)
class _Pin:
    board: str
    hashes: dict[str, str]


def _pins(db: sqlite3.Connection, ctx: ApiContext, board: str | None, doc: str, *versions: str) -> _Pin:
    visible, params = board_scope_clause(ctx.scope, "d.channel", board)
    sql = f"""SELECT d.channel,v.version,v.sha256 FROM docs d CROSS JOIN doc_versions v ON v.doc_id=d.thread_id
             WHERE d.thread_id=? AND {visible} AND v.version IN (?,?)"""  # noqa: S608
    rows = db.execute(sql, (_id_number(doc, "DOC-"), *params, int(versions[0]), int(versions[-1]))).fetchall()
    hashes = {str(v): h for _, v, h in rows}
    if hashes.keys() != set(versions):
        raise ApiError("not_found")
    return _Pin(rows[0][0], hashes)


def _verify(db: sqlite3.Connection, ctx: ApiContext, doc: str, pin: _Pin) -> None:
    if _pins(db, ctx, pin.board, doc, *pin.hashes) != pin:
        raise ApiError("internal_error")


def _source_bytes(text: str, digest: str) -> bytes:
    data = text.encode("utf-8")
    if len(data) > doc_parser.DOC_SOURCE_BYTES or sha256(data).hexdigest() != digest:
        raise ApiError("internal_error")
    return data


def _raw_link(doc: str, version: str, board: str) -> str:
    return f"/api/v1/docs/{doc}/versions/{version}/raw?" + urlencode({"board": board})


def _encode(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


@router.get(
    "/{doc_id}/versions/{version}/raw", operation_id="getDocRaw", response_class=Response, responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}}
)
async def get_raw(context: OwnerContext, doc_id: DocId, version: Revision, query: _Board) -> Response:
    """Return byte-exact UTF-8 without Markdown normalization."""

    def project(db: sqlite3.Connection) -> bytes:
        src = reads.read_source(db, context.scope, doc_id, version, board=query.board)
        return _source_bytes(src.body, src.sha256)

    return Response(await context.read(project), media_type="text/plain", headers={"X-Content-Type-Options": "nosniff"})


def _references(db: sqlite3.Connection, context: ApiContext, board: str | None, ids: set[str]) -> set[str]:
    found = set[str]()
    visible, params = board_scope_clause(context.scope, "channel", board)
    for prefix, table, key in (("T", "tasks", "id"), ("DOC-", "docs", "thread_id")):
        choices = [int(i[len(prefix) :]) for i in ids if i.startswith(prefix)]
        if choices:
            sql = f"SELECT {key} FROM {table} WHERE {key} IN (SELECT value FROM json_each(?)) AND {visible}"  # noqa: S608
            found.update(prefix + str(row[0]) for row in db.execute(sql, (json.dumps(choices), *params)))
    return found


def _runs(block: doc_parser.Block) -> Iterator[list[doc_parser.Run]]:
    if block["kind"] == "paragraph" or block["kind"] == "quote":
        yield block["runs"]
    elif block["kind"] == "list":
        for item in block["items"]:
            yield item["runs"]


def _parse(src: reads.Source) -> tuple[doc_parser.ParsedBody, set[str]]:
    _source_bytes(src.body, src.sha256)
    parsed = doc_parser.parse(src.body)
    ids = {r["id"] for b in parsed.blocks for rs in _runs(b) for r in rs if r["kind"] == "id"}
    return parsed, ids


def _downgrade(block: doc_parser.Block, hidden: set[str]) -> doc_parser.Block:
    changed = False
    for runs in _runs(block):
        for idx, run in enumerate(runs):
            if run["kind"] == "id" and run["id"] in hidden:
                runs[idx] = doc_parser.TextRun(kind="text", text=run["id"])
                changed = True
    if changed and block["kind"] != "raw_card" and len(_encode(block)) > doc_parser.DOC_BLOCK_BYTES:
        return doc_parser.RawCard(kind="raw_card", original_kind=block["kind"], level=None, label=None, anchor=block["anchor"], source=block["source"])
    return block


def _price_body(parsed: doc_parser.ParsedBody, hidden: set[str], version: str, raw: str) -> bytes:
    if hidden:
        parsed.blocks = [_downgrade(b, hidden) for b in parsed.blocks]
    data = _encode({"version": version, "status": parsed.status, "blocks": parsed.blocks, "raw": raw})
    if len(data) > doc_parser.DOC_BODY_BYTES:
        parsed.status = "raw_only"
        parsed.blocks.clear()
        parsed.extents.clear()
        return _encode({"version": version, "status": "raw_only", "blocks": [], "raw": raw})
    return data


async def _prepare[T](
    ctx: ApiContext, board: str | None, doc: str, version: str | None, project: Callable[[reads.Source, doc_parser.ParsedBody, bytes], T]
) -> tuple[T, _Pin]:
    src = await ctx.read(lambda db: reads.read_source(db, ctx.scope, doc, version, board=board))
    work = _Work(ctx)
    parsed, ids = await work.run(lambda: _parse(src))

    def resolve(db: sqlite3.Connection) -> tuple[_Pin, set[str]]:
        pin = _pins(db, ctx, board, doc, src.version)
        if pin.hashes[src.version] != src.sha256:
            raise ApiError("internal_error")
        return pin, ids - _references(db, ctx, board, ids)

    pin, hidden = await ctx.read(resolve)

    def finish() -> T:
        data = _price_body(parsed, hidden, src.version, _raw_link(doc, src.version, pin.board))
        return project(src, parsed, data)

    return await work.run(finish), pin


@router.get("/{doc_id}/versions/{version}/body", operation_id="getDocBody", response_model=DocBody)
async def get_body(context: OwnerContext, doc_id: DocId, version: Revision, query: _Board) -> Response:
    """Read one bounded body with only visible references linkable."""
    body, pin = await _prepare(context, query.board, doc_id, version, lambda _s, _p, data: data)
    await context.read(lambda db: _verify(db, context, doc_id, pin))
    return Response(body, media_type="application/json")


@router.get("/{doc_id}/diff", operation_id="getDocDiff", response_model=DocDiff)
async def get_diff(context: OwnerContext, doc_id: DocId, query: Annotated[DiffQuery, Query()]) -> Response:
    """Compare exact stored LF fields, preserving both original sources."""
    old, new = query.old, query.new

    def pair(db: sqlite3.Connection) -> tuple[str, str, _Pin]:
        a, b = reads.read_pair(db, context.scope, doc_id, old, new, board=query.board)
        return a, b, _pins(db, context, query.board, doc_id, old, new)

    a, b, pin = await context.read(pair)

    def compare() -> bytes:
        _source_bytes(a, pin.hashes[old])
        _source_bytes(b, pin.hashes[new])
        fields = {"from": old, "to": new, "from_raw": _raw_link(doc_id, old, pin.board), "to_raw": _raw_link(doc_id, new, pin.board)}
        result = doc_compare.compare(a, b, envelope_bytes=len(_encode(fields)) - 1)
        return _encode({**fields, **result})

    data = await _Work(context).run(compare)
    await context.read(lambda db: _verify(db, context, doc_id, pin))
    return Response(data, media_type="application/json")


class DocThread(_Projection):
    """Top-level comment in the viewed revision's context."""

    id: CommentId
    version: Revision
    anchor: str | None
    view_anchor: str | None
    anchor_moved: bool
    quote: str | None
    author: str
    text: str
    created_at: datetime
    status: Literal["open", "resolved"]
    reply_count: int


class DocReply(_Projection):
    """Reply on one visible thread."""

    id: CommentId
    author: str
    text: str
    created_at: datetime


class DocMarker(_Projection):
    """Counts for an anchor in its original revision."""

    anchor: str
    open: int
    total: int


class DocThreadPage(Page[DocThread]):
    """Roots in numeric order."""


class DocReplyPage(Page[DocReply]):
    """Replies in numeric order."""


class DocMarkerPage(Page[DocMarker]):
    """Sparse markers in canonical anchor order."""


class ThreadsQuery(BoardPageQuery):
    """Select a viewing revision and optional comment filters."""

    version: Revision | None = None
    status: Literal["open", "resolved"] | None = None
    anchor: Annotated[str, Field(max_length=128, pattern=r"^(?:doc-heading-[a-z0-9]+(?:-[a-z0-9]+)*|p[1-9][0-9]*)$")] | None = None
    root: CommentId | None = None


class RepliesQuery(BoardPageQuery):
    """Replies have a smaller collection limit."""

    limit: int = Field(default=reads.DOC_REPLY_MAX, ge=1, le=reads.DOC_REPLY_MAX)


def _anchors(source: reads.Source, parsed: doc_parser.ParsedBody, _body: bytes) -> reads.AnchorMap:
    return reads.prepare_anchors(source, parsed=parsed)


def _require_thread_seek(db: sqlite3.Connection, doc_id: str, key: str, query: ThreadsQuery, view: reads.AnchorMap) -> None:
    row = db.execute(
        "SELECT status,version,anchor,quote_sha256 FROM doc_comments WHERE id=? AND doc_id=? AND parent_id IS NULL",
        (_id_number(key, "C-"), _id_number(doc_id, "DOC-")),
    ).fetchone()
    if row is None or (query.status is not None and row[0] != query.status):
        raise ApiError("invalid_cursor")
    if query.anchor is not None and (str(row[1]) != view.version or view.canonical.get((row[2], row[3])) != query.anchor):
        raise ApiError("invalid_cursor")


def _require_marker_seek(db: sqlite3.Connection, doc_id: str, key: str, view: reads.AnchorMap) -> None:
    for anchor, digest in view.aliases.get(key, ()):
        if db.execute(
            """SELECT 1 FROM doc_comments INDEXED BY doc_roots_anchor WHERE doc_id=? AND version=? AND anchor=?
               AND quote_sha256=? AND parent_id IS NULL LIMIT 1""",
            (_id_number(doc_id, "DOC-"), int(view.version), anchor, digest),
        ).fetchone():
            return
    raise ApiError("invalid_cursor")


@router.get("/{doc_id}/threads", operation_id="listDocThreads")
async def list_threads(context: OwnerContext, doc_id: DocId, query: Annotated[ThreadsQuery, Query()]) -> DocThreadPage:
    """Read discussion in the requested revision, including pinned and anchored roots."""
    if query.root is not None:
        _id_number(query.root, "C-")
        if any(value is not None for value in (query.status, query.anchor, query.before)):
            raise ApiError("invalid_input")
    if query.anchor is not None and query.version is None:
        raise ApiError("invalid_input")
    view, pin = await _prepare(context, query.board, doc_id, query.version, _anchors)
    key, sign = _cursor(context, "doc_threads", query, doc_id=doc_id, view=view.version, version=query.version, status=query.status, anchor=query.anchor, root=query.root)

    def project(db: sqlite3.Connection) -> DocThreadPage:
        rows = reads.read_threads(
            db,
            context.scope,
            doc_id,
            view,
            board=pin.board,
            version=query.version,
            status=query.status,
            anchor=query.anchor,
            root=query.root,
            before=key,
            limit=query.limit + 1,
        )
        if key is not None:
            _require_thread_seek(db, doc_id, key, query, view)
        return fit_page(
            [DocThread.from_row(x) for x in rows],
            limit=query.limit,
            cursor_for=lambda x: sign(x.id),
            build=lambda items, c: DocThreadPage(items=items, next_cursor=c),
        )

    return await context.read(project)


@router.get("/{doc_id}/threads/{root_id}/replies", operation_id="listDocReplies")
async def list_replies(context: OwnerContext, doc_id: DocId, root_id: CommentId, query: Annotated[RepliesQuery, Query()]) -> DocReplyPage:
    """List replies to a top-level comment."""
    key, sign = _cursor(context, "doc_replies", query, doc_id=doc_id, root=root_id)

    def project(db: sqlite3.Connection) -> DocReplyPage:
        rows = reads.read_replies(db, context.scope, doc_id, root_id, board=query.board, before=key, limit=query.limit + 1)
        if (
            key is not None
            and not db.execute(
                "SELECT 1 FROM doc_comments WHERE id=? AND parent_id=? AND doc_id=?",
                (_id_number(key, "C-"), _id_number(root_id, "C-"), _id_number(doc_id, "DOC-")),
            ).fetchone()
        ):
            raise ApiError("invalid_cursor")
        return fit_page(
            [DocReply.from_row(x) for x in rows],
            limit=query.limit,
            cursor_for=lambda x: sign(x.id),
            build=lambda items, c: DocReplyPage(items=items, next_cursor=c),
        )

    return await context.read(project)


@router.get("/{doc_id}/versions/{version}/markers", operation_id="listDocMarkers")
async def list_markers(context: OwnerContext, doc_id: DocId, version: Revision, query: _Paging) -> DocMarkerPage:
    """List markers from comments originally anchored on this revision."""
    key, sign = _cursor(context, "doc_markers", query, doc_id=doc_id, version=version)
    view, pin = await _prepare(context, query.board, doc_id, version, _anchors)

    def project(db: sqlite3.Connection) -> DocMarkerPage:
        rows = reads.read_markers(db, context.scope, doc_id, version, view, board=pin.board, before=key, limit=query.limit + 1)
        if key is not None:
            _require_marker_seek(db, doc_id, key, view)
        return fit_page(
            [DocMarker.from_row(x) for x in rows],
            limit=query.limit,
            cursor_for=lambda x: sign(x.anchor),
            build=lambda items, c: DocMarkerPage(items=items, next_cursor=c),
        )

    return await context.read(project)
