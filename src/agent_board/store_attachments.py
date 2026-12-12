"""Transactional attachment references and byte reads scoped to their parent event."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import json
import logging
import os
import sqlite3
import time
from typing import TYPE_CHECKING, BinaryIO, Literal

from .attachment_files import BlobFiles, StagedBlob, SweepResult
from .attachment_types import normalize_filename
from .errors import (AttachmentQuotaExceeded, AttachmentsScopeUnsupported, AttachmentTooLarge,
                     AttachmentUnavailable, CauseReused, InvalidInput, NotAllowed, NotFound)
from .store_common import MAX_PAGE_SIZE, _id_number
from .store_records import Event

if TYPE_CHECKING:
    from .store import Store
    from .store_threads import BoardScope

MAX_EVENT_BYTES = 25_000_000
MAX_FILES = 5
MAX_BOARD_REFS = 10_000


def configured_byte_quota() -> int:
    """Return the per-board byte allowance, refusing invalid service configuration."""
    raw = os.environ.get("BOARD_ATTACHMENT_QUOTA_BYTES", "1000000000")
    if len(raw) <= 24 and raw.isascii() and raw.isdecimal():
        value = int(raw)
        if 0 < value <= 100_000_000_000:
            return value
    raise InvalidInput("Invalid BOARD_ATTACHMENT_QUOTA_BYTES")


@dataclass(frozen=True, slots=True)
class Attachment:
    """Public metadata for one occurrence of an attachment on a task event."""

    id: str
    filename: str
    media_type: str
    byte_size: int
    availability: Literal["available", "pruned"]


@dataclass(frozen=True, slots=True)
class Prepared:
    """An internal attachment snapshot held by the calling staging context."""

    filename: str
    media_type: str
    blob: StagedBlob


@contextmanager
def stage_attachments(store: "Store", files: Sequence[tuple[str, bytes]]) -> Iterator[tuple[Prepared, ...]]:
    """Validate a bounded batch before entering the event write transaction."""
    from .attachment_types import classify

    if len(files) > MAX_FILES or sum(len(body) for _, body in files) > MAX_EVENT_BYTES:
        raise AttachmentTooLarge("Attachment bundle too large")
    with ExitStack() as stack:
        result = []
        for filename, body in files:
            name, media = classify(filename, body)
            blob = stack.enter_context(store.blobs.stage(body))
            result.append(Prepared(name, media, blob))
        yield tuple(result)


def replay(store: "Store", event: Event, files: Sequence[Prepared]) -> Event:
    """Refuse a replay whose ordered names, types or contents have changed."""
    if files and event.task_id is None:
        raise AttachmentsScopeUnsupported("Attachments require a task")
    recorded = store._db.execute(
        "SELECT filename,media_type,byte_size,sha256 FROM attachments WHERE event_id=? ORDER BY ordinal",
        (_id_number(event.id, "e-"),),
    )
    if [tuple(row) for row in recorded] != [(normalize_filename(f.filename), f.media_type, f.blob.byte_size, f.blob.digest) for f in files]:
        raise CauseReused(why="cause_payload_differs")
    return event


def attach(store: "Store", task: sqlite3.Row, event: Event, files: Sequence[Prepared]) -> None:
    """Publish blobs and charge references within the parent event's write transaction."""
    if not files:
        return
    if task["kind"] != "task":
        raise AttachmentsScopeUnsupported("Attachments require a task")
    total = sum(f.blob.byte_size for f in files)
    if len(files) > MAX_FILES or total > MAX_EVENT_BYTES:
        raise AttachmentTooLarge("Attachment bundle too large")
    db = store._db
    channel = task["channel"]
    db.execute("INSERT OR IGNORE INTO attachment_board_usage VALUES (?,0,0)", (channel,))
    updated = db.execute(
        """UPDATE attachment_board_usage SET live_bytes=live_bytes+?,live_count=live_count+?
           WHERE channel=? AND live_bytes+?<=? AND live_count+?<=?""",
        (total, len(files), channel, total, store.attachment_quota_bytes, len(files), MAX_BOARD_REFS),
    )
    if not updated.rowcount:
        raise AttachmentQuotaExceeded("Board attachment quota exceeded")
    number = _id_number(event.id, "e-")
    for ordinal, f in enumerate(files, start=1):
        filename = normalize_filename(f.filename)
        store.blobs.publish(f.blob)
        db.execute("""INSERT INTO attachments(event_id,ordinal,filename,media_type,byte_size,sha256)
                    VALUES(?,?,?,?,?,?)""", (number, ordinal, filename, f.media_type, f.blob.byte_size, f.blob.digest))


def metadata(db: sqlite3.Connection, authorized_event_ids: Sequence[int]) -> dict[int, list[Attachment]]:
    """Load metadata for one bounded page the caller has already authorized."""
    if len(authorized_event_ids) > MAX_PAGE_SIZE:
        raise InvalidInput("Attachment metadata page too large")
    rows = db.execute("""SELECT event_id,id,filename,media_type,byte_size,pruned_at FROM attachments
        WHERE event_id IN (SELECT value FROM json_each(?)) ORDER BY event_id,ordinal""", (json.dumps(authorized_event_ids),))
    result: dict[int, list[Attachment]] = {}
    for row in rows:
        state: Literal["available", "pruned"] = "available" if row["pruned_at"] is None else "pruned"
        item = Attachment(f"a-{row['id']}", row["filename"], row["media_type"], row["byte_size"], state)
        result.setdefault(row["event_id"], []).append(item)
    return result


def attachment_metadata(store: "Store", actor: str, event_id: str) -> list[Attachment]:
    """Authorize the parent event before returning its ordered file metadata."""
    with store._read():
        store._agent(actor)
        number = _id_number(event_id, "e-")
        store._authorize_event(actor, number)
        return metadata(store._db, [number]).get(number, [])


def _lookup_attachment(db: sqlite3.Connection, attachment_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        """SELECT a.*,t.channel FROM attachments a JOIN events e ON e.id=a.event_id
           JOIN threads t ON t.id=e.thread_id WHERE a.id=? AND t.kind='task'""",
        (_id_number(attachment_id, "a-"),),
    ).fetchone()
    if row is None:
        raise NotFound("Unknown attachment")
    return row


def _open_record(blobs: BlobFiles, row: sqlite3.Row) -> tuple[Attachment, BinaryIO]:
    if row["pruned_at"] is not None:
        raise AttachmentUnavailable("Attachment unavailable")
    meta = Attachment(f"a-{row['id']}", row["filename"], row["media_type"], row["byte_size"], "available")
    return meta, blobs.open_descriptor(row["sha256"], row["byte_size"])


def scoped_attachment_row(
    db: sqlite3.Connection, scope: "BoardScope", attachment_id: str,
) -> sqlite3.Row:
    """Authorize a scoped attachment reference with the parent task's visibility."""
    from .store_threads import Boards

    row = _lookup_attachment(db, attachment_id)
    if isinstance(scope, Boards) and row["channel"] not in scope.channels:
        raise NotFound("Unknown attachment")
    return row


def open_scoped_attachment_descriptor(
    db: sqlite3.Connection, blobs: BlobFiles, scope: "BoardScope", attachment_id: str,
) -> tuple[Attachment, BinaryIO, bytes]:
    """Open the authorized descriptor and return its expected digest for verification."""
    row = scoped_attachment_row(db, scope, attachment_id)
    meta, stream = _open_record(blobs, row)
    return meta, stream, row["sha256"]


def open_scoped_attachment(
    db: sqlite3.Connection, blobs: BlobFiles, scope: "BoardScope", attachment_id: str,
) -> tuple[Attachment, BinaryIO]:
    """Open and verify bytes within an authenticated owner's task-event snapshot."""
    meta, stream, digest = open_scoped_attachment_descriptor(db, blobs, scope, attachment_id)
    return meta, blobs.verify(stream, digest)


def open_attachment_record(store: "Store", actor: str, attachment_id: str) -> tuple[Attachment, BinaryIO]:
    """Authorize the parent event, then open the same file described by the metadata."""
    with ExitStack() as pending:
        with store._read():
            store._agent(actor)
            row = _lookup_attachment(store._db, attachment_id)
            try:
                store._authorize_event(actor, row["event_id"])
            except NotFound as error:
                raise NotFound("Unknown attachment") from error
            meta, stream = _open_record(store.blobs, row)
            pending.callback(stream.close)
        store.blobs.verify(stream, row["sha256"])
        pending.pop_all()
        return meta, stream



@dataclass(frozen=True, slots=True)
class PrunePlan:
    """A bounded preview; continue from next_cursor after inspecting this window."""

    references: tuple[str, ...]
    logical_bytes: int
    token: str
    next_cursor: tuple[int, int] | None


def _prune_page(db: sqlite3.Connection, task: int, now: float, cursor: tuple[int, int]) -> tuple[list[sqlite3.Row], tuple[int, int] | None]:
    cutoff = now - 30 * 86400
    closed = db.execute(
        """SELECT e.created_at FROM tasks t JOIN events e ON e.thread_id=t.id
           WHERE t.id=? AND t.state IN ('done','cancelled') AND e.type IN ('task.done','task.cancel')
           ORDER BY e.id DESC LIMIT 1""", (task,),
    ).fetchone()
    if closed is None or closed[0] > cutoff:
        return [], None
    last_event, last_ordinal = cursor
    events = db.execute(
        "SELECT id,created_at FROM events WHERE thread_id=? AND id>=? ORDER BY id LIMIT 51",
        (task, last_event),
    ).fetchall()
    eligible = [row[0] for row in events[:50] if row[1] <= cutoff]
    after = (events[50][0], 0) if len(events) > 50 else None
    references = db.execute("""SELECT id,event_id,ordinal,byte_size,sha256 FROM attachments
        WHERE event_id IN (SELECT value FROM json_each(?)) AND (event_id,ordinal)>(?,?)
        AND pruned_at IS NULL ORDER BY event_id,ordinal LIMIT 51""",
        (json.dumps(eligible), last_event, last_ordinal)).fetchall()
    if len(references) > 50:
        return references[:50], (references[49]["event_id"], references[49]["ordinal"])
    return references, after


def prune_attachments(
    store: "Store", actor: str, task_id: str, *, cursor: tuple[int, int] = (0, 0), confirm: str | None = None,
) -> PrunePlan:
    """Preview or confirm a window of aged attachments on one terminal task as owner."""
    from hashlib import sha256

    if not store._is_host(actor):
        raise NotAllowed("Only the owner may prune attachments")
    if (len(cursor) != 2 or any(type(value) is not int or not 0 <= value < 2**63 for value in cursor)
            or cursor[1] > MAX_FILES):
        raise InvalidInput("Invalid attachment prune cursor")
    number = _id_number(task_id, "T")
    with (store._read() if confirm is None else store._write()) as now:
        task = store._task(number)
        rows, after = _prune_page(store._db, number, now, cursor)
        ids = [row["id"] for row in rows]
        total = sum(row["byte_size"] for row in rows)
        token = sha256(json.dumps([task_id, cursor, ids, after]).encode()).hexdigest()
        plan = PrunePlan(tuple(f"a-{i}" for i in ids), total, token, after)
        if confirm is None:
            return plan
        if confirm != plan.token:
            raise InvalidInput("Attachment prune plan changed")
        if rows:
            store._db.execute(
                "UPDATE attachments SET pruned_at=? WHERE id IN (SELECT value FROM json_each(?))",
                (now, json.dumps(ids)),
            )
            store._db.execute(
                "UPDATE attachment_board_usage SET live_bytes=live_bytes-?,live_count=live_count-? WHERE channel=?",
                (total, len(ids), task["channel"]),
            )
    if rows:
        with store._write():
            for digest in {row["sha256"] for row in rows}:
                if not _referenced(store._db, digest):
                    store.blobs.remove(digest)
    sweep_attachment_orphans(store)
    return plan


def _referenced(db: sqlite3.Connection, digest: bytes) -> bool:
    return db.execute("SELECT 1 FROM attachments WHERE sha256=? AND pruned_at IS NULL LIMIT 1", (digest,)).fetchone() is not None


def sweep_attachment_orphans(store: "Store") -> SweepResult:
    """Remove aged unreferenced objects, serialized with attachment publication."""
    with store._write() as now:
        return store.blobs.cleanup(
            staging=False, eligible=lambda key: not _referenced(store._db, bytes.fromhex(key)), cutoff=now - 86400,
        )


def clean_attachment_staging(store: "Store") -> SweepResult:
    """Remove files from a previous process under the caller's exclusive startup lock."""
    with store._lock:
        return store.blobs.cleanup(staging=True, eligible=lambda _: True, cutoff=float("inf"))


def attachment_startup_maintenance(
    store: "Store", *, monotonic: Callable[[], float] = time.monotonic,
) -> SweepResult:
    """Sweep abandoned staging and aged orphans under exclusive server ownership."""
    deadline = monotonic() + 2.0
    examined = removed = 0
    for staging in (True, False):
        while examined < 20_000 and monotonic() < deadline:
            with store._write() as now:
                batch = store.blobs.cleanup(
                    staging=staging, eligible=(lambda _: True) if staging else (lambda key: not _referenced(store._db, bytes.fromhex(key))),
                    cutoff=float("inf") if staging else now - 86400, limit=min(50, 20_000 - examined),
                    has_time=lambda: monotonic() < deadline,
                )
            examined += batch.examined
            removed += batch.removed
            if batch.complete:
                break
        else:
            logging.getLogger(__name__).info("attachment_cleanup_incomplete examined=%d removed=%d", examined, removed)
            return SweepResult(examined, removed, False)
    return SweepResult(examined, removed, True)
