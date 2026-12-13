"""Read a file from an authorized task event using a separate bounded lane."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import ExitStack, closing
import hashlib
import logging
import re
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.types import Receive, Scope, Send

from ..attachment_files import MAX_FILE_BYTES
from ..errors import AttachmentUnavailable, InvalidInput, NotFound
from ..store import open_read_connection
from ..store_attachments import Attachment, open_scoped_attachment_descriptor, scoped_attachment_row
from ..store_common import _translate_busy
from ..web_runtime import AttachmentSendDeadline
from .context import ApiContext, AttachmentReads, OwnerContext
from .errors import ApiError, ErrorResponse

router = APIRouter()
_LOG = logging.getLogger(__name__)
_TRANSFER_SECONDS = 30.0
_CHUNK_SIZE = 64 * 1024
_MAX_MARKDOWN_PREVIEW_BYTES = 128 * 1024
_PREVIEW_TYPES = {
    "image/png": "image/png",
    "image/jpeg": "image/jpeg",
    "image/webp": "image/webp",
    "image/gif": "image/gif",
    "application/pdf": "application/pdf",
    "text/markdown": "text/plain; charset=utf-8",
}
_DOWNLOAD = "application/octet-stream"
_CSP = "sandbox; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


class _Query(BaseModel):
    model_config = ConfigDict(extra="forbid")

    view: Literal["preview"] | None = None


def _read_file(
    context: ApiContext, reader: AttachmentReads, attachment_id: str, preview: bool,
) -> tuple[dict[str, str], bytes]:
    with _translate_busy(), ExitStack() as resources:
        try:
            with closing(open_read_connection(reader.database, busy_timeout=0.2)) as db:
                db.execute("BEGIN")
                meta, stream, digest = open_scoped_attachment_descriptor(db, reader.blobs, context.scope, attachment_id)
                resources.enter_context(stream)
        except InvalidInput:
            raise NotFound("Unknown attachment") from None

        if not 0 < meta.byte_size <= MAX_FILE_BYTES:
            raise AttachmentUnavailable()
        headers = _headers(meta, preview)
        try:
            body = stream.read(meta.byte_size + 1)
        except OSError:
            raise AttachmentUnavailable() from None
        if len(body) != meta.byte_size or hashlib.sha256(body).digest() != digest:
            raise AttachmentUnavailable()

        # Recheck the cookie and the current task visibility after reading bytes.
        with closing(open_read_connection(reader.database, busy_timeout=0.2)) as db:
            row = scoped_attachment_row(db, context.current_scope(), attachment_id)
            if row["pruned_at"] is not None:
                raise AttachmentUnavailable()
        return headers, body


def _headers(meta: Attachment, preview: bool) -> dict[str, str]:
    media = _PREVIEW_TYPES.get(meta.media_type) if preview else _DOWNLOAD
    if media is None or (preview and meta.media_type == "text/markdown" and meta.byte_size > _MAX_MARKDOWN_PREVIEW_BYTES):
        raise ApiError("not_acceptable")
    disposition = "inline" if preview else "attachment"
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", meta.filename)
    encoded = quote(meta.filename, safe="")
    return {
        "Content-Type": media,
        "Content-Length": str(meta.byte_size),
        "Content-Disposition": f'''{disposition}; filename="{fallback}"; filename*=UTF-8''{encoded}''',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Content-Security-Policy": _CSP,
        "Accept-Ranges": "none",
    }


async def _chunks(body: bytes) -> AsyncGenerator[bytes, None]:
    for start in range(0, len(body), _CHUNK_SIZE):
        yield body[start:start + _CHUNK_SIZE]


async def _deliver(
    future: asyncio.Future[tuple[dict[str, str], bytes]], started: float,
    scope: Scope, receive: Receive, send: Send,
) -> None:
    loop = asyncio.get_running_loop()
    deadline = started + _TRANSFER_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            headers, body = await asyncio.shield(future)
    except TimeoutError:
        raise ApiError("busy") from None
    chunks = _chunks(body)
    del body
    try:
        async with asyncio.timeout_at(deadline):
            await StreamingResponse(chunks, headers=headers)(scope, receive, send)
    except (TimeoutError, ExceptionGroup) as error:
        if isinstance(error, ExceptionGroup) and error.split(TimeoutError)[1] is not None:
            raise
        _LOG.warning("attachment_send_deadline duration_ms=%.2f", (loop.time() - started) * 1000)
        raise AttachmentSendDeadline() from None
    finally:
        await chunks.aclose()


class _AttachmentResponse(Response):
    def __init__(self, context: ApiContext, attachment_id: str, preview: bool) -> None:
        super().__init__()
        self._context = context
        self._attachment_id = attachment_id
        self._preview = preview

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        reader = self._context.attachments
        if reader is None:
            raise ApiError("unavailable")
        if reader.slots.locked():
            raise ApiError("busy")
        await reader.slots.acquire()
        future: asyncio.Future[tuple[dict[str, str], bytes]] | None = None
        try:
            loop = asyncio.get_running_loop()
            started = loop.time()
            future = loop.run_in_executor(None, _read_file, self._context, reader, self._attachment_id, self._preview)
            await _deliver(future, started, scope, receive, send)
        finally:
            if future is not None and not future.done():
                # A timed-out caller cannot stop a filesystem syscall. Keep its slot
                # until the worker releases the descriptor and finishes.
                def release(done: asyncio.Future[tuple[dict[str, str], bytes]]) -> None:
                    if not done.cancelled():
                        done.exception()
                    reader.slots.release()

                future.add_done_callback(release)
            else:
                # Drop the completed future's reference to its buffer before admitting another request.
                del future
                reader.slots.release()


@router.get(
    "/attachments/{attachment_id}", operation_id="getAttachment", response_class=Response,
    responses={
        200: {"content": {
            media: {"schema": {"type": "string", "format": "binary"}}
            for media in (_DOWNLOAD, "image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf", "text/plain")
        }},
        406: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
)
async def get_attachment(context: OwnerContext, attachment_id: str, query: Annotated[_Query, Query()]) -> Response:
    """Download or preview the verified file from a visible task event."""
    return _AttachmentResponse(context, attachment_id, query.view == "preview")
