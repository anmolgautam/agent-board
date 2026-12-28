"""Authenticated wait stream requests on the Unix listener."""

from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import batched
import json
import logging
import sqlite3
import math
from pathlib import Path
import re
import select
import socket
from typing import TYPE_CHECKING, cast

from . import store_wake_recovery as recovery
from . import store_wake_dispatch, store_wake_drains as drains
from .errors import BoardError, InvalidInput, NotAllowed, NotFound, TooManyWaiters
from .presence import SeenObservation, WaitEpisode, WaitTicket, waiting_since
from .store import Store
from . import api_pickup, api_wake, lease_presence, server_presence, store_actions, store_directed, store_roster, store_threads
from .store_common import MAX_PAGE_SIZE, _id_number, _optional_event_id, thread_subject
from .store_identity import Session
from .store_wake import renew_binding_lease
from .store_wake_controls import binding_generation
from .store_wake_delivery import DeliveryOutcome
from .store_records import _PUBLIC_TYPES

if TYPE_CHECKING:
    from .server import BoardService


_MAX_WAIT_SECONDS = 30.0
_WINDOW_LIMIT = 256
_SHOWN_SECONDS = 30 * 60.0


@dataclass(slots=True)
class WaitWindow:
    """Shared by overlapping waits until their handle retires or all requests finish."""

    handle: str
    requests: int = 0


@dataclass(slots=True)
class _Window:
    handle: str
    shown_at: dict[str, float]
    builders: store_roster.BuilderReceipts | None = None

    def close(self) -> None:
        if self.builders is not None:
            self.builders.close()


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
            window.close()
            del self._windows[actor]
            return frozenset()
        cutoff = self._now() - _SHOWN_SECONDS
        return frozenset(key for key, at in window.shown_at.items() if at > cutoff)

    def forget(self, actor: str, handle: str) -> None:
        window = self._windows.get(actor)
        if window is not None and window.handle == handle:
            window.close()
            del self._windows[actor]

    def clear(self) -> None:
        """Forget every window, as a restart would."""
        for window in self._windows.values():
            window.close()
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
    A stopping server leaves a copy for the waits it ends, which hand it to their client.
    """

    def __init__(self, now: Callable[[], float]) -> None:
        super().__init__(now)
        self._left: dict[str, _Window] = {}

    def clear(self) -> None:
        self._left = dict(self._windows)
        super().clear()

    def farewell(self, actor: str, handle: str, pending: Callable[[], Collection[str]]) -> dict[str, list[str]]:
        """Name what a stopped server had shown this window: newest pending actions and builder notices."""
        window = self._left.get(actor)
        if window is None or window.handle != handle:
            return {}
        cutoff = self._now() - _SHOWN_SECONDS
        shown = {key: at for key, at in window.shown_at.items() if at > cutoff}
        parts = {}
        if shown:
            open_ids = pending()
            parts["shown"] = sorted(shown, key=lambda key: (key in open_ids, shown[key]))[-MAX_PAGE_SIZE:]
        if window.builders is not None and window.builders.names:
            parts["shown_builders"] = sorted(window.builders.names)
        return parts

    def hidden(self, actor: str, handle: str) -> frozenset[str]:
        hidden = super().hidden(actor, handle)
        if actor in self._windows:
            self._windows.move_to_end(actor)
        return hidden

    def shown_builders(self, actor: str, handle: str) -> store_roster.BuilderReceipts | None:
        """Return the lead window's current idle-spell receipts."""
        window = self._windows.get(actor)
        return window.builders if window is not None and window.handle == handle else None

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
                self._windows.popitem(last=False)[1].close()
            elif window is not None:
                window.close()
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

    def record_roster(self, store: Store, actor: str, page: store_roster.WaitRoster) -> None:
        """Attach the successfully written snapshot to the same window as its actions."""
        window = self._windows[actor]
        if window.builders is None:
            window.builders = store_roster.BuilderReceipts(page.through)
        window.builders.record(store, page)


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
    roster: store_roster.WaitRoster

    @property
    def ready(self) -> bool:
        return bool(self.payload["entries"] or self.roster.builders)

    def response(self) -> dict[str, object]:
        """Construct the opted-in backlog only for the page or timeout being returned."""
        reply: dict[str, object] = self.payload if self.ready else {"timeout": True}
        if self.roster.builders:
            reply["roster"] = {"builders": list(self.roster.builders), "more": self.roster.more}
        if self.roster.waiting_for is not None:
            reply["waiting_for"] = self.roster.waiting_for
        if self.pending_count is not None:
            reply["backlog"] = self.pending_count - len(self.actions)
        return reply


def action_page(board: "BoardService", actor: str, session: Session, mode: str, seen: Sequence[str], *, show_once: bool) -> ActionPage:
    """Project the store's atomic classified page onto the Unix wait response."""
    store = board.store
    if show_once:
        hidden = board._shown.hidden(actor, session.handle)
        reports = board._shown.new_reports(actor, session.handle, seen)
        page = store.classified_page(
            session.name, needs_me=mode == "needs_me", proof=session, shown=hidden, reports=reports,
            activity=lambda: server_presence.snapshot_activity(board), show_once=True, shown_builders=board._shown.shown_builders(actor, session.handle),
        )
    else:
        hidden = board._reported.hidden(actor, session.handle)
        entries = store.wait_page(session.name, needs_me=mode == "needs_me", proof=session, shown=hidden)
        page = store_actions.ClassifiedPage(entries, [], None)
    return _action_payload(store, actor, page)


def _action_payload(store: Store, actor: str, page: store_actions.ClassifiedPage) -> ActionPage:
    payload = api_pickup.wait_payload(store, actor, [entry.event for entry in page.entries])
    for row, entry in zip(cast(list[dict[str, object]], payload["entries"]), page.entries, strict=True):
        row["delivery"] = entry.delivery
    actions = [entry.event.id for entry in page.entries if entry.delivery == "action"]
    return ActionPage(payload, actions, page.reported, page.pending_count, page.roster)


def respond_pending(
    board: "BoardService", session: Session, query: Mapping[str, str], send: Callable[[dict[str, object]], bool],
) -> bool:
    """Send ordinary pending duties or a bounded wake page for the current session."""
    store = board.store
    if query.get("mode") != "wake":
        if query:
            raise InvalidInput()
        with store.authenticated(session) as agent:
            entries = store.pending_actions(agent.name)
        return send(api_pickup.wait_payload(store, session.name, entries, actions=True))

    sent = False

    def write_page(payload: dict[str, object]) -> bool:
        nonlocal sent
        sent = send(payload)
        return sent

    try:
        drain_pending(store, session, query, write_page)
    except (BoardError, sqlite3.Error):
        if not sent:
            raise
        logging.getLogger(__name__).warning("wake_receipt_write_failed")
    board.pickup_runtime.signal_wake()
    return sent


@dataclass(frozen=True, slots=True)
class _WakePage:
    held: drains.Reservation
    saved: drains.Positions
    previous_ceiling: int | None
    positions: drains.Positions
    ceiling: int
    quota: drains.Quota | None
    observed: int | None


def _wake_positions(db: sqlite3.Connection, binding: drains.Binding) -> tuple[drains.Positions, int]:
    row = db.execute(
        """SELECT coalesce(d.received_event_id,0),coalesce(p.after_event_id,0),coalesce(p.through_event_id,0)
           FROM wake_dispatch d LEFT JOIN wake_older_pass p USING(agent,generation)
           WHERE d.agent=? AND d.generation=?""", (binding.agent, binding.generation),
    ).fetchone()
    return (drains.Positions(row[0], row[1]), row[2]) if row else (drains.Positions(0, 0), 0)


def _wake_rows(store: Store, agent: str, channel: str, ids: list[int], *, bound: bool) -> list[dict[str, object]]:
    helpers = store_actions.wake_parent_duties(store._db, agent, channel, ids) if bound else {}
    own = store_actions.own_wake_duties(store._db, agent, channel, list(helpers)) if helpers else set()
    rows = []
    for number, event in zip(ids, store._events(ids), strict=True):
        row = asdict(event)
        row["delivery"] = "action"
        if number in helpers:
            row.update(helpers[number])
            row["own_duty"] = number in own
        rows.append(row)
    return rows


def _legacy_positions(db: sqlite3.Connection, binding: drains.Binding) -> drains.Positions:
    # Keep the reservation fence's existing older coordinate untouched. The
    # legacy compatibility path never consults the independent older pass.
    row = db.execute(
        """SELECT coalesce(d.received_event_id,0),coalesce(r.older_after,0) FROM wake_dispatch d
           LEFT JOIN wake_read_drains r USING(agent,generation) WHERE d.agent=? AND d.generation=?""",
        (binding.agent, binding.generation),
    ).fetchone()
    return drains.Positions(row[0], row[1]) if row else drains.Positions(0, 0)


def _bound_wake_page(
    store: Store, binding: drains.Binding, channel: str, cursor: str | None, limit: int,
) -> tuple[_WakePage, dict[str, object]]:
    db = store._db
    db.execute(
        """INSERT INTO wake_dispatch(agent,generation,state) VALUES (?,?,'idle')
           ON CONFLICT(agent,generation) DO NOTHING""", (binding.agent, binding.generation),
    )
    if cursor is not None and cursor.startswith("e-"):
        saved = _legacy_positions(db, binding)
        if not saved.forward or cursor != f"e-{saved.forward}":
            raise InvalidInput(reason="invalid_cursor")
        held = drains.reserve(db, store._clock, binding, None, saved)
        ids = store_actions.wake_duty_ids(db, binding.agent, channel, after=saved.forward, limit=limit)
        positions = drains.Positions(ids[-1] if ids else saved.forward, saved.older)
        page = _WakePage(held, saved, None, positions, 0, None,
                         recovery.read_snapshot(db, binding.agent, binding.generation))
        return page, {"entries": _wake_rows(store, binding.agent, channel, ids, bound=True), "next_after": None}
    saved, previous_ceiling = _wake_positions(db, binding)
    ceiling = previous_ceiling
    older_start = saved.older
    # The entire older pass has one ceiling. Only a fresh drain can start the
    # next pass; items read in this response never reappear in its continuation.
    if cursor is None and older_start >= ceiling:
        ceiling, older_start = saved.forward, 0
    start = drains.Positions(saved.forward, older_start)
    held = drains.reserve(db, store._clock, binding, cursor, start)

    def read(after: int, size: int, through: int | None = None) -> list[int]:
        if through is not None and after >= through:
            return []
        ids = store_actions.wake_duty_ids(db, binding.agent, channel, after=after, limit=size)
        return ids if through is None else [item for item in ids if item <= through]

    forward, older = read(start.forward, limit), read(start.older, limit, ceiling)
    split = drains.split_quota(held.quota, len(forward), len(older), page_size=limit)
    new_ids, old_ids = forward[:split.forward], older[:split.older]
    fpos = new_ids[-1] if new_ids else start.forward
    opos = old_ids[-1] if old_ids else start.older
    more_old = len(older) > len(old_ids) or bool(len(older) == limit and read(opos, 1, ceiling))
    if not more_old:
        opos = ceiling
    outstanding = split.after
    if outstanding and not more_old and len(forward) == len(new_ids) and not read(fpos, 1):
        outstanding = None
    page = _WakePage(held, saved, previous_ceiling, drains.Positions(fpos, opos), ceiling, outstanding,
                     recovery.read_snapshot(db, binding.agent, binding.generation))
    return page, {"entries": _wake_rows(store, binding.agent, channel, new_ids + old_ids, bound=True),
                  "next_after": held.next_token if outstanding else None}


def _settle_wake_page(store: Store, session: Session, kind: str, channel: str, page: _WakePage, now: float) -> None:
    binding, db = page.held.binding, store._db
    if binding_generation(db, session.name, channel, now) != binding.generation:
        drains.release(db, page.held)
        return
    if page.previous_ceiling is None:
        positions_match = _legacy_positions(db, binding) == page.saved
    else:
        positions_match = _wake_positions(db, binding) == (page.saved, page.previous_ceiling)
    if not positions_match:
        drains.release(db, page.held)
        return
    drains.settle(db, store._clock, page.held, page.positions, page.quota)
    if page.ceiling:
        db.execute(
            """INSERT INTO wake_older_pass(agent,generation,after_event_id,through_event_id) VALUES (?,?,?,?)
               ON CONFLICT(agent,generation) DO UPDATE SET after_event_id=excluded.after_event_id,
               through_event_id=excluded.through_event_id""",
            (binding.agent, binding.generation, page.positions.older or None, page.ceiling),
        )
    recovery.read_completed(db, session.name, binding.generation, page.observed, now)
    if page.positions.forward > page.saved.forward:
        if not store_wake_dispatch.receipt(db, session.name, session.handle, page.positions.forward, now):
            raise InvalidInput(reason="invalid_cursor")
        target = store_wake_dispatch.binding(db, store_wake_dispatch.BindingKey(session.name, binding.generation), now)
        if target:
            recovery.watch(db, session.name, binding.generation, channel, target.method, None, page.positions.forward, now)
    renew_binding_lease(db, session.name, session.handle, now, kind=kind)


def drain_pending(
    store: Store, session: Session, query: Mapping[str, str], send: Callable[[dict[str, object]], bool],
) -> None:
    """Write one actionable page, settling only a current bound reader's delivered positions."""
    if query.get("mode") != "wake" or query.keys() - {"mode", "after", "limit"}:
        raise InvalidInput()
    try:
        limit = max(1, min(drains.PAGE_SIZE, int(query.get("limit", "50"))))
    except ValueError as exc:
        raise InvalidInput() from exc
    cursor = query.get("after")
    page = None
    with store._write() as now:
        agent = store.authenticate(session)
        channel = agent.channels[0]
        generation = binding_generation(store._db, agent.name, channel, now)
        if generation:
            page, payload = _bound_wake_page(store, drains.Binding(agent.name, generation), channel, cursor, limit)
        else:
            if cursor and not cursor.startswith("e-"):
                raise InvalidInput(reason="invalid_cursor")
            after = _id_number(cursor, "e-") if cursor is not None else 0
            ids = store_actions.wake_duty_ids(store._db, agent.name, channel, after=after, limit=limit, include_parent_duties=False)
            more = len(ids) == limit and store_actions.wake_duty_ids(
                store._db, agent.name, channel, after=ids[-1], limit=1, include_parent_duties=False,
            )
            payload = {"entries": _wake_rows(store, agent.name, channel, ids, bound=False),
                       "next_after": f"e-{ids[-1]}" if more else None,
                       "receipt_status": "unbound" if generation == 0 else "binding_unavailable"}
    written = False
    try:
        written = send(payload)
    finally:
        if page is not None:
            try:
                with store._write() as now:
                    if written:
                        _settle_wake_page(store, session, agent.kind, channel, page, now)
                    else:
                        drains.release(store._db, page.held)
            except (BoardError, sqlite3.Error):
                # The caller may have written the page. Never write a second response.
                logging.getLogger(__name__).warning("wake_receipt_write_failed")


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


def wait_for_page(
    board: "BoardService", session: Session, timeout: float, *, now: Callable[[], float], recheck_seconds: float,
    event_types: list[str] | None, task_id: str | None, observe: Callable[[SeenObservation], None] | None,
    mode: str | None, stream: StreamPage | None, disconnected: Callable[[], bool] | None, seen: Sequence[str],
    write_page: Callable[[dict[str, object]], bool] | None, show_once: bool,
) -> dict[str, object]:
    """Own the ticket from admission through delivery, recording completed writes for its live window.

    With no time to wait it is a plain read: it takes no ticket, so it neither replaces a running
    listener nor counts as one.
    """
    if task_id is not None:
        _id_number(task_id, "T")  # Reject an invalid filter before replacing a pending wait.
    deadline = now() + timeout
    next_heartbeat = board._episode_clock() + lease_presence.COALESCE_SECONDS
    ticket = WaitTicket(session.handle)
    inherited_since = None
    reader_path = None
    expired = False
    plain = timeout <= 0 and stream is None

    def terminal_timeout() -> dict[str, object]:
        if mode == "directed":
            return {"timeout": True}
        if mode is not None and show_once:
            count, lead = store_actions.timeout_status(board.store, session)
            reply: dict[str, object] = {"timeout": True, "backlog": count}
            if lead is not None:
                reply["waiting_for"] = lead
            return reply
        return {"timeout": True}

    def closing_reply() -> dict[str, object]:
        """End a poll early because the service stops. A show-once client gets what it needs to go on after it."""
        reply = terminal_timeout()
        if mode is None or not show_once:
            return reply
        return {**reply, "closing": True, **board._shown.farewell(
            session.name, session.handle, lambda: {event.id for event in board.store.pending_actions(session.name)})}

    def replaced() -> bool:
        return not plain and board._waits.get(actor) is not ticket

    with board._changed:
        with board.store.authenticated(session) as agent:
            if board._closing:
                return closing_reply()
            actor = agent.name
            if mode == "directed":
                reader_path = board._database_path or Path(board.store._db.execute("PRAGMA database_list").fetchone()["file"])
            observation = board.capture_seen(actor, session.handle) if observe is not None else None
        if not plain:
            previous = board._waits.get(actor)
            if previous is None:
                board._admit_wait(actor)
            board._park_connection(ticket, previous)
            if previous is not None:
                if previous.handle == ticket.handle and previous.blocked_since is not None:
                    inherited_since = previous.blocked_since
                    board._last_wait[actor] = WaitEpisode(ticket.handle, board._episode_clock(), inherited_since)
                board._changed.notify_all()
            board._waits[actor] = ticket
        window = board._wait_windows.get(actor)
        if window is None or window.handle != ticket.handle:
            window = board._wait_windows[actor] = WaitWindow(ticket.handle)
        window.requests += 1
        if seen and mode is not None and not show_once:
            board._reported.record(actor, ticket.handle, seen)
    try:
        if observation is not None and observe is not None:
            observe(observation)
        classified: ActionPage | None = None
        with board._changed:
            while not board._closing:
                if disconnected is not None and disconnected():
                    return {"timeout": True}
                # Keep the inbox read and entry into the wait under the condition,
                # and check the window while ordered with competing resumes.
                with board.store.authenticated(session) as agent:
                    if replaced():
                        return {"replaced": True}
                    if ticket.blocked_since is not None and board._episode_clock() >= next_heartbeat and now() < deadline:
                        lease_presence.renew_due(board.store, session)
                        next_heartbeat = board._episode_clock() + lease_presence.COALESCE_SECONDS
                    if stream is not None:
                        page = stream.read(board.store, session)
                        if page is not None:
                            return page
                    elif mode is None:
                        entries = board.store.inbox(actor, event_types=event_types, task_id=task_id)
                        if entries:
                            return api_pickup.wait_payload(board.store, actor, entries)
                    elif reader_path is None:
                        classified = action_page(board, actor, session, mode, seen, show_once=show_once)
                if reader_path is not None:
                    generation = board._notification_generation
                    history = board._shown if show_once else board._reported
                    hidden = history.hidden(actor, ticket.handle)
                    reports = board._shown.new_reports(actor, ticket.handle, seen) if show_once else set()
                    # Neither a Store lock nor the notification condition may span this WAL snapshot.
                    board._changed.release()
                    try:
                        snapshot = store_directed.read(
                            reader_path, actor, agent.channels, hidden, reports, show_once=show_once, now=board.store._clock.now(),
                        )
                    finally:
                        board._changed.acquire()
                    with board.store.authenticated(session) as current:
                        if replaced():
                            return {"replaced": True}
                        if board._closing:
                            break
                        if disconnected is not None and disconnected():
                            return {"timeout": True}
                        if snapshot.due and not expired:
                            board.store.expire_due()
                            expired = True
                            continue
                        # A ready snapshot need not wait for a quiet room. Check its recipients
                        # against current membership even if the committing request has yet to notify.
                        missed = not snapshot.page.entries and generation != board._notification_generation
                        if missed or not store_directed.page_visible(board.store, actor, current.channels, snapshot.page):
                            if now() < deadline:
                                continue
                            return {"timeout": True}
                        if snapshot.missing_receipts:
                            store_directed.record_verdict_receipts(board.store, actor, snapshot.missing_receipts)
                        classified = _action_payload(board.store, actor, snapshot.page)
                if classified is not None:
                    if classified.reported:
                        board._shown.record(actor, ticket.handle, classified.reported)
                    seen = ()  # A parked request consumes its legacy report only once.
                    if classified.ready:
                        break
                remaining = deadline - now()
                if remaining <= 0:
                    break
                if ticket.blocked_since is None:
                    since = inherited_since
                    if since is None:
                        since = waiting_since(
                            live_handle=ticket.handle, monotonic_now=board._episode_clock(),
                            last_wait=board._last_wait.get(actor),
                        )
                    ticket.blocked_since = board.store._clock.now() if since is None else since
                board._changed.wait(min(remaining, recheck_seconds))
            if board._closing:
                return closing_reply()
            if classified is None:
                return terminal_timeout()
            reply = classified.response()
            if not show_once or not classified.ready:
                return reply
        # Never hold the shared wait condition or Store lock during socket I/O.
        if write_page is not None and write_page(reply) and (classified.actions or classified.roster.builders):
            displayed_at = board._episode_clock()
            with board._changed:
                # A later poll can already own (or have released) the ticket.
                # A completed write belongs to the still-live window.
                if board._wait_windows.get(actor) is window:
                    board._shown.record(actor, ticket.handle, classified.actions, at=displayed_at)
                    if classified.roster.builders:
                        board._shown.record_roster(board.store, actor, classified.roster)
        return reply
    finally:
        with board._changed:
            board._finish_wait()
            board._parked_connections.pop(ticket, None)
            window.requests -= 1
            if not window.requests and board._wait_windows.get(actor) is window:
                del board._wait_windows[actor]
            if board._waits.get(actor) is ticket:
                del board._waits[actor]
                board._listened[actor] = WaitEpisode(ticket.handle, board._episode_clock(), 0.0)
                if ticket.blocked_since is not None:
                    board._last_wait[actor] = WaitEpisode(ticket.handle, board._episode_clock(), ticket.blocked_since)


def _bounded_integer(raw: str, low: int, high: int) -> int:
    if not re.fullmatch(r"[0-9]{1,19}", raw) or not low <= int(raw) <= high:
        raise InvalidInput()
    return int(raw)


class WaitAdmission:
    """Reserve free wait slots for recently refused identities in arrival order."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._free_permits = limit
        self._expires: dict[str, float] = {}

    def admit(self, actor: str, *, available: int, now: float) -> None:
        """Advance the bounded queue under the board's wait condition."""
        for name in tuple(self._expires):
            if self._expires[name] <= now:
                del self._expires[name]
        position = next((index for index, name in enumerate(self._expires) if name == actor), len(self._expires))
        # A finished wait can still hold its socket permit while replying.
        if position < min(available, self._free_permits):
            self._expires.pop(actor, None)
            return
        if actor in self._expires or len(self._expires) < self.limit:
            self._expires[actor] = now + 8.0
        raise TooManyWaiters()

    def take(self) -> None:
        """Claim a physical waiter permit under the board's wait condition."""
        if self._free_permits == 0:
            raise TooManyWaiters()
        self._free_permits -= 1

    def release(self) -> None:
        """Return the socket's permit under the same condition as admission."""
        if self._free_permits == self.limit:
            raise ValueError("Waiter permit released too many times")
        self._free_permits += 1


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


def channel_poll(
    board: "BoardService", session: Session, values: dict[str, object], write: Callable[[dict[str, object]], bool],
    *, disconnected: Callable[[], bool],
) -> None:
    """Hold an authenticated terminal poll within the same budget as ordinary listeners."""
    channels = board.pickup_runtime.channels
    with board._changed, board.store.authenticated(session) as agent:
        if board._closing:
            raise TooManyWaiters()
        board._admit_wait(agent.name)
        board._park_connection()
        lease = api_wake.register_channel(board.store, channels, agent.name, session.handle, values, capacity=board._max_waiters)
        board._channel_waits += 1
    try:
        offer = channels.receive(lease, disconnected=disconnected)
        if offer is None:
            if not disconnected():
                write({"notification": None})
            return
        outcome: DeliveryOutcome = "cancelled"
        try:
            with board.store.authenticated(session):
                allowed = api_wake.current_notice(board.store, lease, offer.notice)
            if not allowed:
                write({"notification": None})
                return
            outcome = "ambiguous"
            if write({"notification": offer.notice.payload()}):
                outcome = "sent"
        finally:
            channels.complete(offer, outcome)
    finally:
        with board._changed:
            board._finish_wait()
            board._channel_waits -= 1
