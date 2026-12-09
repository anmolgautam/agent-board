"""Authenticated wait stream requests on the Unix listener."""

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
_SHOWN_LIMIT = 500
_WINDOW_LIMIT = 256
_SHOWN_SECONDS = 30 * 60.0


@dataclass(slots=True)
class _Window:
    handle: str
    # Insertion order is the order shown, so the oldest id is first.
    shown_at: dict[str, float]


class ShownActions:
    """Remember classified actions for 30 minutes from the first completed write.

    A reply lost after a complete write may hide an action for up to 30 minutes.
    It stays pending and visible through whoami and GET /pending. A replaced window
    or restarted server starts fresh. Legacy reports can also mark current duties.
    Callers hold the board's wait condition for all reads and updates.
    """

    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._windows: dict[str, _Window] = {}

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

    def new_reports(self, actor: str, handle: str, seen: Iterable[str]) -> set[str]:
        """An old client report cannot restart the clock for a known display."""
        window = self._windows.get(actor)
        if window is None or window.handle != handle:
            return set(seen)
        return {key for key in seen if key not in window.shown_at}

    def record(self, actor: str, handle: str, event_ids: Iterable[str], *, at: float | None = None) -> None:
        """Keep the first timestamp and drop the oldest ids and windows at capacity."""
        window = self._windows.get(actor)
        if window is None or window.handle != handle:
            if window is None and len(self._windows) >= _WINDOW_LIMIT:
                del self._windows[next(iter(self._windows))]
            window = self._windows[actor] = _Window(handle, {})
        now = self._now() if at is None else at
        for event_id in event_ids:
            previous = window.shown_at.get(event_id)
            if previous is not None:
                if previous > now - _SHOWN_SECONDS:
                    continue
                del window.shown_at[event_id]
            window.shown_at[event_id] = now
        while len(window.shown_at) > _SHOWN_LIMIT:
            del window.shown_at[next(iter(window.shown_at))]

    def forget(self, actor: str, handle: str) -> None:
        window = self._windows.get(actor)
        if window is not None and window.handle == handle:
            del self._windows[actor]

    def clear(self) -> None:
        """Forget every window, as a restart would."""
        self._windows.clear()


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


def action_page(store: Store, session: Session, mode: str, hidden: frozenset[str], reports: set[str]) -> ActionPage:
    """Count and select duties in one pass under the caller's authentication lock."""
    from . import api_pickup

    actions: list[int] = []
    excluded: list[int] = []
    reported: list[str] = []
    total = 0
    store.expire_due()
    with store._write() as now:
        actor = store.authenticate(session).name
        params = store_actions._params(store, actor, None, MAX_PAGE_SIZE)
        db = store._db
        if params["channels"] != "[]":
            # Exact backlog needs all distinct duty ids. Stream the same indexed union
            # once and only hydrate events that will actually be sent.
            for (number,) in db.execute(store_actions._PENDING, {**params, "size": -1}):
                total += 1
                event_id = f"e-{number}"
                if event_id in reports or event_id in hidden:
                    excluded.append(number)
                    if event_id in reports:
                        reported.append(event_id)
                elif len(actions) < MAX_PAGE_SIZE:
                    actions.append(number)

        info = []
        if mode == "all" and len(actions) < MAX_PAGE_SIZE:
            params.update(ids=json.dumps(actions + excluded), remaining=MAX_PAGE_SIZE - len(actions))
            info = [row[0] for row in db.execute(store_actions._INFO, params)]
        events = store._events(actions + info)
        verdicts = [number for number, event in zip(actions, events, strict=False) if event.type == "verdict"]
        if verdicts:
            db.execute(store_actions._RECEIPTS, {"actor": actor, "ids": json.dumps(verdicts)})
        if info:
            db.execute(store_actions._ACK, {"actor": actor, "ids": json.dumps(info), "now": now})
    result = api_pickup.wait_payload(store, actor, events)
    for index, value in enumerate(cast(list[dict[str, object]], result["entries"])):
        value["delivery"] = "action" if index < len(actions) else "info"
    result["backlog"] = total - len(actions)
    return ActionPage(result, [event.id for event in events[:len(actions)]], reported)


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
