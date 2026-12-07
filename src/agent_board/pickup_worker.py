"""Bounded, single-threaded delivery of committed pickup reservations."""

from collections import deque
from collections.abc import Callable
import logging
from threading import Condition, Thread, current_thread

_QUEUE_CAPACITY = 8
_JOIN_SECONDS = 2
_LOG = logging.getLogger(__name__)


class PickupWorker[Job]:
    """Run opaque jobs once, using callbacks to record their disposition."""

    def __init__(
        self,
        dispatch: Callable[[Job], None],
        cancel: Callable[[Job], None],
        overflow: Callable[[Job], None],
    ) -> None:
        self._dispatch = dispatch
        self._cancel = cancel
        self._overflow = overflow
        self._changed = Condition()
        self._jobs: deque[Job] = deque()
        self._thread: Thread | None = None
        self._stopping = False

    def start(self) -> bool:
        """Start the sole worker once and report whether it is available."""
        with self._changed:
            if self._stopping:
                return False
            if self._thread is None:
                thread = Thread(target=self._run, name="pickup-worker", daemon=True)
                thread.start()
                self._thread = thread
            return True

    def submit(self, job: Job) -> bool:
        """Queue a job or report overflow or cancellation before returning False."""
        with self._changed:
            if self._thread is None or self._stopping:
                callback, code = self._cancel, "pickup_cancel_callback_failed"
            elif len(self._jobs) >= _QUEUE_CAPACITY:
                callback, code = self._overflow, "pickup_overflow_callback_failed"
            else:
                self._jobs.append(job)
                self._changed.notify()
                return True
        self._call(callback, job, code)
        return False

    def stop(self) -> bool:
        """Cancel waiting jobs, then join the dispatch thread for up to two seconds.

        The lifecycle owner calls this before closing callback resources. It must
        account for cancellation callback time separately and keep resources
        available if the dispatch thread is still active.
        """
        with self._changed:
            self._stopping = True
            jobs = tuple(self._jobs)
            self._jobs.clear()
            self._changed.notify_all()
            thread = self._thread
        for job in jobs:
            self._call(self._cancel, job, "pickup_cancel_callback_failed")
        if thread is None:
            return True
        if thread is current_thread():
            return False
        thread.join(timeout=_JOIN_SECONDS)
        return not thread.is_alive()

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

    @staticmethod
    def _call(callback: Callable[[Job], None], job: Job, code: str) -> None:
        try:
            callback(job)
        except Exception:
            # Callback outcomes may be ambiguous. Never retry or log their payloads.
            _LOG.warning(code)
