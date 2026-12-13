"""Execute bounded read snapshots on dedicated, thread-affine SQLite connections."""

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import closing, suppress
from pathlib import Path
from queue import Queue
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic

from ..errors import BoardError
from ..store import open_read_connection
from ..web_startup import WEB_START_SECONDS, WebStartupReason
from .errors import ApiError

_WORKERS = 4
_WAITERS = 8
_ADMIT_SECONDS = 0.25
_READ_SECONDS = 2.0
_CLOSE_SECONDS = 0.1
_Job = Callable[[sqlite3.Connection], None]


class ReadPoolStartFailed(ApiError):
    """A startup refusal with a safe phase code."""

    def __init__(self, reason: WebStartupReason) -> None:
        self.reason = reason
        super().__init__("unavailable")


def _snapshot[T](
    db: sqlite3.Connection, projection: Callable[[sqlite3.Connection], T],
    deadline: float, stopped: Event,
) -> T:
    def expired() -> bool:
        return stopped.is_set() or monotonic() >= deadline

    if expired():
        raise ApiError("busy")
    db.set_progress_handler(expired, 100)
    try:
        db.execute("BEGIN")
        result = projection(db)
        if expired():
            raise ApiError("busy")
        return result
    except sqlite3.OperationalError as error:
        code = getattr(error, "sqlite_errorcode", 0) & 0xff
        if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_INTERRUPT}:
            raise ApiError("busy") from None
        raise
    finally:
        db.set_progress_handler(None, 0)
        if db.in_transaction:
            db.rollback()


class ReadPool:
    """Each worker owns a SQLite connection. A single web loop manages admission."""

    def __init__(self, path: Path, *, workers: int = _WORKERS) -> None:
        self._workers = workers
        self._path = path
        self._lock = Lock()
        self._closed = False
        self._ready = False
        self._slots = asyncio.Semaphore(workers)
        self._waiting = 0
        self._threads: list[Thread] = []
        # One outstanding job and one stop marker per worker at most.
        self._queue: Queue[_Job | None] = Queue(maxsize=2 * workers)

    def _worker(self, ready: Future[None]) -> None:
        try:
            db = open_read_connection(self._path, busy_timeout=0.2)
        except (BoardError, OSError, sqlite3.Error):
            ready.set_exception(ReadPoolStartFailed(WebStartupReason.READ_CONNECTION_OPEN_FAILED))
            return
        with closing(db):
            ready.set_result(None)
            while (job := self._queue.get()) is not None:
                job(db)

    def start(self, *, timeout: float = WEB_START_SECONDS) -> None:
        """Wait for every read connection before the supervisor can report ready."""
        deadline = monotonic() + timeout
        pending = []
        try:
            with self._lock:
                if self._closed or self._threads:
                    raise ReadPoolStartFailed(WebStartupReason.WEB_START_FAILED)
                for i in range(self._workers):
                    ready: Future[None] = Future()
                    pending.append(ready)
                    thread = Thread(target=self._worker, args=(ready,), name=f"board-read-{i}", daemon=True)
                    thread.start()
                    self._threads.append(thread)
            for future in pending:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                future.result(timeout=remaining)
            with self._lock:
                if self._closed:
                    raise ReadPoolStartFailed(WebStartupReason.WEB_START_FAILED)
                self._ready = True
        except (TimeoutError, RuntimeError, ReadPoolStartFailed) as error:
            self.close()
            if isinstance(error, ReadPoolStartFailed):
                raise
            reason = WebStartupReason.READ_POOL_START_TIMEOUT if isinstance(error, TimeoutError) else WebStartupReason.READ_WORKER_START_FAILED
            raise ReadPoolStartFailed(reason) from None

    async def _acquire(self) -> None:
        if not self._ready:
            raise ApiError("unavailable")
        if self._waiting >= _WAITERS:
            raise ApiError("busy")
        self._waiting += 1
        try:
            async with asyncio.timeout(_ADMIT_SECONDS):
                await self._slots.acquire()
        except TimeoutError:
            raise ApiError("busy") from None
        finally:
            self._waiting -= 1

    async def run[T](self, projection: Callable[[sqlite3.Connection], T]) -> T:
        """Return a materialized value from one snapshot, releasing capacity after rollback."""
        await self._acquire()
        deadline = monotonic() + _READ_SECONDS
        loop = asyncio.get_running_loop()
        future: Future[T] = Future()
        stopped = Event()

        def job(db: sqlite3.Connection) -> None:
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        result = _snapshot(db, projection, deadline, stopped)
                    except Exception as exc:
                        # Transfer the failure to the requesting coroutine, like Executor.submit.
                        future.set_exception(exc)
                    else:
                        future.set_result(result)
            finally:
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._slots.release)

        with self._lock:
            if self._closed:
                self._slots.release()
                raise ApiError("unavailable")
            self._queue.put_nowait(job)
        try:
            async with asyncio.timeout(_READ_SECONDS):
                return await asyncio.wrap_future(future)
        except TimeoutError:
            raise ApiError("busy") from None
        finally:
            stopped.set()

    def close(self, *, timeout: float = _CLOSE_SECONDS) -> bool:
        """Stop admission and wait up to the timeout for workers to close."""
        with self._lock:
            if not self._closed:
                self._ready = False
                self._closed = True
                for _ in self._threads:
                    self._queue.put_nowait(None)
        deadline = monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    def wait_closed(self) -> None:
        """Finish joining reader threads from the deferred Store owner."""
        for thread in self._threads:
            thread.join()
