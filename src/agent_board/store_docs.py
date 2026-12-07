"""Immutable Markdown versions, anchored discussion and version-specific review."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
import re
import sqlite3
from typing import TYPE_CHECKING

from . import doc_parser, store_repo
from .errors import BoardError, InvalidInput, InvalidTransition, NotAllowed, NotFound, StaleVerdict, TooLarge
from .store_common import _check_message, _check_text, _id_number, _limit, _new_id
from .store_roles import membership
from .store_records import Event, EventValue

if TYPE_CHECKING:
    from .store import Store

MAX_BODY_BYTES = 256 * 1024
MAX_REASON_BYTES = 200
MAX_DIFF_BYTES = 512 * 1024
MAX_DIFF_LINES = 20_000
MAX_DIFF_PAIRS = 4_000_000
_META = "version,base_version,author,reason,cause,created_at,sha256,source,repo,path,commit_sha"
_SUMMARY = """SELECT d.*,v.created_at AS updated_at,v.author FROM docs d
    JOIN doc_versions v ON v.doc_id=d.thread_id AND v.version=d.current_version"""
_STATUSES = ("draft", "in_review", "approved", "superseded")


class DocConflict(BoardError):
    """Another version has replaced the supplied base."""

    code = "doc_conflict"


class NoChange(BoardError):
    """The proposed body is identical to the current version."""

    code = "no_change"


@dataclass(frozen=True, slots=True)
class DocSummary:
    """Current document metadata without its body."""

    id: str
    title: str
    board: str
    space: str | None
    status: str
    current_version: int
    approved_version: int | None
    updated_at: float
    open_comments: int
    review_version: int | None
    reviewer: str | None


@dataclass(frozen=True, slots=True)
class DocVersion:
    """Provenance of one immutable snapshot."""

    version: int
    base_version: int | None
    author: str
    reason: str
    cause: str | None
    created_at: float
    sha256: str
    source: str
    repo: str | None
    path: str | None
    commit_sha: str | None


@dataclass(frozen=True, slots=True)
class DocComment:
    """One comment with anchor freshness evaluated against the latest document."""

    id: str
    version: int
    anchor: str | None
    quote: str | None
    parent_id: str | None
    author: str
    text: str
    created_at: float
    status: str
    outdated: bool


@dataclass(frozen=True, slots=True)
class DocRead:
    """A selected body with current metadata and the first discussion page."""

    summary: DocSummary
    version: DocVersion
    body: str
    comments: list[DocComment]


def _member(store: "Store", actor: str, board: str) -> None:
    store._agent(actor)
    if actor != "owner" and membership(store._db, board, actor) is None:
        raise NotAllowed("Document requires board membership")


def _doc(store: "Store", actor: str, doc_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = store._db.execute(_SUMMARY + " WHERE d.thread_id=?", (_id_number(doc_id, "DOC-"),)).fetchone()
    store._agent(actor)
    if row is None or (actor != "owner" and membership(store._db, row["channel"], actor) is None):
        raise NotFound("Unknown document")
    return row


def _summary(row: sqlite3.Row) -> DocSummary:
    return DocSummary(
        f"DOC-{row['thread_id']}",
        row["title"],
        row["channel"],
        row["space"],
        row["status"],
        row["current_version"],
        row["approved_version"],
        row["updated_at"],
        row["open_comments"],
        row["review_version"],
        row["reviewer"],
    )


def _positive(version: int) -> int:
    if type(version) is not int or not 0 < version <= 2**63 - 1:
        raise InvalidInput("Version must be a positive integer")
    return version


def _version(store: "Store", number: int, version: int, *, for_restore: bool = False) -> sqlite3.Row:
    fields = "body,coalesce(source_author,author) AS source_author" if for_restore else f"{_META},body"
    row: sqlite3.Row | None = store._db.execute(
        f"SELECT {fields} FROM doc_versions WHERE doc_id=? AND version=?",
        (number, _positive(version)),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown document version")
    return row


def _event(
    store: "Store",
    number: int,
    actor: str,
    now: float,
    kind: str,
    data: dict[str, EventValue],
    *,
    targets: Sequence[str] = (),
    text: Sequence[str] = (),
    cause: int | None = None,
) -> Event:
    row = store._db.execute("SELECT thread_id AS id, channel, 'doc' AS kind, status AS state FROM docs WHERE thread_id=?", (number,)).fetchone()
    return store._append(row, kind, actor, now, {"doc_id": f"DOC-{number}", **data}, targets=targets, text=text, cause=cause)


def _binding(store: "Store", board: str) -> tuple[str, str]:
    row = store._db.execute("SELECT repo,git_dir FROM channels WHERE channel=?", (board,)).fetchone()
    if row is None or not row[0] or not row[1]:
        raise InvalidInput("Document requires a bound repository")
    return row[0], row[1]


def _prepare(
    store: "Store", actor: str, board: str | None, doc_id: str | None, body: str | None, path: str | None, commit_sha: str | None
) -> tuple[str, store_repo.DocSnapshot | None]:
    if body is not None and path is None and commit_sha is None:
        return body, None
    if body is not None or path is None or commit_sha is None:
        raise InvalidInput("Supply a body or a repository path and commit")
    with store._read():
        if board is not None:
            _member(store, actor, board)
        else:
            board = str(_doc(store, actor, doc_id or "")["channel"])
        repo, git_dir = _binding(store, board)
    snapshot = store_repo.read_doc_snapshot(repo, git_dir, path, commit_sha, limit=MAX_BODY_BYTES)
    return snapshot.body, snapshot


def _save(
    store: "Store",
    actor: str,
    number: int,
    board: str,
    now: float,
    kind: str,
    version: int,
    body: str,
    reason: str,
    cause: str | None,
    source: str,
    snapshot: store_repo.DocSnapshot | None = None,
    *,
    source_author: str | None = None,
) -> Event:
    _check_text(body, limit=MAX_BODY_BYTES)
    _check_message(reason, limit=MAX_REASON_BYTES)
    if cause is not None:
        match = re.fullmatch(r"(T|Q-|D-|DOC-|C-|e-)([1-9][0-9]{0,18})", cause)
        if not match:
            raise InvalidInput("Expected a typed cause identifier")
        _id_number(cause, match[1])
    repo = path = commit_sha = None
    if snapshot is not None:
        if _binding(store, board) != (snapshot.repo, snapshot.git_dir):
            raise InvalidInput("Repository binding changed")
        source, repo, path, commit_sha = "repo", snapshot.repo, snapshot.path, snapshot.commit_sha
    digest = sha256(body.encode()).hexdigest()
    base = version - 1 if version > 1 else None
    if base is not None:
        old = store._db.execute("SELECT sha256 FROM doc_versions WHERE doc_id=? AND version=?", (number, base)).fetchone()
        if digest == old[0]:
            raise NoChange()
        store._db.execute(
            """UPDATE docs SET current_version=?,status='draft',review_version=NULL,reviewer=NULL,
            review_request_id=NULL WHERE thread_id=?""",
            (version, number),
        )
    event = _event(store, number, actor, now, kind, {"version": version, "reason": reason, "cause": cause}, text=(reason,))
    store._db.execute(
        """INSERT INTO doc_versions(doc_id,channel,version,base_version,author,reason,cause,created_at,body,
            sha256,source,repo,path,commit_sha,source_author,event_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (number, board, version, base, actor, reason, cause, now, body, digest, source, repo, path, commit_sha, source_author, _id_number(event.id, "e-")),
    )
    return event


def create(
    store: "Store",
    actor: str,
    board: str,
    title: str,
    body: str | None,
    reason: str,
    *,
    space: str | None = None,
    cause: str | None = None,
    path: str | None = None,
    commit_sha: str | None = None,
) -> Event:
    """Create a draft and its initial snapshot in one transaction."""
    body, snapshot = _prepare(store, actor, board, None, body, path, commit_sha)
    _check_message(title)
    if space is not None:
        _check_message(space)
    with store._write() as now:
        _member(store, actor, board)
        if store._db.execute("SELECT 1 FROM channels WHERE channel=?", (board,)).fetchone() is None:
            raise NotFound("Unknown board")
        number = _new_id(store._db.execute("INSERT INTO threads(channel,kind) VALUES(?,'doc')", (board,)))
        store._db.execute("INSERT INTO docs(thread_id,channel,title,space,current_version) VALUES(?,?,?,?,1)", (number, board, title, space))
        return _save(store, actor, number, board, now, "doc.create", 1, body, reason, cause, "upload", snapshot)


@contextmanager
def _edit(store: "Store", actor: str, doc_id: str, base: int) -> Iterator[tuple[sqlite3.Row, float]]:
    _positive(base)
    with store._write() as now:
        row = _doc(store, actor, doc_id)
        current = row["current_version"]
        if base == current:
            yield row, now
            return
        old = _version(store, row["thread_id"], base)["body"]
        new = _version(store, row["thread_id"], current)["body"]
    # Release the write lock before computing the conflict response.
    try:
        delta = _delta(base, current, old, new)
    except TooLarge:
        delta = "too_large"
    raise DocConflict(base=base, current_version=current, diff=delta)


def update(
    store: "Store", actor: str, doc_id: str, body: str | None, base: int, reason: str, *, cause: str | None = None, path: str | None = None, commit_sha: str | None = None
) -> Event:
    """Append a version if base still identifies the current body."""
    body, snapshot = _prepare(store, actor, None, doc_id, body, path, commit_sha)
    with _edit(store, actor, doc_id, base) as (row, now):
        return _save(store, actor, row["thread_id"], row["channel"], now, "doc.update", base + 1, body, reason, cause, "upload", snapshot)


def restore(store: "Store", actor: str, doc_id: str, version: int, base: int) -> Event:
    """Copy a historical body into a new version using optimistic concurrency."""
    with _edit(store, actor, doc_id, base) as (row, now):
        number = row["thread_id"]
        original = _version(store, number, version, for_restore=True)
        return _save(
            store,
            actor,
            number,
            row["channel"],
            now,
            "doc.restore",
            base + 1,
            original["body"],
            f"Restore v{version}",
            None,
            "restore",
            source_author=original["source_author"],
        )


def read(store: "Store", actor: str, doc_id: str, *, version: int | None = None) -> DocRead:
    """Read one body alongside current metadata from one snapshot."""
    with store._read():
        row = _doc(store, actor, doc_id)
        selected = _version(store, row["thread_id"], row["current_version"] if version is None else version)
        return DocRead(_summary(row), DocVersion(*selected[:-1]), selected["body"], _comments(store, row))


def versions(store: "Store", actor: str, doc_id: str, *, before: int | None = None, limit: int = 50) -> list[DocVersion]:
    """Read version metadata newest first, excluding the supplied cursor."""
    with store._read():
        row = _doc(store, actor, doc_id)
        ceiling = row["current_version"] if before is None else _positive(before) - 1
        return [
            DocVersion(*record)
            for record in store._db.execute(
                f"SELECT {_META} FROM doc_versions WHERE doc_id=? AND version<=? ORDER BY version DESC LIMIT ?",
                (row["thread_id"], ceiling, _limit(limit)),
            )
        ]


def list_docs(store: "Store", actor: str, *, board: str | None = None, status: str | None = None, before: str | None = None, limit: int = 50) -> list[DocSummary]:
    """Seek a descending page of visible documents by thread identifier."""
    if status is not None and status not in _STATUSES:
        raise InvalidInput("Unknown document status")
    size = _limit(limit)
    ceiling = _id_number(before, "DOC-") - 1 if before is not None else 2**63 - 1
    with store._read():
        agent = store._agent(actor)
        scopes: Sequence[str | None] = (None,)
        if board is None and actor != "owner":
            scopes = [ch for ch in set(agent.channels) if membership(store._db, ch, actor) is not None]
        if board is not None:
            _member(store, actor, board)
            scopes = (board,)
        result: list[sqlite3.Row] = []
        for scope in scopes:
            clauses = ["d.thread_id<=?"]
            args: list[int | str] = [ceiling]
            if scope is not None:
                clauses.append("d.channel=?")
                args.append(scope)
            if status is not None:
                clauses.append("d.status=?")
                args.append(status)
            query = _SUMMARY + " WHERE " + " AND ".join(clauses) + " ORDER BY d.thread_id DESC LIMIT ?"
            result.extend(store._db.execute(query, (*args, size)))
            result.sort(key=lambda row: row["thread_id"], reverse=True)
            del result[size:]
        return [_summary(row) for row in result]


def _lines(body: str) -> list[str]:
    if not body:
        return []
    if body.count("\n") + (not body.endswith("\n")) > MAX_DIFF_LINES:
        raise TooLarge("Too many diff lines")
    *lines, last = body.split("\n")
    return [line + "\n" for line in lines] + ([last] if last else [])


def _delta(start: int, end: int, old: str, new: str) -> str:
    left, right = _lines(old), _lines(new)
    if len(left) * len(right) > MAX_DIFF_PAIRS:
        raise TooLarge("Diff comparison budget exceeded")
    parts = []
    size = 0
    count = 0
    for line in unified_diff(left, right, fromfile=f"v{start}", tofile=f"v{end}"):
        if not line.endswith("\n"):
            line += "\n\\ No newline at end of file\n"
        size += len(line.encode())
        count += line.count("\n")
        if size > MAX_DIFF_BYTES or count > MAX_DIFF_LINES:
            raise TooLarge("Diff output exceeds its limit")
        parts.append(line)
    return "".join(parts)


def diff(store: "Store", actor: str, doc_id: str, from_version: int, to_version: int) -> str:
    """Return the bounded unified diff of two immutable bodies."""
    with store._read():
        row = _doc(store, actor, doc_id)
        old = _version(store, row["thread_id"], from_version)["body"]
        new = _version(store, row["thread_id"], to_version)["body"]
    return _delta(from_version, to_version, old, new)


def _quotes(body: str, keys: set[str]) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    duplicate: set[str] = set()
    for block in doc_parser.legacy_blocks(body):
        key, text = block.key, block.text
        if key in keys:
            if key in result:
                duplicate.add(key)
            else:
                result[key] = (text[:512], sha256(text.encode()).hexdigest())
    for key in duplicate:
        del result[key]
    return result


def _comment(store: "Store", identifier: str, number: int | None = None) -> sqlite3.Row:
    row: sqlite3.Row | None = store._db.execute("SELECT * FROM doc_comments WHERE id=?", (_id_number(identifier, "C-"),)).fetchone()
    if row is None or (number is not None and row["doc_id"] != number):
        raise NotFound("Unknown comment")
    return row


def comment(store: "Store", actor: str, doc_id: str, text: str, *, at: str | None = None, reply: str | None = None) -> Event:
    """Post a comment on the current version, optionally under one open root."""
    _check_message(text)
    if at is not None:
        _check_message(at)
    with store._write() as now:
        row = _doc(store, actor, doc_id)
        number, version = row["thread_id"], row["current_version"]
        targets = [row["author"]]
        if row["reviewer"]:
            targets.append(row["reviewer"])
        parent = quote = digest = None
        if reply is not None:
            root = _comment(store, reply, number)
            if root["parent_id"] is not None or root["status"] != "open":
                raise InvalidInput("Replies require an open top-level comment")
            parent = root["id"]
            targets.append(root["author"])
        if at is not None:
            match = _quotes(_version(store, number, version)["body"], {at}).get(at)
            if match is None:
                raise InvalidInput("Unknown or ambiguous document anchor")
            quote, digest = match
        # Reserve the comment id under BEGIN IMMEDIATE to include it in the
        # immutable event while retaining the NOT NULL event foreign key.
        identifier = store._db.execute("SELECT COALESCE(MAX(id),0)+1 FROM doc_comments").fetchone()[0]
        event = _event(
            store,
            number,
            actor,
            now,
            "doc.comment",
            {"version": version, "comment_id": f"C-{identifier}", "text": text, "anchor": at, "parent_id": reply},
            text=(text,),
            targets=targets,
        )
        store._db.execute(
            """INSERT INTO doc_comments(id,doc_id,channel,version,anchor,quote,quote_sha256,parent_id,author,event_id)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (identifier, number, row["channel"], version, at, quote, digest, parent, actor, _id_number(event.id, "e-")),
        )
        if parent is None:
            store._db.execute("UPDATE docs SET open_comments=open_comments+1 WHERE thread_id=?", (number,))
        return event


def _comments(store: "Store", row: sqlite3.Row, parent: str | None = None, after: str | None = None, limit: int = 50) -> list[DocComment]:
    number, current = row["thread_id"], row["current_version"]
    cursor = _id_number(after, "C-") if after is not None else 0
    size = _limit(limit)
    if parent is None:
        clause, scope = "c.parent_id IS NULL AND c.status='open' AND c.doc_id=?", number
        index = "doc_comments_top"
    else:
        scope = _comment(store, parent, number)["id"]
        clause = "c.parent_id=?"
        index = "doc_comments_replies"
        size = min(size, 20)
    rows = store._db.execute(
        f"""SELECT c.*,e.created_at,json_extract(e.data,'$.text') AS text
            FROM doc_comments c INDEXED BY {index} JOIN events e ON e.id=c.event_id
            WHERE {clause} AND c.id>? ORDER BY c.id LIMIT ?""",
        (scope, cursor, size),
    ).fetchall()
    keys = {c["anchor"] for c in rows if c["version"] != current and c["anchor"] is not None}
    quotes = _quotes(_version(store, number, current)["body"], keys) if keys else {}
    return [
        DocComment(
            f"C-{c['id']}",
            c["version"],
            c["anchor"],
            c["quote"],
            parent,
            c["author"],
            c["text"],
            c["created_at"],
            c["status"],
            c["anchor"] in keys and quotes.get(c["anchor"]) != (c["quote"], c["quote_sha256"]),
        )
        for c in rows
    ]


def comments(store: "Store", actor: str, doc_id: str, *, parent: str | None = None, after: str | None = None, limit: int = 50) -> list[DocComment]:
    """Seek up to 50 open top-level comments or 20 replies to a named comment."""
    with store._read():
        return _comments(store, _doc(store, actor, doc_id), parent, after, limit)


def resolve(store: "Store", actor: str, comment_id: str) -> Event:
    """Resolve a comment as its author, current writer, version reviewer or lead."""
    with store._write() as now:
        c = _comment(store, comment_id)
        number = c["doc_id"]
        row = _doc(store, actor, f"DOC-{number}")
        slot = store._db.execute(
            """SELECT json_extract(data,'$.reviewer') FROM events
               WHERE thread_id=? AND type='doc.review.request' AND json_extract(data,'$.version')=?
               ORDER BY id DESC LIMIT 1""",
            (number, c["version"]),
        ).fetchone()
        if actor not in (c["author"], row["author"], store._coordinator(row["channel"]), slot[0] if slot else None):
            raise NotAllowed()
        if c["status"] != "open":
            raise InvalidTransition("Comment is already resolved")
        store._db.execute("UPDATE doc_comments SET status='resolved',resolved_by=?,resolved_at=? WHERE id=?", (actor, now, c["id"]))
        if c["parent_id"] is None:
            store._db.execute("UPDATE docs SET open_comments=open_comments-1 WHERE thread_id=?", (number,))
        return _event(store, number, actor, now, "doc.resolve", {"version": c["version"], "comment_id": comment_id}, targets=[c["author"]], cause=c["event_id"])


def _independent(store: "Store", row: sqlite3.Row, reviewer: str) -> None:
    _member(store, reviewer, row["channel"])
    if reviewer == "owner" or store._agent(reviewer).model == store._agent(row["author"]).model:
        raise NotAllowed("Reviewer kind must differ from version author", reason="reviewer_kind")
    if (
        store._db.execute(
            """SELECT 1 FROM doc_versions WHERE doc_id=:doc AND author=:reviewer AND version>:approved
           UNION ALL
           SELECT 1 FROM doc_versions WHERE doc_id=:doc AND source_author=:reviewer AND version>:approved
           LIMIT 1""",
            {"doc": row["thread_id"], "reviewer": reviewer, "approved": row["approved_version"] or 0},
        ).fetchone()
        is not None
    ):
        raise NotAllowed("Reviewer authored a version after the last approval")


def request_review(store: "Store", actor: str, doc_id: str, version: int, reviewer: str) -> Event:
    """Assign a cross-kind reviewer to an exact current draft version."""
    with store._write() as now:
        row = _doc(store, actor, doc_id)
        number = row["thread_id"]
        if _positive(version) != row["current_version"]:
            raise StaleVerdict()
        if row["status"] != "draft":
            raise InvalidTransition("Only drafts can enter review")
        _independent(store, row, reviewer)
        store._db.execute("UPDATE docs SET status='in_review',review_version=?,reviewer=? WHERE thread_id=?", (version, reviewer, number))
        event = _event(store, number, actor, now, "doc.review.request", {"version": version, "reviewer": reviewer}, targets=[reviewer])
        store._db.execute("UPDATE docs SET review_request_id=? WHERE thread_id=?", (_id_number(event.id, "e-"), number))
        return event


def verdict(store: "Store", actor: str, doc_id: str, version: int, result: str, text: str) -> Event:
    """Record findings or approve the assigned version while it is still current."""
    _check_message(text)
    if result not in ("pass", "findings"):
        raise InvalidInput("Expected pass or findings")
    with store._write() as now:
        row = _doc(store, actor, doc_id)
        number = row["thread_id"]
        if _positive(version) != row["current_version"] or version != row["review_version"] or row["status"] != "in_review" or row["review_request_id"] is None:
            raise StaleVerdict()
        if row["reviewer"] != actor:
            raise NotAllowed()
        _independent(store, row, actor)
        if result == "pass":
            store._db.execute("UPDATE docs SET status='approved',approved_version=? WHERE thread_id=?", (version, number))
        else:
            store._db.execute("UPDATE docs SET status='draft',review_version=NULL,review_request_id=NULL WHERE thread_id=?", (number,))
        return _event(
            store,
            number,
            actor,
            now,
            "doc.review.verdict",
            {"version": version, "result": result, "text": text},
            targets=[row["author"]],
            text=(text,),
            cause=row["review_request_id"],
        )
