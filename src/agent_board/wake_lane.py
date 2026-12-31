"""Send to chats whose host answers slowly, apart from every other wake.

One worker looks at a chat, decides, and sends at most one notice. It holds no lock and no lease while
the host is asked. Codex and Claude notices never wait for it: they have their own workers.
"""

from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
import logging
import secrets
import sqlite3
from threading import Condition, Thread, current_thread
from time import monotonic
from typing import Protocol

from . import store_wake_delivery, store_wake_dispatch as dispatch, store_wake_hold as holds
from .errors import BoardError
from .store import Store
from .store_wake_delivery import AttemptState, DeliveryOutcome, HandshakeReservation
from .wake_codex import _DOORBELL, _HANDSHAKE
from .wake_opencode import HOST_REASONS, ChatLook, HostUnavailable, SendResult, in_project

ROUND_SECONDS = 15.0
_LOOK_SECONDS = 10.0
# One Git check and one send. Less than this left means that the next round starts with this chat.
_SEND_SECONDS = 4.0
REST_SECONDS = 30.0
LOOK_AGAIN_SECONDS = 600.0
# After a Stop a person's short turn can begin and end between two looks, so these come sooner for a day.
_STOPPED_LOOK_SECONDS = 120.0
_STOPPED_DAY_SECONDS = 86_400.0
_QUEUE_CAPACITY = 8
_JOIN_SECONDS = 2.0
_OUTCOMES: dict[SendResult, dispatch.Outcome] = {"accepted": "sent", "refused": "failed", "unknown": "uncertain"}
_CONFIRMED: dict[SendResult, DeliveryOutcome] = {"accepted": "sent", "refused": "unavailable", "unknown": "ambiguous"}
# A confirmation is not repeated when the turn ends, so its reason must not promise that.
_UNCONFIRMED = "interrupted_unconfirmed"
# These can pass by themselves within seconds, so the second look comes soon.
_MAY_PASS = frozenset({holds.UNKNOWN, "opencode_unclear"})
# These say nothing about the chat, so a hold that was found in it goes on behind them.
_SAYS_NOTHING = HOST_REASONS | {"opencode_unclear"}
# A notice that finds no recipient is tried again every ten minutes for a day.
_TELL_TRIES = 144
_LOG = logging.getLogger(__name__)
Ready = Callable[[sqlite3.Connection, float], bool]


class Chats(Protocol):
    """Read a chat and send it one notice, or raise ``HostUnavailable``."""

    def look(self, chat_id: str, notice_id: str | None = None, *, seconds: float = ...) -> ChatLook: ...

    def send(self, chat_id: str, notice_id: str, text: str) -> SendResult: ...


@dataclass(frozen=True, slots=True)
class Hold:
    """Why one binding waits. It is kept in memory only, and the next look finds it again."""

    generation: int
    reason: str
    looked: float
    look_at: float
    # When the coordinator hears about it, for a hold that only a person or the chat can end.
    tell_at: float | None = None
    tries_left: int = _TELL_TRIES
    # When the chat was first found stopped and at rest.
    rests_since: float | None = None
    # The agent called the board after this hold began.
    used_since: bool = False


def new_notice_id() -> str:
    """Return a random id. A counted one could return after a database is restored, and the host would ignore it."""
    return f"msg_{secrets.token_hex(16)}"


def _pause(reason: str, is_new: bool, now: float, rests_since: float | None) -> float:
    """Return how long a hold waits for its next look, unless something else asks for one before."""
    if reason == holds.INTERRUPTED and rests_since is not None:
        rested = now - rests_since
        # Half a minute, a minute, then every two.
        return min(_STOPPED_LOOK_SECONDS, REST_SECONDS + rested) if rested < _STOPPED_DAY_SECONDS else LOOK_AGAIN_SECONDS
    # These end by themselves, or may pass within seconds.
    soon = reason in (holds.RUNS_AGAIN, holds.ASKS, "opencode_stopped") or (reason in _MAY_PASS and is_new)
    return REST_SECONDS if soon else LOOK_AGAIN_SECONDS


class ChatLane:
    """Own the one worker that asks the host, and the reasons for the holds it found."""

    def __init__(
        self, store: Store, chats: Chats, listener_live: Callable[[str, str], bool],
        deliver: Callable[[dispatch.BindingKey, Ready], bool],
        settle: Callable[[HandshakeReservation, AttemptState, DeliveryOutcome], None],
    ) -> None:
        self._store = store
        self._chats = chats
        self._listener_live = listener_live
        self._deliver = deliver
        self._settle = settle
        self._changed = Condition()
        self._due: OrderedDict[dispatch.BindingKey, bool] = OrderedDict()
        self._confirmations: deque[HandshakeReservation] = deque()
        self._holds: OrderedDict[str, Hold] = OrderedDict()
        # When a look last found a turn after a Stop, for each agent and generation. Its end comes at most one look later.
        self._ran: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._current: dispatch.BindingKey | None = None
        self._new_first = True
        self._maintenance = False
        self._rest_until = 0.0
        self._down: str | None = None
        self._stopping = False
        self._thread: Thread | None = None

    # What other threads call. None of it runs a program or waits for one.

    def start(self) -> bool:
        """Start the worker with the first binding that needs it."""
        with self._changed:
            if self._stopping:
                return False
            if self._thread is None:
                self._thread = Thread(target=self._run, name="wake-chat-lane", daemon=True)
                self._thread.start()
            return True

    def offer(self, key: dispatch.BindingKey) -> None:
        """Queue a due binding once. Its work stays in the database until the lane reaches it."""
        with self._changed:
            if key != self._current and key not in self._due and len(self._due) < dispatch.READY_CAPACITY:
                self._due[key] = False
                self._changed.notify()
        self.start()

    def confirm(self, reservation: HandshakeReservation) -> bool:
        """Queue one confirmation. A person waits for it, so it goes before the notices."""
        with self._changed:
            accepted = not self._stopping and len(self._confirmations) < _QUEUE_CAPACITY
            if accepted:
                # A new confirmation is on its way, so the words about the last one are out of date.
                self._holds.pop(reservation.agent, None)
                self._confirmations.append(reservation)
                self._changed.notify()
        if not accepted:
            self._settle(reservation, "reserved", "rate_limited")
            return False
        return self.start()

    def maintain(self) -> None:
        """Let the next round look again at what waits. Without a started lane nothing waits."""
        with self._changed:
            self._maintenance = self._thread is not None
            self._changed.notify()

    def seen(self, key: dispatch.BindingKey) -> None:
        """Note that the bound agent called the board, which is a reason to look again soon."""
        with self._changed:
            hold = self._holds.get(key.agent)
            if hold is not None and hold.generation == key.generation:
                self._holds[key.agent] = replace(hold, used_since=True, look_at=min(hold.look_at, hold.looked + REST_SECONDS))

    def reason(self, agent: str, generation: int) -> str | None:
        """Return the last found reason why this binding waits."""
        with self._changed:
            hold = self._holds.get(agent)
        return hold.reason if hold is not None and hold.generation == generation else None

    def last_ran(self, agent: str, generation: int) -> float | None:
        """Return when a look last saw that this binding's chat works, which only a stopped chat is asked for."""
        with self._changed:
            seen, ran_at = self._ran.get(agent, (0, None))
        return ran_at if seen == generation else None

    def send(self, job: dispatch.Dispatch, count: int) -> dispatch.Outcome:
        """Send one charged notice. Only a delivery that this lane started comes here."""
        if job.notice_id is None:
            return "failed"
        result = self._chats.send(job.binding.thread, job.notice_id, _DOORBELL.format(count=count))
        if result == "unknown":
            self._rest(None)
        return _OUTCOMES[result]

    def stop(self) -> bool:
        """Stop intake and report whether the worker has ended. A running command ends within its own limit."""
        with self._changed:
            self._stopping = True
            waiting = tuple(self._confirmations)
            self._confirmations.clear()
            self._due.clear()
            self._changed.notify_all()
            thread = self._thread
        for reservation in waiting:
            self._settle(reservation, "reserved", "cancelled")
        if thread is None:
            return True
        if thread is current_thread():
            return False
        thread.join(_JOIN_SECONDS)
        return not thread.is_alive()

    # The worker.

    def _run(self) -> None:
        while True:
            with self._changed:
                while not self._stopping and not self._has_work():
                    # A rest without a known reason leaves the notices waiting here.
                    self._changed.wait(max(0.05, self._rest_until - self._store._clock.now()) if self._due else None)
                if self._stopping:
                    return
            self.round()

    def _resting(self) -> bool:
        # The clock can be set back. A rest never lasts longer than it was meant to.
        return 0 < self._rest_until - self._store._clock.now() <= REST_SECONDS

    def _has_work(self) -> bool:
        return bool(self._confirmations or self._maintenance or (self._due and (self._down or not self._resting())))

    def _rest(self, reason: str | None) -> None:
        with self._changed:
            self._rest_until, self._down = self._store._clock.now() + REST_SECONDS, reason

    def round(self) -> None:
        """Serve the waiting confirmations, then the due bindings, oldest first, within one time limit."""
        ends = monotonic() + ROUND_SECONDS
        try:
            self._confirm_waiting(ends)
            with self._changed:
                maintenance, self._maintenance = self._maintenance, False
            if maintenance:
                self._maintain()
            while (left := ends - monotonic()) > _SEND_SECONDS and (taken := self._take()) is not None:
                key, again = taken
                try:
                    self._serve(key, min(_LOOK_SECONDS, left - _SEND_SECONDS), again=again)
                finally:
                    with self._changed:
                        self._current = None
        except BoardError as error:
            _LOG.warning("wake_lane_failed code=%s", error.code)
        except sqlite3.Error:
            _LOG.warning("wake_lane_failed code=storage_error")
        except Exception:
            _LOG.error("wake_lane_crashed")

    def _take(self) -> tuple[dispatch.BindingKey, bool] | None:
        with self._changed:
            if self._stopping or not self._due or (self._resting() and self._down is None):
                return None
            key = next(iter(self._due))
            if self._new_first:
                key = next((one for one, again in self._due.items() if not again), key)
            again = self._due.pop(key)
            # New work and looks at held chats take turns, so neither waits for the whole line of the other.
            self._new_first = again
            self._current = key
            return key, again

    def _serve(self, key: dispatch.BindingKey, seconds: float, *, again: bool) -> None:
        with self._store._read() as now:
            before = holds.before_look(self._store._db, key, now, again=again)
        if before is None:
            return
        if self._listener_live(key.agent, before.target.handle):
            self._deliver(key, lambda _db, _now: False)
            return
        if self._resting() and self._down is not None:
            self._hold(key, self._down)
            return
        chat, notice = before.target.thread, before.earlier.notice_id if before.earlier else None
        try:
            look = self._chats.look(chat, notice, seconds=seconds)
            moved = not look.is_archived and not in_project(look.folder, before.git_dir)
        except HostUnavailable as error:
            self._refused(before, error.reason, again=again)
            return
        earlier_hold = self._holds.get(key.agent)
        if look.runs_again and not look.asks_person:
            self._note_run(key)
        used_since = earlier_hold is not None and earlier_hold.used_since and earlier_hold.reason == holds.UNKNOWN
        found: list[holds.Decision] = []

        def ready(db: sqlite3.Connection, now: float) -> bool:
            found[:] = [holds.decide(db, before, look, now, moved=moved, used_since=used_since)]
            return found[0].next == "send"

        self._deliver(key, ready)
        if found and (reason := found[0].reason) is not None:
            self._remember(key, reason)
            if reason in holds.TOLD:
                self._tell_late(key)
        elif found:
            self._forget(key)

    def _refused(self, before: holds.Before, reason: str, *, again: bool) -> None:
        key = before.target.key
        if reason == "opencode_busy":
            # The look was cut short, so it says nothing. The binding is still due and comes back.
            if again:
                with self._changed:
                    self._due.setdefault(key, True)
            self._rest(None)
        elif reason == "opencode_gone":
            with self._store._write():
                ended = holds.end_gone(self._store._db, before.target)
            if ended:
                self._remember(key, reason)
        else:
            if reason in HOST_REASONS:
                self._rest(reason)
            self._hold(key, reason)

    def _hold(self, key: dispatch.BindingKey, reason: str) -> None:
        with self._store._write() as now:
            holds.hold(self._store._db, key, reason, now)
        self._remember(key, reason)

    def _remember(self, key: dispatch.BindingKey, reason: str) -> None:
        now = self._store._clock.now()
        with self._changed:
            old = self._holds.pop(key.agent, None)
            if old is not None and old.generation != key.generation:
                old = None
            is_new = old is None or old.reason != reason
            rests_since = old.rests_since if old is not None and (reason == holds.INTERRUPTED or reason in _SAYS_NOTHING) else None
            if reason == holds.INTERRUPTED:
                rests_since = min(now, now if rests_since is None else rests_since)
            look_at, tell_at, tries_left = now + _pause(reason, is_new, now, rests_since), None, _TELL_TRIES
            if old is not None and old.tell_at is not None and (reason in holds.TOLD or reason in _SAYS_NOTHING):
                # Never later than a full wait from now, also when the clock was set back.
                tell_at, tries_left = min(old.tell_at, now + holds.TOLD_AFTER_SECONDS), old.tries_left
            elif reason in holds.TOLD:
                tell_at = now + holds.TOLD_AFTER_SECONDS
            if reason in holds.TOLD and tries_left and tell_at is not None:
                # Only a look can confirm the hold, so there is one when the notice is due.
                look_at = min(look_at, max(tell_at, now + REST_SECONDS))
            self._holds[key.agent] = Hold(key.generation, reason, now, look_at, tell_at, tries_left, rests_since)
            if len(self._holds) > dispatch.READY_CAPACITY:
                self._holds.popitem(last=False)
        if is_new:
            _LOG.info("wake_hold agent=%s generation=%d reason=%s", key.agent, key.generation, reason)

    def _note_run(self, key: dispatch.BindingKey) -> None:
        now = self._store._clock.now()
        with self._changed:
            self._ran.pop(key.agent, None)
            self._ran[key.agent] = (key.generation, now)
            if len(self._ran) > dispatch.READY_CAPACITY:
                self._ran.popitem(last=False)

    def _forget(self, key: dispatch.BindingKey) -> None:
        with self._changed:
            self._holds.pop(key.agent, None)

    def _maintain(self) -> None:
        with self._changed:
            held = [dispatch.BindingKey(agent, hold.generation) for agent, hold in self._holds.items() if hold.reason != "opencode_gone"]
        with self._store._read() as now:
            waiting = holds.unsettled(self._store._db, now)
            over = [key for key in held if holds.is_over(self._store._db, key)]
        for key in over:
            # The work was done another way. A later hold of this chat starts anew.
            self._forget(key)
        with self._changed:
            for key in waiting:
                hold = self._holds.get(key.agent)
                # A clock that was set back must not keep a chat waiting.
                if hold is None or hold.generation != key.generation or not 0 < hold.look_at - now <= LOOK_AGAIN_SECONDS:
                    self._due[key] = True

    def _tell_late(self, key: dispatch.BindingKey) -> None:
        """Tell the coordinator about a hold that a look has just confirmed, once it has lasted long enough."""
        with self._changed:
            hold = self._holds[key.agent]
        now = self._store._clock.now()
        if hold.tell_at is None or not hold.tries_left or now < hold.tell_at:
            return
        with self._store._write() as now:
            is_told = holds.tell_coordinator(self._store, key, hold.reason, now)
        left = 0 if is_told else hold.tries_left - 1
        with self._changed:
            current = self._holds.get(key.agent)
            if current is not None and current.generation == key.generation:
                self._holds[key.agent] = replace(current, tries_left=left, tell_at=now + holds.TOLD_AFTER_SECONDS)

    # Confirmations.

    def _confirm_waiting(self, ends: float) -> None:
        while ends - monotonic() > _SEND_SECONDS:
            with self._changed:
                if self._stopping or not self._confirmations:
                    return
                reservation = self._confirmations.popleft()
            try:
                outcome = self._confirm_one(reservation, min(_LOOK_SECONDS, ends - monotonic() - _SEND_SECONDS))
            except Exception:
                # The code was not sent, and startup closes the attempt if this cannot either.
                _LOG.error("wake_confirmation_crashed")
                outcome = "failed"
                with suppress(BoardError, sqlite3.Error):
                    self._settle(reservation, "reserved", outcome)
            _LOG.info("wake_attempt agent=%s stage=H outcome=%s", reservation.agent, outcome)

    def _confirm_one(self, reservation: HandshakeReservation, seconds: float) -> DeliveryOutcome:
        db = self._store._db
        with self._store._read() as now:
            current = store_wake_delivery.handshake_is_current(db, reservation, now)
            row = db.execute(
                """SELECT w.thread_uuid,w.session_handle,c.git_dir FROM wake_targets w
                   LEFT JOIN channels c ON c.channel=w.channel AND c.repo_id=w.repo_id WHERE w.agent=?""", (reservation.agent,),
            ).fetchone()
        if not current or row is None:
            self._settle(reservation, "reserved", "cancelled")
            return "cancelled"
        # An earlier confirmation may have stored its reason after this one was queued.
        self._forget(dispatch.BindingKey(reservation.agent, 0))
        try:
            look = self._chats.look(row["thread_uuid"], seconds=seconds)
            reason = holds.blocked(look, moved=row["git_dir"] is None or not in_project(look.folder, row["git_dir"]))
        except HostUnavailable as error:
            reason = error.reason
        if reason is not None:
            if reason in (holds.RUNS_AGAIN, holds.ASKS):
                reason = _UNCONFIRMED
            self._remember(dispatch.BindingKey(reservation.agent, 0), reason)
            self._settle(reservation, "reserved", "unavailable")
            return "unavailable"
        with self._store._write() as now:
            chat = store_wake_delivery.begin_handshake(db, reservation, now)
        if chat is None:
            return "cancelled"
        outcome: DeliveryOutcome = "ambiguous"
        try:
            text = _HANDSHAKE.format(selector=f"{reservation.agent}@{row['session_handle']}", nonce=reservation.nonce)
            outcome = _CONFIRMED[self._chats.send(chat, new_notice_id(), text)]
        finally:
            self._settle(reservation, "dispatching", outcome)
        return outcome
