"""Authenticated wait stream requests on the Unix listener."""

from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import batched
import json
import math
import os
import re
import select
import socket
from typing import TYPE_CHECKING, cast

from .errors import InvalidInput, NotAllowed, NotFound
from .presence import SeenObservation
from .store import Store
from . import store_actions, store_threads
from .store_common import MAX_PAGE_SIZE, _id_number, _optional_event_id, thread_subject
from .store_identity import Session
from .store_records import _PUBLIC_TYPES

if TYPE_CHECKING:
    from .server import BoardService


_MAX_WAIT_SECONDS = 30.0
_WINDOW_LIMIT = 256
_SHOWN_SECONDS = 30 * 60.0


@dataclass(slots=True)
class _Window:
    handle: str
    shown_at: dict[str, float]


class _WindowHistory:
    """Track ids by agent and window handle under the board's wait condition."""

    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._windows: OrderedDict[str, _Window] = OrderedDict()

    def hidden(self, actor: str, handle: str) -> frozenset[str]:
        """Return unexpired ids and forget the previous handle's history."""
        window = self._windows.get(actor)
        if window is None:
            return frozenset()
        if window.handle != handle:
            del self._windows[actor]
            return frozenset()
        cutoff = self._now() - _SHOWN_SECONDS
        return frozenset(key for key, at in window.shown_at.items() if at > cutoff)

    def forget(self, actor: str, handle: str) -> None:
        window = self._windows.get(actor)
        if window is not None and window.handle == handle:
            del self._windows[actor]

    def clear(self) -> None:
        """Forget every window, as a restart would."""
        self._windows.clear()


class ReportedActions(_WindowHistory):
    """Legacy wait history. A client report refreshes its ids for thirty minutes."""

    def record(self, actor: str, handle: str, seen: Iterable[str]) -> None:
        window = self._windows.get(actor)
        if window is None or window.handle != handle:
            window = self._windows[actor] = _Window(handle, {})
        now = self._now()
        for event_id in seen:
            window.shown_at.pop(event_id, None)
            window.shown_at[event_id] = now
        while len(window.shown_at) > MAX_PAGE_SIZE:
            del window.shown_at[next(iter(window.shown_at))]

    def hidden(self, actor: str, handle: str) -> frozenset[str]:
        hidden = super().hidden(actor, handle)
        if not hidden:
            self.forget(actor, handle)
        return hidden


class ShownActions(_WindowHistory):
    """Remember opted-in actions for 30 minutes from the first completed write.

    A reply lost after a complete write may hide an action for up to 30 minutes.
    It stays pending and visible through whoami and GET /pending. A replaced window
    or restarted server starts fresh. Opted-in clients can also report current duties.
    """

    def hidden(self, actor: str, handle: str) -> frozenset[str]:
        hidden = super().hidden(actor, handle)
        if actor in self._windows:
            self._windows.move_to_end(actor)
        return hidden

    def new_reports(self, actor: str, handle: str, seen: Iterable[str]) -> set[str]:
        """An old client report cannot restart the clock for a known display."""
        window = self._windows.get(actor)
        if window is None or window.handle != handle:
            return set(seen)
        self._windows.move_to_end(actor)
        return {key for key in seen if key not in window.shown_at}

    def record(self, actor: str, handle: str, event_ids: Iterable[str], *, at: float | None = None) -> None:
        """Keep first-display times and evict the least recently used window at capacity."""
        window = self._windows.get(actor)
        if window is None or window.handle != handle:
            if window is None and len(self._windows) >= _WINDOW_LIMIT:
                self._windows.popitem(last=False)
            window = self._windows[actor] = _Window(handle, {})
        self._windows.move_to_end(actor)
        now = self._now() if at is None else at
        for event_id in event_ids:
            previous = window.shown_at.get(event_id)
            if previous is not None:
                if previous > now - _SHOWN_SECONDS:
                    # The earlier write may acquire the condition second. Keep the
                    # first completion in this interval, ignoring superseded intervals.
                    if previous - _SHOWN_SECONDS < now < previous:
                        window.shown_at[event_id] = now
                    continue
                del window.shown_at[event_id]
            window.shown_at[event_id] = now
        overflow = len(window.shown_at) - store_actions.MAX_SHOWN_ACTIONS
        if overflow > 0:
            oldest = sorted(window.shown_at, key=window.shown_at.__getitem__)[:overflow]
            for event_id in oldest:
                del window.shown_at[event_id]


def seen_ids(values: Mapping[str, object]) -> tuple[tuple[str, ...], dict[str, object]]:
    """Split and validate the optional ``seen`` list from a classified wait body.

    The list names the action ids the client received on its previous page: at most
    ``MAX_PAGE_SIZE`` well-formed event ids. The rest of the body is returned unchanged.
    """
    rest = dict(values)
    raw = rest.pop("seen", [])
    if not isinstance(raw, list) or len(raw) > MAX_PAGE_SIZE or not all(isinstance(item, str) for item in raw):
        raise InvalidInput()
    for event_id in raw:
        _id_number(event_id, "e-")
    return tuple(dict.fromkeys(cast(list[str], raw))), rest


@dataclass(slots=True)
class ActionPage:
    payload: dict[str, object]
    actions: list[str]
    reported: list[str]
    pending_count: int | None

    def response(self) -> dict[str, object]:
        """Construct the opted-in backlog only for the page or timeout being returned."""
        reply: dict[str, object] = self.payload if self.payload["entries"] else {"timeout": True}
        if self.pending_count is not None:
            reply["backlog"] = self.pending_count - len(self.actions)
        return reply


def action_page(store: Store, session: Session, mode: str, hidden: frozenset[str], reports: set[str], *, show_once: bool) -> ActionPage:
    """Project the store's atomic classified page onto the Unix wait response."""
    from . import api_pickup

    if show_once:
        page = store.classified_page(session.name, needs_me=mode == "needs_me", proof=session, shown=hidden, reports=reports, show_once=True)
    else:
        entries = store.wait_page(session.name, needs_me=mode == "needs_me", proof=session, shown=hidden)
        page = store_actions.ClassifiedPage(entries, [], None)
    payload = api_pickup.wait_payload(store, session.name, [entry.event for entry in page.entries])
    for row, entry in zip(cast(list[dict[str, object]], payload["entries"]), page.entries, strict=True):
        row["delivery"] = entry.delivery
    actions = [entry.event.id for entry in page.entries if entry.delivery == "action"]
    return ActionPage(payload, actions, page.reported, page.pending_count)


def wait_timeout(query: dict[str, str]) -> float:
    """Validate a wait query and cap its requested duration."""
    if query.keys() - {"timeout", "type", "task"}:
        raise InvalidInput()
    try:
        seconds = float(query.get("timeout", str(_MAX_WAIT_SECONDS)))
    except ValueError as error:
        raise InvalidInput() from error
    if not math.isfinite(seconds) or seconds < 0:
        raise InvalidInput()
    return min(seconds, _MAX_WAIT_SECONDS)


@dataclass(slots=True)
class StreamPage:
    """Read a bounded page of deliveries after the caller's cursor."""

    after: int | None
    limit: int

    @classmethod
    def parse(cls, query: dict[str, str]) -> "StreamPage":
        """Parse stream fields and leave the timeout for the wait handler."""
        after = query.pop("after", None)
        cursor = None if after is None else _bounded_integer(after, 0, 2**63 - 1)
        return cls(cursor, _bounded_integer(query.pop("limit", "16"), 1, MAX_PAGE_SIZE))

    def read(self, store: Store, session: Session) -> dict[str, object] | None:
        """Read visible deliveries or the initial cursor in a single snapshot."""
        store.expire_due()
        with store._read():
            actor = store.authenticate(session).name
            db = store._db
            if self.after is None:
                rows = db.execute(
                    """SELECT i.rowid AS cursor,e.thread_id,t.kind FROM inbox i NOT INDEXED
                       CROSS JOIN events e ON e.id=i.event_id CROSS JOIN threads t ON t.id=e.thread_id
                       WHERE i.rowid <= (SELECT max(rowid) FROM inbox WHERE agent=?) AND i.agent=?
                       ORDER BY i.rowid DESC""", (actor, actor),
                )
            else:
                # A handover can add a delivery for an older event. Seek by insertion order.
                rows = db.execute(
                    """SELECT i.rowid AS cursor,e.*,t.kind FROM inbox i NOT INDEXED
                       CROSS JOIN events e ON e.id=i.event_id CROSS JOIN threads t ON t.id=e.thread_id
                       WHERE i.rowid>? AND i.agent=? ORDER BY i.rowid""", (self.after, actor),
                )
            # The SQLite cursor seeks in rowid order without sorting or buffering the backlog.
            for batch in batched(rows, 1 if self.after is None else self.limit):
                entries = []
                visible: dict[str, bool] = {}
                for row in batch:
                    subject = thread_subject(row["kind"], row["thread_id"])
                    if subject not in visible:
                        try:
                            store_threads.lookup(store, actor, subject, discussion=True, reading=True)
                        except (NotAllowed, NotFound):
                            visible[subject] = False
                        else:
                            visible[subject] = True
                    if not visible[subject]:
                        continue
                    if self.after is None:
                        return {"cursor": row["cursor"], "entries": []}
                    entries.append({
                        "cursor": row["cursor"], "id": f"e-{row['id']}", "subject": subject,
                        "type": _PUBLIC_TYPES.get(row["type"], row["type"]), "author": row["author"],
                        "state": row["state"], "cause": _optional_event_id(row["cause"]),
                        "created_at": row["created_at"], "data": json.loads(row["data"]),
                    })
                if entries:
                    return {"cursor": entries[-1]["cursor"], "entries": entries}
            if self.after is None:
                return {"cursor": 0, "entries": []}
            # Rechecks in this parked request can skip traffic already examined in this snapshot.
            # This internal position never goes on the wire, including for a hidden-only page.
            self.after = max(self.after, db.execute("SELECT coalesce(max(rowid),0) FROM inbox").fetchone()[0])
            return None


def _bounded_integer(raw: str, low: int, high: int) -> int:
    if not re.fullmatch(r"[0-9]{1,19}", raw) or not low <= int(raw) <= high:
        raise InvalidInput()
    return int(raw)


def waiter_limit(max_connections: int) -> int:
    """Read the waiter cap, reserving a connection for other requests."""
    default_waiters = min(32, max_connections - 1)
    return _bounded_integer(os.environ.get("BOARD_MAX_WAITERS", str(default_waiters)), 1, max_connections - 1)


def peer_disconnected(connection: socket.socket) -> Callable[[], bool]:
    """Check for a closed wait client without consuming its socket data."""
    peer = select.poll()
    peer.register(connection, select.POLLHUP | select.POLLERR)
    return lambda: bool(peer.poll(0))


def wait_stream(
    board: "BoardService", session: Session, query: dict[str, str], connection: socket.socket, observe: Callable[[SeenObservation], None],
) -> dict[str, object]:
    """Serve a stream page through the board's shared wait and disconnect handling."""
    stream = StreamPage.parse(query)
    if query.keys() - {"timeout"}:
        raise InvalidInput()
    return board.wait(session, wait_timeout(query), stream=stream, observe=observe, disconnected=peer_disconnected(connection))
