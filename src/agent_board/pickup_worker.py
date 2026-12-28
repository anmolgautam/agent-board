"""Bounded delivery of committed pickup reservations."""

from collections import deque
from collections.abc import Callable
import logging
from threading import Condition, Thread, current_thread
from time import monotonic

_QUEUE_CAPACITY = 8
_JOIN_SECONDS = 2
_LOG = logging.getLogger(__name__)


class PickupWorker[Job]:
    """Run opaque jobs once, using callbacks to record their disposition."""

    def __init__(
        self,
        dispatch: Callable[[Job], None],
        cancel: Callable[[Job], None],
        overflow: Callable[[Job], None], *, workers: int = 1, capacity: int = _QUEUE_CAPACITY,
    ) -> None:
        self._dispatch = dispatch
        self._cancel = cancel
        self._overflow = overflow
        self._changed = Condition()
        self._jobs: deque[Job] = deque()
        self._threads: list[Thread] = []
        self._worker_count = workers
        self._capacity = capacity
        self._stopping = False

    @property
    def _thread(self) -> Thread | None:
        return self._threads[0] if self._threads else None

    def start(self) -> bool:
        """Start the workers once and report whether the pool is available."""
        with self._changed:
            if self._stopping:
                return False
            if not self._threads:
                for _ in range(self._worker_count):
                    thread = Thread(target=self._run, name="pickup-worker", daemon=True)
                    thread.start()
                    self._threads.append(thread)
            return True

    def submit(self, job: Job) -> bool:
        """Queue a job or report overflow or cancellation before returning False."""
        with self._changed:
            if not self._threads or self._stopping:
                callback, code = self._cancel, "pickup_cancel_callback_failed"
            elif len(self._jobs) >= self._capacity:
                callback, code = self._overflow, "pickup_overflow_callback_failed"
            else:
                self._jobs.append(job)
                self._changed.notify()
                return True
        self._call(callback, job, code)
        return False

    def stop(self) -> bool:
        """Cancel waiting jobs, then join the dispatch workers for up to two seconds.

        The lifecycle owner calls this before closing callback resources. It must
        account for cancellation callback time separately and keep resources
        available if the dispatch thread is still active.
        """
        with self._changed:
            self._stopping = True
            jobs = tuple(self._jobs)
            self._jobs.clear()
            self._changed.notify_all()
            threads = tuple(self._threads)
        for job in jobs:
            self._call(self._cancel, job, "pickup_cancel_callback_failed")
        if current_thread() in threads:
            return False
        deadline = monotonic() + _JOIN_SECONDS
        remaining: float = _JOIN_SECONDS
        for thread in threads:
            thread.join(timeout=remaining)
            remaining = max(0.0, deadline - monotonic())
        return not any(thread.is_alive() for thread in threads)

    def _run(self) -> None:
        try:
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: self._stopping or bool(self._jobs))
                    if self._stopping:
                        return
                    job = self._jobs.popleft()
                self._call(self._dispatch, job, "pickup_dispatch_callback_failed")
        finally:
            with self._changed:
                self._stopping = True
                self._changed.notify_all()

    @staticmethod
    def _call(callback: Callable[[Job], None], job: Job, code: str) -> None:
        try:
            callback(job)
        except Exception:
            # Callback outcomes may be ambiguous. Never retry or log their payloads.
            _LOG.warning(code)
