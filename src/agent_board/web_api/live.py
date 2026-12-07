"""Authenticated SSE replay and invalidation delivery for the owner workspace."""

from collections.abc import AsyncIterator
import asyncio
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.sse import format_sse_event
from pydantic import BaseModel, ConfigDict, RootModel

from .context import ApiContext, OwnerContext
from .errors import ApiError, ErrorResponse
from .live_feed import REPLAY_AGE, REPLAY_ROWS, REPLAY_SPAN, EventKey, LiveFeed, Subscription, read_keys

router = APIRouter()
_HEARTBEAT = 15
_MAX_EVENT_ID = 2**63 - 1


class LiveQuery(BaseModel):
    """Bootstrap or resume the current generation's stream."""

    model_config = ConfigDict(extra="forbid")
    generation: str | None = None
    after: str | None = None
    bootstrap: str | None = None


Kind = Literal["overview", "tasks", "task", "thread", "activity", "presence", "agents"]


class Invalidate(BaseModel):
    """Public resource keys affected by a committed board event."""

    v: Literal[1] = 1
    board: str
    task: str | None
    kinds: tuple[Kind, ...]


class Reset(BaseModel):
    """Discard the cursor and bootstrap a fresh snapshot."""

    v: Literal[1] = 1
    reason: Literal["cursor"] = "cursor"


class Limit(BaseModel):
    """Fall back to visible polling before another admission attempt."""

    v: Literal[1] = 1
    retry_after_s: Literal[30] = 30


class StreamPayload(RootModel[Invalidate | Reset | Limit]):
    """JSON data of an invalidate, reset or limit SSE frame."""


def _frame(event: str, payload: Invalidate | Reset | Limit, number: int | None = None) -> bytes:
    return format_sse_event(event=event, data_str=payload.model_dump_json(), id=f"e-{number}" if number is not None else None)


def _invalidate(key: EventKey) -> bytes:
    kinds: tuple[Kind, ...] = ("overview", "activity", "presence")
    if key.task is not None:
        kinds += ("tasks", "task", "thread")
    encoded = _frame("invalidate", Invalidate(board=key.board, task=key.task, kinds=kinds), key.id)
    if len(encoded) > 1024:
        raise ApiError("response_too_large")
    return encoded


def _accepts_stream(headers: list[str]) -> bool:
    if not headers:
        return True
    # An explicit q=0 takes precedence over a less specific wildcard.
    priorities: dict[str, float] = {}
    for part in ",".join(headers).lower().split(","):
        media, *params = part.strip().split(";")
        if media.strip() not in ("text/event-stream", "text/*", "*/*"):
            continue
        quality = 1.0
        for param in params:
            key, _, value = param.strip().partition("=")
            if key == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0
        priorities[media.strip()] = quality if 0 <= quality <= 1 else 0
    for media in ("text/event-stream", "text/*", "*/*"):
        if media in priorities:
            return priorities[media] > 0
    return False


async def _admission(request: Request, context: OwnerContext) -> AsyncIterator[Subscription | None]:
    if not _accepts_stream(request.headers.getlist("accept")):
        raise ApiError("not_acceptable")
    feed: LiveFeed = request.app.state.read_api.live
    # Today's cookie auth resolves exactly one owner principal, across all profiles.
    subscription = feed.subscribe(context.scope, "owner")
    try:
        yield subscription
    finally:
        if subscription is not None:
            feed.release(subscription)


def _replay(db: sqlite3.Connection, context: ApiContext, after: int, fence: int, bootstrap: bool) -> list[EventKey] | None:
    if fence - after > REPLAY_SPAN:
        return None
    if not bootstrap:
        cursor = read_keys(db, context.scope, after - 1, after, 1)
        if after > fence or not cursor or cursor[0].at < context.now - REPLAY_AGE:
            return None
    keys = read_keys(db, context.scope, after, fence, REPLAY_ROWS + 1)
    if len(keys) > REPLAY_ROWS or any(key.at < context.now - REPLAY_AGE for key in keys):
        return None
    return keys


async def _open(
    context: ApiContext, subscription: Subscription, query: LiveQuery, last_event_id: str | None,
) -> list[EventKey] | None:
    if query.generation != context.generation:
        return None
    fence = subscription.fence
    after = last_event_id if last_event_id is not None else query.after
    if after is not None:
        if (query.bootstrap is not None and last_event_id is None) or not re.fullmatch(r"e-[1-9][0-9]{0,18}", after):
            return None
        mark = int(after[2:])
        if mark > _MAX_EVENT_ID:
            return None
    elif query.bootstrap is not None:
        bound = context.bootstrap.lookup(context.scope, query.bootstrap)
        if bound is None:
            return None
        mark = bound
        subscription.fence = max(fence, mark)
    else:
        return None
    return await context.read(lambda db: _replay(db, context, mark, fence, after is None))


async def _frames(
    context: ApiContext, feed: LiveFeed, sub: Subscription | None, replay: list[EventKey] | None,
) -> AsyncIterator[bytes]:
    try:
        context.validate()
        if sub is None:
            yield _frame("limit", Limit())
            return
        if replay is None:
            yield _frame("reset", Reset())
            return
        yield format_sse_event(comment="connected")
        for key in replay:
            context.validate()
            if feed.closing.is_set() or feed.unavailable or sub.reset:
                break
            yield _invalidate(key)
        while not feed.closing.is_set() and not feed.unavailable:
            context.validate()
            if sub.reset:
                yield _frame("reset", Reset())
                return
            if sub.pending:
                yield _invalidate(sub.pending.popleft())
                continue
            sub.wake.clear()
            try:
                await asyncio.wait_for(sub.wake.wait(), timeout=_HEARTBEAT)
            except TimeoutError:
                context.validate()
                yield format_sse_event(comment="heartbeat")
    except ApiError as error:
        if error.code == "response_too_large":
            yield _frame("reset", Reset())
        elif error.code != "unauthorized":
            raise
        # A reconnect must authenticate again. Never send a queued frame after revocation.


class LiveResponse(StreamingResponse):
    """Send one authorized event at a time with the supervisor's send deadline."""

    media_type = "text/event-stream"


@router.get(
    "/events/live", operation_id="streamEvents", response_class=Response, response_model=StreamPayload,
    responses={
        200: {
            "description": "SSE events with JSON data from StreamPayload. Control frames omit the event ID.",
            "content": {"text/event-stream": {"schema": {"type": "string"}, "x-event-data-schema": {"$ref": "#/components/schemas/StreamPayload"}}},
        },
        406: {"model": ErrorResponse},
    },
)
async def live(
    request: Request, context: OwnerContext, query: Annotated[LiveQuery, Query()],
    subscription: Annotated[Subscription | None, Depends(_admission)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> LiveResponse:
    """Replay scoped changes and continue from the same dispatch fence."""
    replay = await _open(context, subscription, query, last_event_id) if subscription is not None else None
    feed: LiveFeed = request.app.state.read_api.live
    # Drive each frame directly from ASGI sends. The native generator pipeline buffers
    # ahead of authorization and forces no-cache in the pinned FastAPI release.
    return LiveResponse(_frames(context, feed, subscription, replay), headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
