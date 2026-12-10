"""Database-backed FIFO tickets for jobs shared across all board channels."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
import json
import os
import re
import sqlite3

from .errors import AlreadyExists, InvalidInput, NotAllowed, NotFound, SlotFull, SlotExpired, SlotLost, InvalidSlotConfig
from .store_common import MAX_PAGE_SIZE

if TYPE_CHECKING:
    from .store import Store
    from .store_identity import Session


DEFAULT_TTL = 600
MAX_TTL = 14400
DEFAULT_WAIT = 600
MAX_WAIT = 3600
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
_MAX_TICKET = 2**63 - 1


@dataclass(frozen=True)
class Ticket:
    """Public state of one request, with a queue deadline or a lease deadline."""

    ticket: int
    name: str
    agent: str
    status: str
    expires_at: float
    ttl: int
    poll_after: int = 0


@dataclass(frozen=True)
class SlotPage:
    """One page of visible holders and queued requests in admission order."""

    slots: list[Ticket]
    next_after: int | None


def _ticket(row: sqlite3.Row, poll_after: int = 0) -> Ticket:
    return Ticket(row["id"], row["name"], row["agent"], "held" if row["held"] else "waiting", row["expires_at"], row["ttl"], poll_after)


def _name(name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise InvalidInput("Invalid slot name")


def _bound(value: int, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise InvalidInput("Invalid slot limit")


def _setting(key: str, default: int, maximum: int) -> int:
    value = os.environ.get(key)
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,5}", value):
        raise InvalidSlotConfig(setting=key)
    limit = int(value)
    if not 1 <= limit <= maximum:
        raise InvalidSlotConfig(setting=key)
    return limit


@dataclass(frozen=True)
class SlotLimits:
    """Admission settings captured once when a Store opens."""

    name: int
    queue: int
    capacity: int
    per_agent: int

    @classmethod
    def from_env(cls) -> SlotLimits:
        """Load validated host settings before opening the database."""
        return cls(_setting("BOARD_SLOT_NAME_LIMIT", 64, 128), _setting("BOARD_SLOT_QUEUE_LIMIT", MAX_PAGE_SIZE, 500),
                   _setting("BOARD_SLOT_CAPACITY", 500, 5000), _setting("BOARD_SLOT_AGENT_LIMIT", 8, 5000))


def _event(store: Store, row: sqlite3.Row, kind: str, actor: str | None, now: float) -> None:
    store._write_event(row["room"], kind, actor, "", now,
                       {"slot": row["name"], "ticket": row["id"], "holder": row["agent"]}, set())


def _expire(store: Store, now: float) -> None:
    # Live plus expired rows are bounded at admission. Delete and audit under the same writer lock.
    rows = store._db.execute("DELETE FROM slot_tickets WHERE expires_at <= ? RETURNING *", (now,)).fetchall()
    for row in rows:
        if row["held"]:
            _event(store, row, "slot.expire", None, now)


def _attempt(value: str | None) -> None:
    if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value)):
        raise InvalidInput()


def _heartbeat(db: sqlite3.Connection, row: sqlite3.Row, now: float, deadline: float) -> Ticket:
    ahead = db.execute("SELECT 1 FROM slot_tickets WHERE name=? AND held=0 AND id<? LIMIT 1",
                       (row["name"], row["id"])).fetchone()
    interval = 5 if ahead else 1
    updated = db.execute("UPDATE slot_tickets SET expires_at=? WHERE id=? RETURNING *",
                         (min(deadline, now + 3 * interval + 2), row["id"])).fetchone()
    return _ticket(updated, interval)


def take(store: Store, actor: str, name: str, *, ttl: int = DEFAULT_TTL, wait: int = DEFAULT_WAIT,
         attempt: str | None = None) -> Ticket | None:
    """Acquire or resume a waiting ticket without moving it or resetting its deadline."""
    _name(name)
    _attempt(attempt)
    _bound(ttl, 1, MAX_TTL)
    _bound(wait, 0, MAX_WAIT)
    limits = store.slot_limits
    with store._write() as now:
        agent = store._agent(actor)
        _expire(store, now)
        db = store._db
        row = db.execute("""SELECT s.*,r.wait_until FROM slot_tickets s JOIN slot_requests r ON r.ticket=s.id
                            WHERE s.name=? AND s.agent=?""", (name, actor)).fetchone()
        if row is not None:
            if row["held"]:
                raise AlreadyExists("Agent already holds this slot")
            db.execute("UPDATE slot_requests SET attempt=? WHERE ticket=?", (attempt, row["id"]))
            return _heartbeat(db, row, now, row["wait_until"])
        if len(name) > limits.name:
            raise InvalidInput("Invalid slot name")
        count, waiting = db.execute(
            "SELECT count(*),count(*) FILTER (WHERE held=0) FROM slot_tickets WHERE name=?", (name,)
        ).fetchone()
        held = count == 0
        if not held and wait == 0:
            return None
        if (waiting >= limits.queue or db.execute("SELECT count(*) FROM slot_tickets WHERE agent=?", (actor,)).fetchone()[0] >= limits.per_agent
                or db.execute("SELECT count(*) FROM slot_tickets").fetchone()[0] >= limits.capacity):
            raise SlotFull()
        channel = next(iter(agent.channels), None)
        room = db.execute("SELECT id FROM threads WHERE kind='room' AND name='leads' AND channel=?", (channel,)).fetchone()
        if room is None:
            raise NotAllowed()
        row = db.execute("""INSERT INTO slot_tickets(name,agent,room,ttl,held,expires_at)
                            VALUES(?,?,?,?,?,?) RETURNING *""", (name, actor, room[0], ttl, held, now + ttl)).fetchone()
        db.execute("INSERT INTO slot_requests(ticket,wait_until,attempt) VALUES(?,?,?)", (row["id"], now + wait, attempt))
        if held:
            _event(store, row, "slot.take", actor, now)
            return _ticket(row)
        return _heartbeat(db, row, now, now + wait)


def poll(store: Store, actor: str, name: str, ticket: int, *, attempt: str | None = None) -> Ticket | None:
    """Heartbeat a waiting ticket, promoting only the oldest live request."""
    _name(name)
    _attempt(attempt)
    _bound(ticket, 1, _MAX_TICKET)
    with store._write() as now:
        store._agent(actor)
        _expire(store, now)
        db = store._db
        row = db.execute("""SELECT s.*,r.wait_until FROM slot_tickets s JOIN slot_requests r ON r.ticket=s.id
                            WHERE s.id=? AND name=? AND agent=? AND attempt IS ?""", (ticket, name, actor, attempt)).fetchone()
        if row is None:
            return None
        if row["held"]:
            return _ticket(row)
        if db.execute("SELECT min(id) FROM slot_tickets WHERE name=?", (name,)).fetchone()[0] != ticket:
            return _heartbeat(db, row, now, row["wait_until"])
        row = db.execute("UPDATE slot_tickets SET held=1, expires_at=?+ttl WHERE id=? RETURNING *", (now, ticket)).fetchone()
        _event(store, row, "slot.take", actor, now)
        return _ticket(row)


def _last_lease_expired(db: sqlite3.Connection, actor: str, name: str, ticket: int | None = None) -> bool:
    last = db.execute("""SELECT type,json_extract(data,'$.ticket') FROM events
                         WHERE type IN ('slot.take','slot.release','slot.expire')
                         AND json_extract(data,'$.slot')=? AND json_extract(data,'$.holder')=?
                         ORDER BY id DESC LIMIT 1""", (name, actor)).fetchone()
    return last is not None and last[0] == "slot.expire" and (ticket is None or last[1] == ticket)


def renew(store: Store, actor: str, name: str, ticket: int, *, attempt: str | None = None, proof: Session | None = None) -> Ticket:
    """Renew this invocation's held ticket and editing claims on a suite heartbeat."""
    from .lease_presence import renew_from_slot

    _name(name)
    _attempt(attempt)
    _bound(ticket, 1, _MAX_TICKET)
    with store._write() as now:
        _expire(store, now)
        if proof is not None and store.authenticate(proof).name != actor:
            raise NotAllowed()
        row = store._db.execute("""UPDATE slot_tickets SET expires_at=?+ttl WHERE id=? AND name=? AND agent=? AND held=1
                                   AND id IN (SELECT ticket FROM slot_requests WHERE ticket=? AND attempt IS ?) RETURNING *""",
                                (now, ticket, name, actor, ticket, attempt)).fetchone()
        if row is not None:
            if name == "suite" and proof is not None:
                renew_from_slot(store, actor, now, row["ttl"])
            return _ticket(row)
        expired = _last_lease_expired(store._db, actor, name, ticket)
    if expired:
        raise SlotExpired()
    raise SlotLost()


def _remove(store: Store, row: sqlite3.Row, actor: str, now: float) -> None:
    store._db.execute("DELETE FROM slot_tickets WHERE id=?", (row["id"],))
    if row["held"]:
        _event(store, row, "slot.release", actor, now)


def withdraw(store: Store, actor: str, name: str, *, attempt: str) -> None:
    """Clean up one invocation, including a grant whose reply was interrupted."""
    _name(name)
    _attempt(attempt)
    with store._write() as now:
        _expire(store, now)
        row = store._db.execute("""SELECT s.* FROM slot_tickets s JOIN slot_requests r ON r.ticket=s.id
                                   WHERE s.name=? AND s.agent=? AND r.attempt=?""", (name, actor, attempt)).fetchone()
        if row is not None:
            _remove(store, row, actor, now)


def release(store: Store, actor: str, name: str) -> None:
    """Release as holder or host, reporting an earlier holder's expired lease."""
    _name(name)
    with store._write() as now:
        store._agent(actor)
        _expire(store, now)
        row = store._db.execute("SELECT * FROM slot_tickets WHERE name=? AND held=1", (name,)).fetchone()
        if row is not None and (row["agent"] == actor or store._is_host(actor)):
            _remove(store, row, actor, now)
            return
        expired = _last_lease_expired(store._db, actor, name)
    if expired:
        raise SlotExpired()
    if row is None:
        raise NotFound("No current slot holder")
    raise NotAllowed()


def who(store: Store, actor: str, *, limit: int = MAX_PAGE_SIZE, after: int = 0) -> SlotPage:
    """List only tickets whose event room belongs to one of the reader's channels."""
    _bound(limit, 1, MAX_PAGE_SIZE)
    _bound(after, 0, _MAX_TICKET)
    with store._write() as now:
        channels = store._agent(actor).channels
        _expire(store, now)
        rows = store._db.execute(
            """SELECT s.* FROM slot_tickets s JOIN threads t ON t.id=s.room
               WHERE s.id>? AND (? OR t.channel IN (SELECT value FROM json_each(?)))
               ORDER BY s.id LIMIT ?""", (after, store._is_host(actor), json.dumps(channels), limit + 1),
        ).fetchall()
        tickets = [_ticket(row) for row in rows[:limit]]
        return SlotPage(tickets, tickets[-1].ticket if len(rows) > limit else None)
