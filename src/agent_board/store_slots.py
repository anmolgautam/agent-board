"""Database-backed FIFO tickets for jobs shared across all board channels."""

from dataclasses import dataclass
import json
import os
import re
import sqlite3

from .errors import AlreadyExists, InvalidInput, NotAllowed, NotFound, SlotFull
from .store import Store, _OWNER
from .store_common import MAX_PAGE_SIZE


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


@dataclass(frozen=True)
class SlotPage:
    """One page of visible holders and queued requests in admission order."""

    slots: list[Ticket]
    next_after: int | None


def _ticket(row: sqlite3.Row) -> Ticket:
    return Ticket(row["id"], row["name"], row["agent"], "held" if row["held"] else "waiting", row["expires_at"])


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
        raise InvalidInput("Invalid slot capacity setting")
    limit = int(value)
    _bound(limit, 1, maximum)
    return limit


def _event(store: Store, row: sqlite3.Row, kind: str, actor: str | None, now: float) -> None:
    store._write_event(row["room"], kind, actor, "", now,
                       {"slot": row["name"], "ticket": row["id"], "holder": row["agent"]}, set())


def _expire(store: Store, now: float) -> None:
    # Live plus expired rows are bounded at admission. Delete and audit under the same writer lock.
    rows = store._db.execute("DELETE FROM slot_tickets WHERE expires_at <= ? RETURNING *", (now,)).fetchall()
    for row in rows:
        if row["held"]:
            _event(store, row, "slot.expire", None, now)


def take(store: Store, actor: str, name: str, *, ttl: int = DEFAULT_TTL, wait: int = DEFAULT_WAIT) -> Ticket | None:
    """Acquire immediately or reserve one bounded FIFO position for this agent."""
    _name(name)
    if len(name) > _setting("BOARD_SLOT_NAME_LIMIT", 64, 128):
        raise InvalidInput("Invalid slot name")
    _bound(ttl, 1, MAX_TTL)
    _bound(wait, 0, MAX_WAIT)
    queue_limit = _setting("BOARD_SLOT_QUEUE_LIMIT", MAX_PAGE_SIZE, 500)
    capacity = _setting("BOARD_SLOT_CAPACITY", 500, 5000)
    with store._write() as now:
        agent = store._agent(actor)
        _expire(store, now)
        db = store._db
        if db.execute("SELECT 1 FROM slot_tickets WHERE name=? AND agent=?", (name, actor)).fetchone():
            raise AlreadyExists("Agent already holds or is waiting for this slot")
        count, waiting = db.execute(
            "SELECT count(*),count(*) FILTER (WHERE held=0) FROM slot_tickets WHERE name=?", (name,)
        ).fetchone()
        held = count == 0
        if not held and wait == 0:
            return None
        if waiting >= queue_limit or db.execute("SELECT count(*) FROM slot_tickets").fetchone()[0] >= capacity:
            raise SlotFull("Slot capacity reached")
        channel = next(iter(agent.channels), None)
        room = db.execute("SELECT id FROM threads WHERE kind='room' AND name='leads' AND channel=?", (channel,)).fetchone()
        if room is None:
            raise NotAllowed()
        row = db.execute(
            """INSERT INTO slot_tickets(name,agent,room,ttl,held,expires_at)
               VALUES(?,?,?,?,?,?) RETURNING *""",
            (name, actor, room[0], ttl, held, now + (ttl if held else wait)),
        ).fetchone()
        if held:
            _event(store, row, "slot.take", actor, now)
        return _ticket(row)


def poll(store: Store, actor: str, name: str, ticket: int) -> Ticket | None:
    """Let the oldest live waiter claim a vacant slot, without extending a lease on retry."""
    _name(name)
    _bound(ticket, 1, _MAX_TICKET)
    with store._write() as now:
        store._agent(actor)
        _expire(store, now)
        db = store._db
        row = db.execute("SELECT * FROM slot_tickets WHERE id=? AND name=? AND agent=?", (ticket, name, actor)).fetchone()
        if row is None:
            return None
        if not row["held"] and db.execute("SELECT min(id) FROM slot_tickets WHERE name=?", (name,)).fetchone()[0] == ticket:
            row = db.execute("UPDATE slot_tickets SET held=1, expires_at=?+ttl WHERE id=? RETURNING *", (now, ticket)).fetchone()
            _event(store, row, "slot.take", actor, now)
        return _ticket(row)


def release(store: Store, actor: str, name: str) -> None:
    """Release as the holder or as the authenticated host."""
    _name(name)
    with store._write() as now:
        store._agent(actor)
        _expire(store, now)
        row = store._db.execute("SELECT * FROM slot_tickets WHERE name=? AND held=1", (name,)).fetchone()
        if row is not None:
            store._require_role(actor, row["agent"], _OWNER)
            store._db.execute("DELETE FROM slot_tickets WHERE id=?", (row["id"],))
            _event(store, row, "slot.release", actor, now)
    if row is None:
        raise NotFound("No current slot holder")


def who(store: Store, actor: str, *, limit: int = MAX_PAGE_SIZE, after: int = 0) -> SlotPage:
    """List only tickets whose event room belongs to one of the reader's channels."""
    _bound(limit, 1, MAX_PAGE_SIZE)
    _bound(after, 0, _MAX_TICKET)
    with store._write() as now:
        channels = store._agent(actor).channels
        _expire(store, now)
        rows = store._db.execute(
            """SELECT s.* FROM slot_tickets s JOIN threads t ON t.id=s.room
               WHERE s.id>? AND t.channel IN (SELECT value FROM json_each(?))
               ORDER BY s.id LIMIT ?""", (after, json.dumps(channels), limit + 1),
        ).fetchall()
        tickets = [_ticket(row) for row in rows[:limit]]
        return SlotPage(tickets, tickets[-1].ticket if len(rows) > limit else None)
