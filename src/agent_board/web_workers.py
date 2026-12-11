"""Bound synchronous legacy page work independently of agent requests."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from threading import Lock
from typing import TypeVar

from .errors import Busy

_T = TypeVar("_T")
_WORKERS = 2
_WAITING = 4
_ADMISSION_SECONDS = 0.25
_RESULT_SECONDS = 0.5


class LegacyWorkers:
    """One event loop admits page renders and one supervisor owns the drain."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="board-page")
        self._slots = asyncio.Semaphore(_WORKERS)
        self._waiting = 0
        self._lock = Lock()
        self._closed = False
        self._working = 0

    async def run(self, render: Callable[[], _T], *, login_exchange: bool = False) -> _T:
        """Bound admission for all work and apply the render deadline to page reads."""
        if self._closed or self._waiting >= _WAITING:
            raise Busy()
        self._waiting += 1
        try:
            async with asyncio.timeout(_ADMISSION_SECONDS):
                await self._slots.acquire()
        except TimeoutError:
            raise Busy() from None
        finally:
            self._waiting -= 1

        submitted = False
        try:
            with self._lock:
                if self._closed:
                    raise Busy()
                job = self._pool.submit(render)
                self._working += 1
                submitted = True
        finally:
            if not submitted:
                self._slots.release()

        loop = asyncio.get_running_loop()
        # The concurrent future owns its slot even after the async caller leaves.
        job.add_done_callback(lambda _: self._finished(loop))
        result = asyncio.wrap_future(job)
        if login_exchange:
            # An admitted exchange can already have consumed its one-time code.
            return await result
        try:
            async with asyncio.timeout(_RESULT_SECONDS):
                return await result
        except TimeoutError:
            raise Busy() from None

    def _finished(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._working -= 1
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(self._slots.release)

    def close(self) -> bool:
        """Close admission and indicate if every render has released the Store."""
        with self._lock:
            self._closed = True
            idle = not self._working
        self._pool.shutdown(wait=False, cancel_futures=True)
        return idle

    def wait_closed(self) -> None:
        """Join admitted renders from the deferred Store owner."""
        self._pool.shutdown(wait=True)
