"""Remember which bindings a wake limit holds, for the owner page and the one message about it."""

from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import logging
import sqlite3
from threading import Lock

from . import store_wake_limit as limits
from .errors import BoardError
from .store import Store
from .store_wake_dispatch import READY_CAPACITY, BindingKey, binding

LOOK_AGAIN_SECONDS = 10.0
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Seen:
    """What the last look found. Without a hold there was nothing to announce."""

    generation: int
    looked: float
    hold: limits.LimitHold | None


class LimitWatch:
    """Look at the bindings that a scan could not offer. Only the scan's thread calls ``look``."""

    def __init__(self, store: Store, listener_live: Callable[[str, str], bool]) -> None:
        self._store = store
        self._listener_live = listener_live
        self._lock = Lock()
        self._seen: OrderedDict[str, _Seen] = OrderedDict()
        self._told: OrderedDict[str, float] = OrderedDict()

    def hold(self, agent: str, generation: int) -> limits.LimitHold | None:
        """Return the hold that the last look found, unless its limit has opened since."""
        with self._lock:
            seen = self._seen.get(agent)
        if seen is None or seen.generation != generation or seen.hold is None:
            return None
        return seen.hold if seen.hold.opens_at > self._store._clock.now() else None

    def look(self, closed: Iterable[BindingKey]) -> None:
        """Look at each binding that is not offered now, and again at each known hold, but not at every scan."""
        with self._lock:
            keys = dict.fromkeys(closed)
            for agent, seen in list(self._seen.items()):
                known = BindingKey(agent, seen.generation)
                if seen.hold is not None:
                    keys[known] = None
                elif known not in keys:
                    del self._seen[agent]
            if not keys:
                return
            now = self._store._clock.now()
            # A clock that was set back must not keep an old finding.
            fresh = {BindingKey(agent, seen.generation) for agent, seen in self._seen.items()
                     if 0 <= now - seen.looked < LOOK_AGAIN_SECONDS}
        for key in keys:
            if key not in fresh:
                self._look(key)

    def _look(self, key: BindingKey) -> None:
        with self._store._read() as now:
            db = self._store._db
            target = binding(db, key, now)
            hold = limits.hold(db, target, now) if target is not None else None
        # Lock order: the listener check may take the wait condition, so no Store lock is held here.
        if target is not None and hold is not None and self._listener_live(key.agent, target.handle):
            hold = None
        with self._lock:
            self._seen.pop(key.agent, None)
            self._seen[key.agent] = _Seen(key.generation, now, hold)
            if len(self._seen) > READY_CAPACITY:
                self._seen.popitem(last=False)
        if hold is not None and target is not None and hold.limit == "day":
            last = self._told.get(key.agent)
            if last is None or not 0 <= now - last < limits.TELL_AGAIN_SECONDS:
                self._tell(key, target.channel)

    def _tell(self, key: BindingKey, channel: str) -> None:
        try:
            with self._store._read() as now:
                if limits.recipient(self._store, key.agent, channel) is None:
                    return
                told = limits.told_at(self._store._db, key.agent, now)
            if told is None:
                with self._store._write() as now:
                    told = limits.tell(self._store, key, now)
        except (BoardError, sqlite3.Error):
            # The next look tries again.
            _LOG.warning("wake_limit_notice_failed")
            return
        if told is not None:
            self._told.pop(key.agent, None)
            self._told[key.agent] = told
            if len(self._told) > READY_CAPACITY:
                self._told.popitem(last=False)
