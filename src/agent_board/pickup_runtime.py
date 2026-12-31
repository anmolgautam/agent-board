"""Connect committed pickup reservations to the bounded local worker."""

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import sqlite3
from threading import Lock
from typing import TYPE_CHECKING, Protocol

from . import store_actions, store_wake, store_wake_delivery, store_wake_dispatch
from . import store_wake_recovery as recovery
from . import store_wake_budget as budget
from .codex_check import CodexCheck, Probe
from .errors import BoardError, Busy
from .paths import Paths
from .pickup_scheduler import PickupScheduler, WakeScheduler
from .pickup_worker import PickupWorker
from .presence import waiting_since
from .store import MAX_PAGE_SIZE, Store
from .store_identity import Session
from .store_pickup_due import DueBatch, Reserve, WakeStage
from .store_tx import LOCAL_SCOPE
from .wake_channel_registry import ChannelNotice, ChannelRegistry
from .store_wake_delivery import AttemptState, DeliveryOutcome, HandshakeReservation, ReminderDelivery
from .wake_codex import ConfirmedEnqueue, DoorbellJob, HandshakeJob, WakeJob, WakeResult, run_wake

from .store_wake_hold import coordinator_for, is_used
from .store_wake_limit import LimitHold
from .wake_lane import ChatLane, Ready, new_notice_id
from .wake_limits import LimitWatch
from .wake_methods import ROUTES, bound_kind, capabilities, matching, uses_connector
from .wake_opencode import OpenCode

if TYPE_CHECKING:
    from .server import BoardService

_WAKE_TIMEOUT = 15.0
_WAKE_SETTLE_MARGIN_SECONDS = 5.0
_DOORBELL_TIMEOUT = store_wake_dispatch.ATTEMPT_LEASE_SECONDS - _WAKE_SETTLE_MARGIN_SECONDS
_WAKE_MAINTENANCE_SECONDS = 30.0
_RECONCILE_WARNING_SECONDS = 3600.0
_DOORBELL_ITEM_LIMIT = 200
_CODEX_OUTCOMES: dict[str, store_wake_dispatch.Outcome] = {"unavailable": "failed", "spawn_failed": "failed"}
_TELLS_COORDINATOR = matching(lambda method: method.tells_coordinator and method.sends)
_LOG = logging.getLogger(__name__)
_Reservation = store_wake.Reservation | HandshakeReservation


def _own_lane(method: str) -> bool:
    """Whether a binding's host must never be reached through the shared worker, which runs Codex."""
    return method not in ROUTES and capabilities(method).own_lane


@dataclass(frozen=True, slots=True)
class _TerminalJob:
    handle: str = field(repr=False)
    binding: str = field(repr=False)
    notice: ChannelNotice = field(repr=False)


class ReminderRunner(Protocol):
    """Run an eligible reminder using the local adapter's fixed template."""

    def __call__(self, job: WakeJob | HandshakeJob, *, timeout: float) -> WakeResult: ...


class DutyCount(Protocol):
    """Count current duties through the attempted mark without acknowledging them."""

    def __call__(self, db: sqlite3.Connection, actor: str, channel: str, *, after: int, through: int) -> int: ...


class _Doorbells:
    def __init__(
        self, store: Store, duties: store_wake_dispatch.DutyQuery, count: DutyCount,
        listener_live: Callable[[str, str], bool],
        channel_connected: Callable[[str, str, str], bool],
        send: Callable[[store_wake_dispatch.Dispatch, int, float], store_wake_dispatch.Outcome | ConfirmedEnqueue],
        lane: Callable[["_Doorbells"], ChatLane] | None = None, codex_ready: Callable[[], bool] = lambda: False,
    ) -> None:
        self._store = store
        self._codex_ready = codex_ready
        self._duties = duties
        self._count = count
        self._listener_live = listener_live
        self._channel_connected = channel_connected
        self._send = send
        self._next_maintenance = 0.0
        self._next_codex_notice = float("inf")
        self._reconcile_warnings: dict[str, float] = {}
        self._reconnect_lock = Lock()
        self._next_reconnect: OrderedDict[store_wake_dispatch.BindingKey, float] = OrderedDict()
        self.lane = lane(self) if lane is not None else None
        self.limits = LimitWatch(store, listener_live)
        self.scheduler = WakeScheduler(self._scan, self.deliver, clock=store._clock.now)
        store.configure_wake_dispatch(duties, self.scheduler.signal)

    def _warn_reconcile_failure(self, agent: str, now: float) -> None:
        # Expire warnings after an hour and allow a fresh warning if the clock was set back.
        self._reconcile_warnings = {
            name: warned_at for name, warned_at in self._reconcile_warnings.items()
            if 0 <= now - warned_at < _RECONCILE_WARNING_SECONDS
        }
        # Keep recent keys through churn so an overflow cannot cause repeated warnings.
        if agent not in self._reconcile_warnings and len(self._reconcile_warnings) < store_wake_dispatch.READY_CAPACITY:
            self._reconcile_warnings[agent] = now
            _LOG.warning("wake_reconcile_agent_failed code=integrity_error agent=%s", agent)

    def _notify_codex_target(self, target: sqlite3.Row, now: float, missed_by: float) -> None:
        db = self._store._db
        key = store_wake_dispatch.BindingKey(target["agent"], target["generation"])
        if store_wake_dispatch.binding(db, key, now) is None:
            return
        channel = target["channel"]
        if (recipient := coordinator_for(self._store, key.agent, channel)) is None:
            return
        for row in store_actions.codex_outstanding_ranges(db, key.agent, key.generation, channel,
                                                           target["newest_event_id"] or 0, missed_by=missed_by):
            event = self._store._write_event(
                row["thread_id"], "post", None, row["state"], now,
                {"text": f"Wake for {key.agent} still has unresolved work through e-{row['event_id']}."},
                {recipient}, cause=row["event_id"],
            )
            db.execute("UPDATE wake_dispatch_attempts SET coordinator_notice_id=? WHERE id=?",
                       (int(event.id[2:]), row["id"]))

    def _missed_codex_notices(self, now: float) -> float:
        db = self._store._db
        missed_by = now - recovery.CODEX_RETRY_DELAYS[0]
        targets = db.execute(
            f"""SELECT d.agent,d.generation,w.channel,d.newest_event_id FROM wake_targets w
               JOIN wake_dispatch d USING(agent,generation) WHERE w.method{_TELLS_COORDINATOR}
                 AND w.state='verified' AND w.expires_at>? AND EXISTS (
                    SELECT 1 FROM wake_dispatch_attempts a WHERE a.agent=d.agent AND a.generation=d.generation
                    AND a.at<=? AND a.state IN ('sent','uncertain','needs_permission') AND a.coordinator_notice_id IS NULL)
               ORDER BY w.agent LIMIT ?""",  # noqa: S608 - the condition comes from the method table
            (now, missed_by, store_wake.MAX_ACTIVE_BINDINGS),
        )
        for target in targets:
            written = len(self._store._written)
            db.execute("SAVEPOINT codex_notice_target")
            try:
                self._notify_codex_target(target, now, missed_by)
            except (BoardError, sqlite3.Error):
                db.execute("ROLLBACK TO codex_notice_target")
                del self._store._written[written:]
                _LOG.warning("wake_coordinator_notice_failed")
            finally:
                db.execute("RELEASE codex_notice_target")

        # Discover upcoming deadlines during maintenance, then check at the first
        # scheduler tick after the deadline even if the next maintenance is later.
        upcoming = db.execute(
            f"""SELECT min(a.at) FROM wake_targets w JOIN wake_dispatch_attempts a USING(agent,generation)
               WHERE w.method{_TELLS_COORDINATOR} AND w.state='verified' AND w.expires_at>?
                 AND a.at>? AND a.state IN ('sent','uncertain','needs_permission') AND a.coordinator_notice_id IS NULL""",  # noqa: S608
            (now, missed_by),
        ).fetchone()[0]
        return float(upcoming) + recovery.CODEX_RETRY_DELAYS[0] if upcoming is not None else float("inf")

    def _scan(self) -> list[store_wake_dispatch.BindingKey]:
        with self._store._read() as now:
            # A clock that was set back must not stop the maintenance until it has caught up.
            maintenance = not 0 < self._next_maintenance - now <= _WAKE_MAINTENANCE_SECONDS
            notify_due = now >= self._next_codex_notice
            repair = maintenance or notify_due or store_wake_dispatch.timers_due(self._store._db, now)
        if repair:
            with self._store.transaction(LOCAL_SCOPE, write=True) as tx:
                now = tx.now
                store_wake_dispatch.release_stalls(self._store._db, now)
                store_wake_dispatch.release_expired_holds(self._store._db, now)
                if maintenance:
                    store_wake_dispatch.recover(self._store._db, now, startup=False)
                    store_wake_dispatch.prune(self._store._db, now)
                    if self._codex_ready():
                        store_wake_dispatch.offer_held(self._store._db, now)
                    recovery.prune(self._store._db, now, 500)
                    budget.prune(self._store._db, now)
                    recovery.reconcile(self._store._db, tx, store_wake.MAX_ACTIVE_BINDINGS, self._warn_reconcile_failure)
                    self._next_maintenance = now + _WAKE_MAINTENANCE_SECONDS
                if maintenance or notify_due:
                    self._next_codex_notice = self._missed_codex_notices(now)
        if maintenance and self.lane is not None:
            self.lane.maintain()
        with self._store._read() as now:
            db = self._store._db
            ready: list[store_wake_dispatch.BindingKey] = []
            closed: list[store_wake_dispatch.BindingKey] = []
            for key in store_wake_dispatch.due(db, now):
                (ready if budget.available_at(db, key.agent, now) <= now else closed).append(key)
            candidates: dict[store_wake_dispatch.BindingKey, store_wake_dispatch.Binding] = {}
            for row in db.execute(recovery.DUE_QUERY, (now, store_wake_dispatch.READY_CAPACITY)):
                key = store_wake_dispatch.BindingKey(row["agent"], row["generation"])
                if key not in ready:
                    target = store_wake_dispatch.binding(db, key, now)
                    if target is not None:
                        candidates[key] = target
        # Lock order: the board wait condition, then the Store lock. The listener
        # check may take the wait condition, so it runs with no Store lock held.
        quiet = [target for key, target in candidates.items() if not self._listener_live(key.agent, target.handle)]
        if quiet:
            with self._store._read() as now:
                db = self._store._db
                for target in quiet:
                    key = target.key
                    if store_wake_dispatch.binding(db, key, now) != target:
                        continue
                    if budget.available_at(db, key.agent, now) > now:
                        closed.append(key)
                    elif recovery.offer(db, key.agent, key.generation, target.channel, target.method, now):
                        ready.append(key)
        self.limits.look(closed)
        return ready[:store_wake_dispatch.READY_CAPACITY]

    def deliver(self, key: store_wake_dispatch.BindingKey, ready: Ready | None = None) -> bool:
        """Send one due notice. ``ready`` runs first in the leasing transaction and can stop it.

        A method with its own lane is only offered to that lane, which calls back with ``ready``.
        """
        with self._store._read() as now:
            target = store_wake_dispatch.binding(self._store._db, key, now)
        if ready is None and target is not None and capabilities(target.method).own_lane:
            if self.lane is not None:
                self.lane.offer(key)
            return False
        listener_live = target is not None and self._listener_live(key.agent, target.handle)
        with self._store._write() as now:
            db = self._store._db
            if ready is not None and not listener_live and not ready(db, now):
                return False
            marks = store_wake_dispatch.due_marks(db, key, now)
            target = store_wake_dispatch.binding(db, key, now)
            if target is None or listener_live:
                store_wake_dispatch.begin(db, key, now, listener_live=listener_live)
                return False
            reminder = None
            if marks is None or capabilities(target.method).combines_reminder:
                reminder = recovery.offer(db, key.agent, key.generation, target.channel, target.method, now)
            # One due Channel notice can cover the new forward work and advance the
            # older reminder. Keep forward priority if the bounded reminder misses it.
            if marks is not None and (reminder is None or reminder.through != marks[1]):
                after, through = marks
                item_count = self._count(db, key.agent, target.channel, after=after, through=through)
                if not item_count:
                    store_wake_dispatch.discard_resolved(db, key)
                    return True
                if item_count > _DOORBELL_ITEM_LIMIT:
                    through = self._slice_last(db, target, after)
                    item_count = _DOORBELL_ITEM_LIMIT
                job = store_wake_dispatch.begin(db, key, now, through=through)
            else:
                if reminder is None or store_wake_dispatch.next_allowed(db, key, now) > now:
                    return False
                reservation = recovery.lease(
                    db, key.agent, key.generation, reminder, now, now + store_wake_dispatch.ATTEMPT_LEASE_SECONDS
                )
                if reservation is None:
                    return False
                attempt, logical = reservation
                job = store_wake_dispatch.issue_grant(db, attempt, target, reminder.through, now, logical)
                item_count = reminder.count
        if job is None:
            return False
        outcome: store_wake_dispatch.Outcome = "uncertain"
        native_item_id = None
        try:
            listening = self._listener_live(key.agent, job.binding.handle)
            with self._store._write() as now:
                db = self._store._db
                if job.reminder_notice_id is not None:
                    current = store_wake_dispatch.binding(db, key, now) == job.binding
                    item_count = recovery.send_count(db, job.attempt_id, key.agent, key.generation, target.channel, now)
                else:
                    current = store_wake_dispatch.can_send(db, job, now)
                    item_count = min(
                        item_count,
                        self._count(
                            db, key.agent, target.channel, after=marks[0] if marks else 0, through=job.event_id
                        ),
                    )
                emitting = current and item_count and not listening and store_wake_dispatch.mark_emitting(db, job, now)
                if emitting and capabilities(target.method).stores_notice_id:
                    job = store_wake_dispatch.store_notice_id(db, job, new_notice_id())
            if emitting:
                result = self._send(job, item_count, _DOORBELL_TIMEOUT)
                if isinstance(result, ConfirmedEnqueue):
                    native_item_id, outcome = result.item_id, "sent"
                else:
                    outcome = result
            else:
                outcome = "cancelled"
        finally:
            with self._store._write() as now:
                db = self._store._db
                settled = store_wake_dispatch.finish(db, job, outcome, now)
                if settled and native_item_id is not None:
                    db.execute("UPDATE wake_dispatch_attempts SET native_item_id=? WHERE id=?", (native_item_id, job.attempt_id))
                if settled and store_wake_dispatch.binding(db, key, now) == job.binding:
                    if job.reminder_notice_id is not None:
                        recovery.settle(db, job.attempt_id, target.channel, target.method, outcome, now)
                    elif outcome in ("sent", "uncertain", "needs_permission"):
                        watched = recovery.watch(
                            db, key.agent, key.generation, target.channel, target.method, job.attempt_id, job.event_id, now
                        )
                        if not watched and not self._count(db, key.agent, target.channel, after=0, through=job.event_id):
                            recovery.release_resolved_send(db, key.agent, key.generation, job.event_id, now)
            _LOG.info("wake_doorbell generation=%d outcome=%s", key.generation, outcome)
        return settled

    def codex_is_back(self) -> None:
        """Offer the work that waited for the Codex program with the next scan, not with the next maintenance."""
        self._next_maintenance = 0.0
        self.scheduler.signal()

    def _slice_last(self, db: sqlite3.Connection, target: store_wake_dispatch.Binding, after: int) -> int:
        remaining = _DOORBELL_ITEM_LIMIT
        while remaining:
            limit = min(remaining, MAX_PAGE_SIZE)
            page = self._duties(db, target.key.agent, target.channel, after=after, limit=limit)
            if len(page) != limit:
                raise sqlite3.IntegrityError("Wake duty count changed within the dispatch transaction")
            after = page[-1]
            remaining -= limit
        return after

    def seen(self, session: Session) -> None:
        with self._store._read() as now:
            active = self._store._db.execute(
                """SELECT w.generation,w.expires_at,w.method,w.thread_uuid,d.state AS delivery
                   FROM wake_targets w LEFT JOIN wake_dispatch d USING(agent,generation)
                   WHERE w.agent=? AND w.session_handle=? AND w.generation>0 AND w.state='verified' AND w.expires_at>?""",
                (session.name, session.handle, now),
            ).fetchone()
        if active is None:
            return
        key = store_wake_dispatch.BindingKey(session.name, active["generation"])
        own_lane = capabilities(active["method"]).own_lane
        if own_lane and self.lane is not None:
            self.lane.seen(key)
        interval = store_wake.BINDING_RENEW_INTERVAL_SECONDS
        renewal_due = active["expires_at"] <= now + store_wake.BINDING_LEASE_SECONDS - interval
        # A chat with its own lane is looked at again there, and only that look may release its work.
        reconnect_ready = active["delivery"] == "deferred" and not own_lane and (
            not uses_connector(active["method"]) or (active["thread_uuid"] is not None and self._channel_connected(
                session.name, session.handle, active["thread_uuid"],
            ))
        )
        if not renewal_due and not reconnect_ready:
            return
        with self._reconnect_lock:
            reoffer = reconnect_ready and self._next_reconnect.get(key, 0.0) <= now
            if not renewal_due and not reoffer:
                return
            with self._store._write() as now:
                self._store.authenticate(session)
                if renewal_due:
                    store_wake.renew_binding_lease(self._store._db, session.name, session.handle, now, kind=bound_kind(active["method"]))
                ready = reoffer and store_wake_dispatch.reconnect(self._store._db, session.name, session.handle, now)
            if ready:
                self._next_reconnect[key] = now + interval
                self._next_reconnect.move_to_end(key)
                if len(self._next_reconnect) > store_wake.MAX_ACTIVE_BINDINGS:
                    self._next_reconnect.popitem(last=False)
        if ready:
            self.scheduler.signal()


class PickupRuntime:
    """Own one scheduler and worker for one server lifetime."""

    def __init__(
        self, store: Store, paths: Paths, notify_waiters: Callable[[], None], *,
        begin_reminder: Callable[[store_wake.Reservation], ReminderDelivery | None] | None = None,
        settle: Callable[[_Reservation, AttemptState, DeliveryOutcome], None] | None = None,
        runner: ReminderRunner = run_wake,
        reserve: Reserve = store_wake.reserve,
        version_probe: Probe | None = None,
    ) -> None:
        self._store = store
        self._paths = paths
        self._begin_reminder = begin_reminder if begin_reminder is not None else self._begin
        self._settle = settle if settle is not None else self._finish
        self._runner = runner
        self._codex = CodexCheck(paths.codex_path_file, paths.state, version_probe)
        self._lifecycle = Lock()
        self._shutdown = Lock()
        self._started = False
        self._closing = False
        self._wake_available = False
        self._doorbells: _Doorbells | None = None
        self.channels = ChannelRegistry()
        self.chats = OpenCode(paths.opencode_path_file, paths.state)
        self._reserve = reserve
        self._worker: PickupWorker[_Reservation | CodexCheck] = PickupWorker(self._dispatch, self._cancel, self._overflow)
        self._scheduler = PickupScheduler(self._due, notify_waiters, self._submit, self._cancel)

    def configure_wake(
        self, duties: store_wake_dispatch.DutyQuery, count: DutyCount, listener_live: Callable[[str, str], bool],
        send: Callable[[store_wake_dispatch.Dispatch, int, float], store_wake_dispatch.Outcome | ConfirmedEnqueue],
    ) -> None:
        """Supply milestone doorbell routing before the server starts."""
        self._doorbells = _Doorbells(
            self._store, duties, count, listener_live, self.channels.connected, send,
            lambda doorbells: ChatLane(self._store, self.chats, listener_live, doorbells.deliver, self._settle),
            lambda: self._wake_available,
        )

    def configure_host_wake(self, board: "BoardService") -> None:
        """Connect production socket presence, duty projection and host adapters."""
        def live_listener(actor: str, handle: str) -> bool:
            with board._changed:
                ticket = board._waits.get(actor)
                return (ticket is not None and ticket.handle == handle) or waiting_since(
                    live_handle=handle, monotonic_now=board._episode_clock(), last_wait=board._last_wait.get(actor),
                ) is not None

        def send_codex(target: store_wake_dispatch.Binding, count: int, timeout: float) -> WakeResult:
            job = DoorbellJob(count, target.thread, self._paths.codex_path_file, self._paths.state)
            return run_wake(job, timeout=timeout)

        self.configure_wake(
            store_actions.wake_duty_ids, store_actions.wake_duty_count, live_listener,
            lambda job, count, timeout: self.send_doorbell(job, count, timeout, codex=send_codex),
        )

    def send_doorbell(
        self, job: store_wake_dispatch.Dispatch, count: int, timeout: float, *,
        codex: Callable[[store_wake_dispatch.Binding, int, float], WakeResult],
    ) -> store_wake_dispatch.Outcome | ConfirmedEnqueue:
        """Deliver close to the bound window and distinguish rejection from uncertain delivery."""
        target = job.binding
        ability = capabilities(target.method)
        if ability.needs_connector:
            notice = ChannelNotice(job.attempt_id, count=count, generation=target.key.generation)
            channel_outcome = self.channels.send(target.key.agent, target.handle, target.thread, notice, timeout=timeout)
            if channel_outcome == "unavailable":
                return "deferred"
            if channel_outcome in {"timeout", "rate_limited"}:
                return "failed"
            if channel_outcome == "sent":
                return "sent"
            if channel_outcome == "cancelled":
                return "cancelled"
            return "uncertain"
        if ability.own_lane:
            return self.lane.send(job, count) if self.lane is not None else "failed"
        if not self._wake_available:
            return "deferred"
        result = codex(target, count, timeout)
        if result.outcome == "sent" and result.native_item_id is not None:
            return ConfirmedEnqueue(result.native_item_id)
        return _CODEX_OUTCOMES.get(result.outcome, "uncertain")

    def binding_seen(self, session: Session) -> None:
        """Reoffer deferred work after authenticated activity from its bound session."""
        if self._doorbells is not None:
            try:
                self._doorbells.seen(session)
            except Busy as error:
                _LOG.warning("wake_binding_seen_failed code=%s", error.code)

    def signal_wake(self) -> None:
        """Recheck the durable wake queue after an external committed operation."""
        if self._doorbells is not None:
            self._doorbells.scheduler.signal()

    def limit_hold(self, agent: str, generation: int) -> LimitHold | None:
        """Return the wake limit that keeps this binding's work back, as the last scan found it."""
        return self._doorbells.limits.hold(agent, generation) if self._doorbells is not None else None

    def hold_reason(self, agent: str, generation: int) -> str | None:
        """Return why this binding's own lane keeps its work back, if it found a reason."""
        return self.lane.reason(agent, generation) if self.lane is not None else None

    def last_ran(self, agent: str, generation: int) -> float | None:
        """Return when a look last found that a turn of this binding's chat runs."""
        return self.lane.last_ran(agent, generation) if self.lane is not None else None

    @property
    def lane(self) -> ChatLane | None:
        """The worker for chats whose host answers slowly."""
        return self._doorbells.lane if self._doorbells is not None else None

    def _due(self) -> DueBatch:
        """Offer a due check of the Codex program to the worker, then run the due reminders."""
        if not self._wake_available and self._codex.take(self._store._clock.now()) and not self._worker.submit(self._codex):
            self._codex.drop()
        return self._store.pickup_due(reserve=self._enabled_reserver())

    def _enabled_reserver(self) -> Reserve | None:
        return self._reserve_connected if self._wake_available or self.channels.active() else None

    def _reserve_connected(
        self, db: sqlite3.Connection, pickup_id: int, stage: WakeStage, agent: str, now: float,
    ) -> object | None:
        target = db.execute(
            "SELECT method,session_handle,thread_uuid,generation FROM wake_targets WHERE agent=?", (agent,),
        ).fetchone()
        if target is not None and target["generation"] > 0:
            return None
        if target is not None and uses_connector(target["method"]):
            if not self.channel_connected(agent, target["session_handle"], target["thread_uuid"]):
                return None
        elif not self._wake_available or (target is not None and _own_lane(target["method"])):
            return None
        return self._reserve(db, pickup_id, stage, agent, now)

    def channel_connected(self, actor: str, handle: str, binding: str) -> bool:
        """Test whether this exact terminal binding has a live connector."""
        return self.channels.connected(actor, handle, binding)

    @property
    def wake_available(self) -> bool:
        """Whether the last check verified the configured wake executable."""
        return self._wake_available

    @property
    def codex_reason(self) -> str | None:
        """Why Codex cannot be woken now, as a code without a path."""
        return None if self.wake_available else self._codex.reason

    def start(self) -> bool:
        """Recover and start once, while the caller owns the server lifetime lock."""
        with self._lifecycle:
            if self._started or self._closing:
                return False
            self._wake_available = self._codex.look(self._store._clock.now())
            with self._store._write() as now:
                store_wake.recover_startup(self._store._db)
                if self._doorbells is not None:
                    store_wake_dispatch.recover(self._store._db, now)
                lane = self.lane if is_used(self._store._db) else None
            if lane is not None:
                lane.start()
            if not self._worker.start():
                self._closing = True
                return False
            if self._scheduler.start() and (self._doorbells is None or self._doorbells.scheduler.start()):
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
        self._codex.stop()
        with self._lifecycle:
            self._closing = True
        if not self._shutdown.acquire(blocking=False):
            return False
        try:
            return self._stop_components()
        finally:
            self._shutdown.release()

    def wait_closed(self) -> None:
        """Wait from the deferred shutdown owner until both components finish."""
        self._codex.stop()
        with self._lifecycle:
            self._closing = True
        with self._shutdown:
            while not self._stop_components():
                continue

    def _stop_components(self) -> bool:
        scheduler_stopped = self._scheduler.stop()
        wake_stopped = self._doorbells is None or self._doorbells.scheduler.stop()
        lane_stopped = self.lane is None or self.lane.stop()
        self.channels.close()
        worker_stopped = self._worker.stop()
        return scheduler_stopped and worker_stopped and wake_stopped and lane_stopped

    def enqueue_handshake(self, reservation: HandshakeReservation) -> bool:
        """Offer a committed and still-current handshake to the worker."""
        with self._store._read() as now:
            binding = self._store._db.execute(
                "SELECT method,session_handle,thread_uuid FROM wake_targets WHERE agent=?", (reservation.agent,),
            ).fetchone()
            available = self._wake_available
            lane = self.lane
            own_lane = binding is not None and _own_lane(binding["method"])
            if binding is not None and uses_connector(binding["method"]):
                available = self.channel_connected(reservation.agent, binding["session_handle"], binding["thread_uuid"])
            elif own_lane:
                available = lane is not None
            current = store_wake_delivery.handshake_is_current(self._store._db, reservation, now)
        if not available:
            self._settle(reservation, "reserved", "unavailable")
            return False
        if not current:
            self._cancel(reservation)
            return False
        return lane.confirm(reservation) if own_lane and lane is not None else self._worker.submit(reservation)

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

    def _overflow(self, reservation: _Reservation | CodexCheck) -> None:
        if not isinstance(reservation, CodexCheck):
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
                if uses_connector(binding["method"]):
                    return _TerminalJob(binding["session_handle"], thread_id,
                                        ChannelNotice(reservation.attempt_id, nonce=reservation.nonce))
            return HandshakeJob(thread_id, reservation.nonce, config, cwd, f"{reservation.agent}@{binding['session_handle']}")
        delivery = self._begin_reminder(reservation)
        if delivery is None:
            return None
        if uses_connector(delivery.method):
            return _TerminalJob(delivery.session_handle, delivery.thread_id,
                                ChannelNotice(reservation.attempt_id, event_number=delivery.event_number))
        return WakeJob(delivery.event_number, delivery.thread_id, config, cwd)

    def _dispatch(self, reservation: _Reservation | CodexCheck) -> None:
        if isinstance(reservation, CodexCheck):
            if reservation.run():
                self._wake_available = True
                if self._doorbells is not None:
                    self._doorbells.codex_is_back()
            return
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
                match result.outcome:
                    case "sent" | "failed" | "timeout" as reported:
                        outcome = reported
                    case _:
                        outcome = "unavailable"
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
