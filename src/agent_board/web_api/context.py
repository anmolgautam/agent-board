"""Owner-scoped read contexts and short-lived snapshot bootstraps."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
import hmac
from http.cookies import SimpleCookie
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING, Annotated, NamedTuple

from fastapi import Depends, Request

from ..attachment_files import BlobFiles
from ..auth import Unauthorized
from ..server_capacity import MAX_OWNER_ATTACHMENT_DOWNLOADS
from ..server_presence import snapshot_activity
from ..store_presence import PresenceActivity
from ..store_threads import AllBoards, BoardScope
from ..store_wake_limit import LimitHold
from .commit_lookup import CommitLinks
from .errors import ApiError
from .live_feed import LiveFeed
from .pagination import CursorCodec
from .reader import ReadPool

if TYPE_CHECKING:
    from ..server import BoardService

ChannelConnected = Callable[[str, str, str], bool]
HoldReason = Callable[[str, int], str | None]
FindLimit = Callable[[str, int], LimitHold | None]


class WakeRuntime(NamedTuple):
    """What the running server knows about waking agents. Without a server it can wake nobody through a window."""

    codex_available: bool = False
    channel_connected: ChannelConnected | None = None
    hold_reason: HoldReason = lambda _agent, _generation: None
    limit_hold: FindLimit = lambda _agent, _generation: None


DETACHED = WakeRuntime()


class BootstrapCache:
    """Keep private watermarks for one service generation, bounded by age and count."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._entries: OrderedDict[str, tuple[bytes, BoardScope, int, float]] = OrderedDict()

    def bind(self, principal: bytes) -> "BoundBootstrap":
        """Bind subsequent cache access to one authenticated browser."""
        return BoundBootstrap(self, principal)

    def _expire(self) -> None:
        now = self._clock()
        while self._entries and next(iter(self._entries.values()))[3] <= now:
            self._entries.popitem(last=False)


@dataclass(frozen=True, slots=True, repr=False)
class BoundBootstrap:
    """Access a snapshot without exposing its watermark on the wire."""

    _cache: BootstrapCache
    _principal: bytes

    def mint(self, scope: BoardScope, watermark: int) -> str:
        """Return an opaque key to this principal's snapshot for 30 seconds."""
        cache = self._cache
        with cache._lock:
            cache._expire()
            if len(cache._entries) >= 128:
                cache._entries.popitem(last=False)
            key = secrets.token_urlsafe(24)
            cache._entries[key] = self._principal, scope, watermark, cache._clock() + 30
            return key

    def lookup(self, scope: BoardScope, token: str) -> int | None:
        """Resolve a current snapshot from this cache and visibility scope."""
        cache = self._cache
        with cache._lock:
            cache._expire()
            entry = cache._entries.get(token)
            if entry is not None and hmac.compare_digest(entry[0], self._principal) and entry[1] == scope:
                return entry[2]
        return None


@dataclass(frozen=True, slots=True)
class AttachmentReads:
    """Resources shared by the owner download workers for this board."""

    database: Path
    blobs: BlobFiles
    slots: asyncio.BoundedSemaphore


@dataclass(frozen=True, slots=True, repr=False)
class ApiContext:
    """The immutable authority and service generation of one read request."""

    scope: BoardScope
    generation: str
    cursors: CursorCodec
    now: float
    bootstrap: BoundBootstrap
    activity: Callable[[], PresenceActivity]
    _reads: ReadPool
    _validate: Callable[[], None]
    _service: "BoardService | None" = None
    attachments: AttachmentReads | None = None
    _current_scope: Callable[[], BoardScope] | None = None
    commit_links: CommitLinks = field(default_factory=CommitLinks)

    def validate(self) -> None:
        """Recheck the admitted cookie and visibility against in-memory owner state."""
        self._validate()

    def current_scope(self) -> BoardScope:
        """Recheck the browser cookie and return its current visible boards."""
        if self._current_scope is None:
            self.validate()
            return self.scope
        return self._current_scope()

    def wake_runtime(self) -> WakeRuntime:
        """Return the live wake capabilities, or their detached defaults."""
        if self._service is None:
            return DETACHED
        runtime = self._service.pickup_runtime
        return WakeRuntime(runtime.wake_available, getattr(runtime, "channel_connected", None), runtime.hold_reason,
                           runtime.limit_hold)

    async def compute[T](self, work: Callable[[], T]) -> T:
        """Run bounded computation outside the reader snapshot."""
        if self._service is None:
            raise ApiError("unavailable")
        return await self._service.run_legacy(work)

    async def read[T](self, projection: Callable[[sqlite3.Connection], T]) -> T:
        """Materialize a snapshot under authority that is still valid at completion."""

        def project(db: sqlite3.Connection) -> T:
            self._validate()
            result = projection(db)
            self._validate()
            return result

        return await self._reads.run(project)


class ApiState:
    """Own the read pool, generation and cursor keys for the bound service."""

    def __init__(self, service: "BoardService", path: Path) -> None:
        self._service = service
        self.readers = ReadPool(path)
        self.attachments = AttachmentReads(path, service.store.blobs, asyncio.BoundedSemaphore(MAX_OWNER_ATTACHMENT_DOWNLOADS))
        self.live = LiveFeed(path)
        self._generation = secrets.token_hex(16)
        self._principal_key = secrets.token_bytes(32)
        self._cursors = CursorCodec(secrets.token_bytes(32), self._generation)
        self._bootstrap = BootstrapCache()
        self._commit_links = CommitLinks()

    def _visibility(self) -> BoardScope:
        return AllBoards()

    def _scope(self, headers: Message) -> BoardScope:
        try:
            self._service.auth.browser_owner(headers, self._service.port)
        except Unauthorized:
            raise ApiError("unauthorized") from None
        return self._visibility()

    def _context(self, headers: Message) -> ApiContext:
        scope = self._scope(headers)
        parsed = SimpleCookie()
        for value in headers.get_all("Cookie", []):
            parsed.load(value)
        cookie = parsed[f"board_owner_{self._service.port}"]
        binding = hmac.digest(self._principal_key, cookie.value.encode("ascii"), "sha256")

        def validate() -> None:
            if self._scope(headers) != scope:
                raise ApiError("unauthorized")

        return ApiContext(
            scope,
            self._generation,
            self._cursors,
            self._service.store._clock.now(),
            self._bootstrap.bind(binding),
            lambda: snapshot_activity(self._service),
            self.readers,
            validate,
            self._service,
            self.attachments,
            lambda: self._scope(headers),
            self._commit_links,
        )

    async def authorize(self, request: Request) -> ApiContext:
        """Resolve the listener's existing cookie off the event loop."""
        headers = Message()
        for value in request.headers.getlist("cookie"):
            headers["Cookie"] = value
        if not headers:
            raise ApiError("unauthorized")
        return await self.readers.run(lambda db: self._context(headers))


async def owner_context(request: Request) -> ApiContext:
    """Resolve the authenticated owner once for all dependencies in this request."""
    state = request.app.state.read_api
    if not isinstance(state, ApiState):
        raise ApiError("unavailable")
    return await state.authorize(request)


OwnerContext = Annotated[ApiContext, Depends(owner_context)]


async def reject_query(request: Request) -> None:
    """Reject parameters on an endpoint with no query fields."""
    if request.query_params:
        raise ApiError("invalid_input")
