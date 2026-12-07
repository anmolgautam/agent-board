"""Schedule bounded reminder transactions independently of request readers."""

from collections.abc import Callable
import logging
import sqlite3
from threading import Event, Lock, Thread, current_thread
from time import monotonic

from . import store_pickup_due
from .errors import BoardError
from .store_pickup_due import DueBatch

_LOG = logging.getLogger(__name__)
_INTERVAL = 30.0
_BACKLOG = 0.5
_MAX_BACKOFF = 300.0
_SHUTDOWN = 2.0


def _wait(stop: Event, delay: float) -> bool:
    return stop.wait(delay)


class PickupScheduler:
    """Run one due transaction at a time and route its committed results.

    The due callback must return after committing and releasing the store lock.
    The submit callback owns each job it accepts or refuses, including overflow.
    A stopped scheduler cannot restart. If stop returns False, callbacks may
    still be using the store and the caller retains responsibility for it.
    """

    def __init__(
        self, due: Callable[[], DueBatch], notify: Callable[[], None],
        submit: Callable[[object], bool], cancel: Callable[[object], None],
        *, wait: Callable[[Event, float], bool] = _wait,
    ) -> None:
        self._due = due
        self._notify = notify
        self._submit = submit
        self._cancel = cancel
        self._wait = wait
        self._stop = Event()
        self._lifecycle = Lock()
        self._running = Lock()
        self._thread: Thread | None = None
        self._backoff = _INTERVAL

    def start(self) -> bool:
        """Start the single scheduler thread once."""
        with self._lifecycle:
            if self._thread is not None or self._stop.is_set():
                return False
            thread = Thread(target=self._loop, name="pickup-scheduler", daemon=True)
            thread.start()
            self._thread = thread
            return True

    def stop(self, timeout: float = _SHUTDOWN) -> bool:
        """Interrupt waits and return whether all ticks ended within the bound."""
        deadline = monotonic() + max(0.0, min(timeout, _SHUTDOWN))
        with self._lifecycle:
            self._stop.set()
            thread = self._thread
        if thread is current_thread():
            return False
        if thread is not None:
            thread.join(max(0.0, deadline - monotonic()))
            if thread.is_alive():
                return False
        if self._running.acquire(timeout=max(0.0, deadline - monotonic())):
            self._running.release()
            return True
        return False

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                delay = self.tick()
                if self._wait(self._stop, delay):
                    break
        except SystemExit:
            _LOG.error("pickup_scheduler_exited")
            raise

    def tick(self) -> float:
        """Process one bounded batch and return the delay before the next one."""
        if not self._running.acquire(blocking=False):
            return _INTERVAL
        try:
            if self._stop.is_set():
                return _INTERVAL
            try:
                batch = self._due()
            except BoardError as error:
                _LOG.warning("pickup_tick_failed code=%s", error.code)
            except sqlite3.Error:
                _LOG.warning("pickup_tick_failed code=storage_error")
            except Exception:  # contain failures in the injected transaction callback
                _LOG.error("pickup_tick_crashed")
            else:
                self._backoff = _INTERVAL
                self._deliver(batch)
                return _BACKLOG if batch.processed >= store_pickup_due._BATCH_LIMIT else _INTERVAL
            delay = self._backoff
            self._backoff = min(_MAX_BACKOFF, delay * 2)
            return delay
        finally:
            self._running.release()

    def _deliver(self, batch: DueBatch) -> None:
        if batch.nudges and not self._stop.is_set():
            try:
                self._notify()
            except Exception:  # other committed work still needs delivery
                _LOG.error("pickup_notify_failed")
        for job in batch.jobs:
            stopping = self._stop.is_set()
            try:
                if stopping:
                    self._cancel(job)
                else:
                    self._submit(job)
            except Exception:  # callback outcome is ambiguous, never resubmit
                _LOG.error("pickup_cancel_failed" if stopping else "pickup_submit_failed")
