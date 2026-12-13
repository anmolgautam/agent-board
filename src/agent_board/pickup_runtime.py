"""Connect committed pickup reservations to the bounded local worker."""

from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import sqlite3
from pathlib import Path
from threading import Lock
from typing import Protocol

from . import store_wake, store_wake_delivery
from .paths import Paths
from .pickup_scheduler import PickupScheduler
from .pickup_worker import PickupWorker
from .store import Store
from .store_pickup_due import Reserve, WakeStage
from .wake_channel_registry import ChannelNotice, ChannelRegistry
from .store_wake_delivery import AttemptState, DeliveryOutcome, HandshakeReservation, ReminderDelivery
from .wake_codex import HandshakeJob, VersionStatus, WakeJob, WakeResult, probe_codex_version, run_wake

_WAKE_TIMEOUT = 15.0
_LOG = logging.getLogger(__name__)
_Reservation = store_wake.Reservation | HandshakeReservation


@dataclass(frozen=True, slots=True)
class _TerminalJob:
    handle: str = field(repr=False)
    binding: str = field(repr=False)
    notice: ChannelNotice = field(repr=False)


class ReminderRunner(Protocol):
    """Run an eligible reminder using the local adapter's fixed template."""

    def __call__(self, job: WakeJob | HandshakeJob, *, timeout: float) -> WakeResult: ...


class PickupRuntime:
    """Own one scheduler and worker for one server lifetime."""

    def __init__(
        self, store: Store, paths: Paths, notify_waiters: Callable[[], None], *,
        begin_reminder: Callable[[store_wake.Reservation], ReminderDelivery | None] | None = None,
        settle: Callable[[_Reservation, AttemptState, DeliveryOutcome], None] | None = None,
        runner: ReminderRunner = run_wake,
        reserve: Reserve = store_wake.reserve,
        version_probe: Callable[[Path, Path], VersionStatus] = probe_codex_version,
    ) -> None:
        self._store = store
        self._paths = paths
        self._begin_reminder = begin_reminder if begin_reminder is not None else self._begin
        self._settle = settle if settle is not None else self._finish
        self._runner = runner
        self._version_probe = version_probe
        self._lifecycle = Lock()
        self._shutdown = Lock()
        self._started = False
        self._closing = False
        self._wake_available = False
        self.channels = ChannelRegistry()
        self._reserve = reserve
        self._worker: PickupWorker[_Reservation] = PickupWorker(self._dispatch, self._cancel, self._overflow)
        self._scheduler = PickupScheduler(
            lambda: store.pickup_due(reserve=self._enabled_reserver()),
            notify_waiters, self._submit, self._cancel,
        )

    def _enabled_reserver(self) -> Reserve | None:
        return self._reserve_connected if self._wake_available or self.channels.active() else None

    def _reserve_connected(
        self, db: sqlite3.Connection, pickup_id: int, stage: WakeStage, agent: str, now: float,
    ) -> object | None:
        target = db.execute(
            "SELECT method,session_handle,thread_uuid FROM wake_targets WHERE agent=?", (agent,),
        ).fetchone()
        if target is not None and target["method"] == "claude_channel":
            if not self.channel_connected(agent, target["session_handle"], target["thread_uuid"]):
                return None
        elif not self._wake_available:
            return None
        return self._reserve(db, pickup_id, stage, agent, now)

    def channel_connected(self, actor: str, handle: str, binding: str) -> bool:
        """Test whether this exact terminal binding has a live connector."""
        return self.channels.connected(actor, handle, binding)

    @property
    def wake_available(self) -> bool:
        """Whether startup verified the configured wake executable."""
        return self._wake_available

    def start(self) -> bool:
        """Recover and start once, while the caller owns the server lifetime lock."""
        with self._lifecycle:
            if self._started or self._closing:
                return False
            version = self._version_probe(self._paths.codex_path_file, self._paths.state)
            self._wake_available = version == "supported"
            if version == "unavailable":
                _LOG.info("wake_runtime_%s", version)
            elif version == "unsupported":
                _LOG.warning("wake_runtime_%s", version)
            with self._store._write():
                store_wake.recover_startup(self._store._db)
            if not self._worker.start():
                self._closing = True
                return False
            if self._scheduler.start():
                self._started = True
                return True
            self._closing = True
        self.stop()
        return False

    def stop(self) -> bool:
        """Close intake and report whether Store resources can be released.

        Joins are bounded by each component. Pending cancellation runs on this
        caller and its duration is separate from the join budgets.
        """
        with self._lifecycle:
            self._closing = True
        self.channels.close()
        if not self._shutdown.acquire(blocking=False):
            return False
        try:
            return self._stop_components()
        finally:
            self._shutdown.release()

    def wait_closed(self) -> None:
        """Wait from the deferred shutdown owner until both components finish."""
        with self._lifecycle:
            self._closing = True
        with self._shutdown:
            while not self._stop_components():
                continue

    def _stop_components(self) -> bool:
        scheduler_stopped = self._scheduler.stop()
        worker_stopped = self._worker.stop()
        return scheduler_stopped and worker_stopped

    def enqueue_handshake(self, reservation: HandshakeReservation) -> bool:
        """Offer a committed and still-current handshake to the worker."""
        with self._store._read() as now:
            binding = self._store._db.execute(
                "SELECT method,session_handle,thread_uuid FROM wake_targets WHERE agent=?", (reservation.agent,),
            ).fetchone()
            available = self._wake_available
            if binding is not None and binding["method"] == "claude_channel":
                available = self.channel_connected(reservation.agent, binding["session_handle"], binding["thread_uuid"])
            current = store_wake_delivery.handshake_is_current(self._store._db, reservation, now)
        if not available:
            self._settle(reservation, "reserved", "unavailable")
            return False
        if not current:
            self._cancel(reservation)
            return False
        return self._worker.submit(reservation)

    def _submit(self, reservation: object) -> bool:
        if not isinstance(reservation, store_wake.Reservation):
            return False
        return self._worker.submit(reservation)

    def _finish(self, reservation: _Reservation, expected: AttemptState, outcome: DeliveryOutcome) -> None:
        # Dispatch, cancel and overflow run on different threads and share this Store writer.
        with self._store._write():
            store_wake_delivery.finish_delivery(self._store._db, reservation.attempt_id, expected, outcome)

    def _cancel(self, reservation: object) -> None:
        if isinstance(reservation, (store_wake.Reservation, HandshakeReservation)):
            self._settle(reservation, "reserved", "cancelled")

    def _overflow(self, reservation: _Reservation) -> None:
        self._settle(reservation, "reserved", "rate_limited")

    def _begin(self, reservation: store_wake.Reservation) -> ReminderDelivery | None:
        with self._store._write() as now:
            return store_wake_delivery.begin_reminder(self._store._db, reservation, now)

    def _job(self, reservation: _Reservation) -> WakeJob | HandshakeJob | _TerminalJob | None:
        config = self._paths.codex_path_file
        cwd = self._paths.state
        if isinstance(reservation, HandshakeReservation):
            with self._store._write() as now:
                db = self._store._db
                thread_id = store_wake_delivery.begin_handshake(db, reservation, now)
                if thread_id is None:
                    return None
                binding = db.execute("SELECT method,session_handle FROM wake_targets WHERE agent=?", (reservation.agent,)).fetchone()
                if binding["method"] == "claude_channel":
                    return _TerminalJob(binding["session_handle"], thread_id,
                                        ChannelNotice(reservation.attempt_id, nonce=reservation.nonce))
            return HandshakeJob(thread_id, reservation.nonce, config, cwd)
        delivery = self._begin_reminder(reservation)
        if delivery is None:
            return None
        if delivery.method == "claude_channel":
            return _TerminalJob(delivery.session_handle, delivery.thread_id,
                                ChannelNotice(reservation.attempt_id, event_number=delivery.event_number))
        return WakeJob(delivery.event_number, delivery.thread_id, config, cwd)

    def _dispatch(self, reservation: _Reservation) -> None:
        job = self._job(reservation)
        if job is None:
            return
        outcome: DeliveryOutcome = "ambiguous"
        exit_class = "-"
        try:
            if isinstance(job, _TerminalJob):
                outcome = self.channels.send(reservation.agent, job.handle, job.binding, job.notice, timeout=_WAKE_TIMEOUT)
            else:
                result = self._runner(job, timeout=_WAKE_TIMEOUT)
                outcome = result.outcome
                exit_class = result.exit_class or "-"
        finally:
            request = f"e-{job.event_number}" if isinstance(job, WakeJob) else "-"
            if isinstance(job, _TerminalJob) and job.notice.event_number is not None:
                request = f"e-{job.notice.event_number}"
            stage = reservation.stage if isinstance(reservation, store_wake.Reservation) else "H"
            _LOG.info(
                "wake_attempt agent=%s request=%s stage=%s outcome=%s exit=%s",
                reservation.agent, request, stage, outcome, exit_class,
            )
            self._settle(reservation, "dispatching", outcome)
