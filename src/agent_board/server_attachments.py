"""Bound authenticated Unix attachment transfers independently of ordinary requests."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from http import HTTPStatus
import re
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING, BinaryIO, cast
from urllib.parse import quote

from . import BUILD_HEADER, api, attachment_envelope, store_attachments, store_discussion, store_eligibility
from .errors import AttachmentsScopeUnsupported, AttachmentUnavailable, Busy, InvalidInput, NotFound
from .store_common import _id_number
from .store_identity import Session
from .store_threads import route_holder

if TYPE_CHECKING:
    from .server import BoardService, _Handler
    from .server_capacity import ConnectionSlot
    from .store import Store

_TRANSFER_SECONDS = 30.0


@dataclass(slots=True)
class _TransferPermit:
    slots: "TransferSlots"
    principal: str
    released: bool = False

    def release(self) -> None:
        self.slots._release(self)


class TransferSlots:
    """Reserve a bounded transfer per principal until its response or cleanup finishes."""

    def __init__(self, total: int, per_principal: int) -> None:
        self._counts: Counter[str] = Counter()
        self._lock = Lock()
        self._total = total
        self._per_principal = per_principal

    def _release(self, permit: _TransferPermit) -> None:
        with self._lock:
            if permit.released:
                raise ValueError("Transfer permit already released")
            permit.released = True
            self._counts[permit.principal] -= 1
            if not self._counts[permit.principal]:
                del self._counts[permit.principal]

    @contextmanager
    def reserve(self, board: "BoardService", principal: str) -> Iterator[None]:
        """Move a socket worker to a transfer permit until it finishes its response."""
        with self._lock:
            if self._counts.total() >= self._total or self._counts[principal] >= self._per_principal:
                raise Busy("Attachment transfer limit reached")
            self._counts[principal] += 1
        permit = _TransferPermit(self, principal)
        handed_off = False
        try:
            with board._changed:
                slot: ConnectionSlot | None = getattr(board._worker_slot, "current", None)
                if slot is not None:
                    slot.pool.release()
                    slot.pool = permit
                    handed_off = True
            yield
        finally:
            if not handed_off:
                permit.release()


def _preflight(store: "Store", actor: str, path: str) -> None:
    match path.split("/"):
        case ["", "tasks", subject, "post" | "ask"] | ["", "tasks", subject, "review", "verdict"]:
            if subject.startswith(("R", "DOC-")):
                raise AttachmentsScopeUnsupported()
            task = store._select_thread(actor, subject, None, None, None, True)
            if path.endswith("/verdict"):
                store_eligibility.require_reviewer(store._db, actor, task)
        case ["", "questions", question_id, "answer"]:
            if question_id.startswith("DOC-"):
                raise AttachmentsScopeUnsupported()
            task = store._select_thread(actor, None, None, None, question_id, True)
            question = store_discussion.question_row(store, question_id)
            holder = route_holder(store, task["channel"], question)
            store._require_role(actor, question["asker"], holder, store._coordinator(task["channel"]))
        case ["", "docs", *_]:
            raise AttachmentsScopeUnsupported()
        case _:
            raise InvalidInput("Unsupported attachment route")
    if task["kind"] != "task":
        raise AttachmentsScopeUnsupported()


def upload(handler: "_Handler", path: str, size: int) -> dict[str, object]:
    """Stage in the Unix request worker and re-check the session in the mutation lock."""
    store = handler.board.store
    proof = handler._request_proof()
    deadline = monotonic() + _TRANSFER_SECONDS
    with store.authenticated(proof) as agent:
        _preflight(store, agent.name, path)
    with handler.board.upload_slots.reserve(handler.board, proof.handle):
        handler._reader.body_deadline(deadline)
        stream = cast(BinaryIO, handler.rfile)
        try:
            fields, entries = attachment_envelope.read_manifest(stream, size)
            files = attachment_envelope.read_files(stream, entries)
        except TimeoutError:
            raise InvalidInput("Attachment body deadline exceeded") from None
        with store.stage_attachments(files) as prepared:
            with store.authenticated(proof) as agent:
                if monotonic() >= deadline:
                    raise InvalidInput("Attachment body deadline exceeded")
                handler._seen = handler.board.capture_seen(agent.name, proof.handle)
                row = api.dispatch(store, agent, "POST", path, fields, attachments=prepared)
                decorate(store, agent.name, [row])
                return row


def decorate(store: "Store", actor: str, rows: list[dict[str, object]]) -> None:
    """Add metadata only to returned events whose parents the agent can still read."""
    numbered = {_id_number(event_id, "e-"): row for row in rows if isinstance(event_id := row.get("id"), str)
                and re.fullmatch(r"e-[1-9][0-9]{0,18}", event_id)}
    if not numbered:
        return
    with store._read():
        for number, files in store_attachments.metadata(store._db, list(numbered)).items():
            try:
                store._authorize_event(actor, number)
            except NotFound:
                continue
            numbered[number]["attachments"] = [asdict(item) for item in files]


def decorate_page(store: "Store", actor: str, page: dict[str, object]) -> dict[str, object]:
    """Decorate ordinary or stream-cursor inbox pages while preserving their structure."""
    entries = page.get("entries")
    if isinstance(entries, list):
        rows = []
        for entry in entries:
            if isinstance(entry, dict):
                event = entry.get("event", entry)
                if isinstance(event, dict):
                    rows.append(event)
        decorate(store, actor, rows)
    return page


def download(handler: "_Handler", proof: Session, attachment_id: str) -> None:
    """Verify in a request worker and stream against the authenticated window."""
    store = handler.board.store
    with store.authenticated(proof) as agent:
        actor = agent.name
    with handler.board.download_slots.reserve(handler.board, actor):
        deadline = monotonic() + _TRANSFER_SECONDS
        meta, stream = store.open_attachment(actor, attachment_id)
        with stream:
            with store.authenticated(proof):
                row = store_attachments._lookup_attachment(store._db, attachment_id)
                store._authorize_event(actor, row["event_id"])
                if row["pruned_at"] is not None:
                    raise AttachmentUnavailable()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise Busy("Attachment verification deadline exceeded")
                handler._seen = handler.board.capture_seen(actor, proof.handle)
            fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", meta.filename)
            handler.connection.settimeout(min(5.0, remaining))
            handler.send_response(HTTPStatus.OK)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Content-Length", str(meta.byte_size))
            handler.send_header("Content-Disposition", f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(meta.filename, safe="")}""")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Referrer-Policy", "no-referrer")
            handler.send_header(BUILD_HEADER, handler.board.build_id)
            handler.end_headers()
            while chunk := stream.read(64 * 1024):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                handler.connection.settimeout(min(5.0, remaining))
                handler.wfile.write(chunk)


def prune(handler: "_Handler", fields: dict[str, object]) -> dict[str, object]:
    """Preview or confirm an owner-authorized bounded page."""
    task, confirm, cursor = fields.get("task"), fields.get("confirm"), fields.get("cursor", [0, 0])
    if (fields.keys() - {"task", "confirm", "cursor"} or not isinstance(task, str)
            or (confirm is not None and not isinstance(confirm, str))
            or not isinstance(cursor, list) or len(cursor) != 2 or any(type(value) is not int for value in cursor)):
        raise InvalidInput()
    actor = handler.board.auth.owner_for_proof(handler._owner_token())
    plan = handler.board.store.prune_attachments(actor.name, task, cursor=(cursor[0], cursor[1]), confirm=confirm)
    return asdict(plan)
