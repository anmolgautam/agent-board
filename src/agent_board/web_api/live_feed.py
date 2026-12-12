"""Tail committed event keys on one reader and fan them out on the web loop."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import logging
from pathlib import Path
import sqlite3

from ..store_threads import AllBoards, Boards, BoardScope
from .errors import ApiError
from .reader import ReadPool
from .scope import board_scope_clause

BATCH = 50
REPLAY_ROWS = 500
REPLAY_SPAN = 2000
REPLAY_AGE = 15 * 60
QUEUE_LIMIT = 64
OWNER_STREAMS = 4
GLOBAL_STREAMS = 16
_LIVE_READER_CLOSE_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class EventKey:
    """Public routing keys for one committed change."""

    id: int
    board: str
    task: str | None
    at: float


def watermark(db: sqlite3.Connection) -> int:
    """Return the raw fence inside the current snapshot."""
    return int(db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0])


def read_keys(db: sqlite3.Connection, scope: BoardScope, after: int, fence: int, limit: int) -> list[EventKey]:
    """Project only visible routing keys in ascending commit order."""
    visible, params = board_scope_clause(scope, "t.channel")
    rows = db.execute(
        f"""SELECT e.id, t.channel, CASE WHEN t.kind='task' THEN 'T'||t.id END, e.created_at
            FROM events e CROSS JOIN threads t ON t.id=e.thread_id
            WHERE e.id>? AND e.id<=? AND {visible} ORDER BY e.id LIMIT ?""",  # noqa: S608
        (after, fence, *params, limit),
    )
    return [EventKey(*row) for row in rows]


@dataclass(eq=False, slots=True)
class Subscription:
    """Bound one principal's queued live changes above its snapshot/replay fence."""

    scope: BoardScope
    principal: str
    fence: int
    pending: deque[EventKey] = field(default_factory=deque)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    reset: bool = False

    def push(self, event: EventKey) -> None:
        """Enqueue a visible change or discard stale work and signal a reset."""
        if self.reset or event.id <= self.fence or (isinstance(self.scope, Boards) and event.board not in self.scope.channels):
            return
        if len(self.pending) == QUEUE_LIMIT:
            self.pending.clear()
            self.reset = True
        else:
            self.pending.append(event)
        self.wake.set()


class LiveFeed:
    """Share a bounded event reader and a single ordered tailer across tabs."""

    def __init__(self, path: Path) -> None:
        self._reader = ReadPool(path, workers=1)
        self._head = 0
        self._subscribers: set[Subscription] = set()
        self.closing = asyncio.Event()
        self.unavailable = False

    @asynccontextmanager
    async def running(self, closing: asyncio.Event) -> AsyncIterator[None]:
        """Own the dedicated SQLite connection through application shutdown."""
        self.closing = closing
        try:
            await asyncio.to_thread(self._reader.start)
            self._head = await self._reader.run(watermark)
            tail = asyncio.create_task(self._tail())
            try:
                yield
            finally:
                closing.set()
                await tail
        finally:
            closed = await asyncio.to_thread(self._reader.close, timeout=_LIVE_READER_CLOSE_SECONDS)
            if not closed:
                logging.getLogger(__name__).warning("web_event_reader_close_timeout")
                raise ApiError("unavailable")

    def subscribe(self, scope: BoardScope, principal: str) -> Subscription | None:
        """Capture the dispatched fence and reserve capacity in one loop step."""
        if self.unavailable or self.closing.is_set():
            raise ApiError("unavailable")
        if len(self._subscribers) >= GLOBAL_STREAMS or sum(s.principal == principal for s in self._subscribers) >= OWNER_STREAMS:
            return None
        subscription = Subscription(scope, principal, self._head)
        self._subscribers.add(subscription)
        return subscription

    def release(self, subscription: Subscription) -> None:
        """Return the stream slot even after disconnect or a failed send."""
        self._subscribers.discard(subscription)

    async def _tail(self) -> None:
        try:
            while not self.closing.is_set():
                try:
                    events = await self._reader.run(lambda db: read_keys(db, AllBoards(), self._head, 2**63 - 1, BATCH))
                except ApiError as error:
                    if error.code != "busy":
                        raise
                    events = []
                for event in events:
                    for subscription in self._subscribers:
                        subscription.push(event)
                    self._head = event.id
                if len(events) < BATCH:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.closing.wait(), timeout=1)
        except (ApiError, sqlite3.Error):
            self.unavailable = True
            logging.getLogger(__name__).error("web_event_reader_unavailable")
        finally:
            for subscription in self._subscribers:
                subscription.wake.set()
