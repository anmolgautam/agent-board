"""Fenced read-drain continuations for bound wake reads.

A bound wake read drains duties in turns of at most four pages. Each binding (agent and
generation) has one ``wake_read_drains`` row holding the current opaque continuation, the
forward and older positions it continues from, and what is left of the turn. A reader first
reserves the row and receives the next continuation up front, writes one page carrying it, then
settles (saving the new positions and installing that continuation) or releases (leaving the
positions and the current continuation as they were). The reservation id, its expiry and a
fence counter make a late or crashed holder harmless: its settle is refused, the positions it
never committed stay as they were, and its pending continuation is never accepted.

Every function runs under the caller's ``BEGIN IMMEDIATE`` write (``Store._write`` or
``immediate()``), so the caller can commit its own receipt and older-pass rows in the same
transaction. Errors and logs carry stable codes only: never a token, a position or event text.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import logging
import math
import re
import secrets
import sqlite3
from typing import Literal

from .clock import Clock
from .errors import Busy, InvalidInput


READ_RESERVATION_SECONDS = 20.0
MAX_RESERVATION_SECONDS = 300.0
PAGE_SIZE = 50
TURN_PAGES = 4
TURN_ITEMS = PAGE_SIZE * TURN_PAGES
OLDER_SHARE = 50
FORWARD_SHARE = TURN_ITEMS - OLDER_SHARE

Group = Literal["forward", "older"]

_PREFIX = "rd."
_TOKEN_BYTES = 18
CONTINUATION_PATTERN = r"rd\.[A-Za-z0-9_-]{24,48}"
_TOKEN = re.compile(CONTINUATION_PATTERN)
_log = logging.getLogger(__name__)

WAKE_READ_DRAINS_DDL = (
    f"""CREATE TABLE wake_read_drains (
    agent TEXT NOT NULL,
    generation INTEGER NOT NULL,
    continuation_id TEXT CHECK (continuation_id IS NULL
        OR (typeof(continuation_id)='text' AND length(continuation_id) BETWEEN 27 AND 51)),
    expected_group TEXT NOT NULL CHECK (expected_group IN ('forward','older')),
    forward_after INTEGER NOT NULL CHECK (typeof(forward_after)='integer' AND forward_after>=0),
    older_after INTEGER NOT NULL CHECK (typeof(older_after)='integer' AND older_after>=0),
    pages_left INTEGER NOT NULL CHECK (typeof(pages_left)='integer' AND pages_left BETWEEN 0 AND {TURN_PAGES - 1}),
    forward_left INTEGER NOT NULL CHECK (typeof(forward_left)='integer' AND forward_left>=0),
    older_left INTEGER NOT NULL CHECK (typeof(older_left)='integer' AND older_left>=0),
    reservation_id TEXT CHECK (reservation_id IS NULL
        OR (typeof(reservation_id)='text' AND length(reservation_id) BETWEEN 24 AND 48)),
    reserved_until REAL CHECK (reserved_until IS NULL OR (typeof(reserved_until)='real' AND reserved_until>=0)),
    pending_id TEXT CHECK (pending_id IS NULL OR (typeof(pending_id)='text' AND length(pending_id) BETWEEN 27 AND 51)),
    fence INTEGER NOT NULL CHECK (typeof(fence)='integer' AND fence>=0),
    PRIMARY KEY (agent,generation),
    CHECK ((continuation_id IS NULL) = (pages_left=0)),
    CHECK (pages_left=0 OR forward_left+older_left>0),
    CHECK (forward_left+older_left <= {PAGE_SIZE} * pages_left),
    CHECK ((reservation_id IS NULL) = (reserved_until IS NULL)),
    CHECK ((reservation_id IS NULL) = (pending_id IS NULL)),
    FOREIGN KEY (agent,generation) REFERENCES wake_dispatch(agent,generation) ON DELETE CASCADE
)""",
    "CREATE UNIQUE INDEX wake_read_drains_continuation ON wake_read_drains(continuation_id) WHERE continuation_id IS NOT NULL",
    "CREATE UNIQUE INDEX wake_read_drains_reservation ON wake_read_drains(reservation_id) WHERE reservation_id IS NOT NULL",
    "CREATE UNIQUE INDEX wake_read_drains_pending ON wake_read_drains(pending_id) WHERE pending_id IS NOT NULL",
)


@dataclass(frozen=True, slots=True)
class Binding:
    """One wake binding: the agent and its current generation."""

    agent: str
    generation: int


@dataclass(frozen=True, slots=True)
class Positions:
    """Event-id watermarks: the forward pass and the older pass have each read through these."""

    forward: int
    older: int


@dataclass(frozen=True, slots=True)
class Quota:
    """What is left of one turn: pages, new-work places and older-work places."""

    pages: int
    forward: int
    older: int


FRESH_QUOTA = Quota(TURN_PAGES, FORWARD_SHARE, OLDER_SHARE)


@dataclass(frozen=True, slots=True)
class Split:
    """One page plan: new items first, then older items; ``after`` is None when the turn ends."""

    forward: int
    older: int
    after: Quota | None


@dataclass(frozen=True, slots=True)
class Reservation:
    """A fenced right to write one page, then settle or release it.

    ``next_token`` is the continuation to put in the page's ``next_after`` when the turn goes on.
    It is pending until ``settle`` installs it; release or expiry discards it unused.
    """

    binding: Binding
    reservation_id: str = field(repr=False)
    next_token: str = field(repr=False)
    fence: int
    expires_at: float
    group: Group
    positions: Positions
    quota: Quota


def is_continuation(cursor: str) -> bool:
    """Tell a server-issued drain continuation from a legacy ``e-N`` cursor or junk."""
    return _TOKEN.fullmatch(cursor) is not None


def split_quota(quota: Quota, forward_ready: int, older_ready: int, *, page_size: int = PAGE_SIZE) -> Split:
    """Plan one page from what each group has ready (each counted up to ``PAGE_SIZE``).

    New work takes its share first, then older work. A group with fewer than a page ready and
    fully taken is drained, and its unused share passes to the other group for the rest of the turn.
    """
    _check_quota(quota, max_pages=TURN_PAGES)
    if not (_count(page_size, PAGE_SIZE) and page_size and _count(forward_ready, page_size) and _count(older_ready, page_size)):
        raise InvalidInput(reason="invalid_quota")
    capacity = quota.pages * page_size
    if capacity < quota.forward + quota.older:
        # The smaller page also reduces the remaining turn. Keep one older
        # page when both groups have places, and transfer spare capacity.
        older = min(page_size, quota.older)
        forward = min(capacity - older, quota.forward)
        quota = Quota(quota.pages, forward, capacity - forward)
    places = min(page_size, quota.forward + quota.older)
    forward = min(forward_ready, quota.forward, places)
    older = min(older_ready, quota.older, places - forward)
    # Places stay spare only when a group ran dry; the other group may use them.
    forward += min(places - forward - older, forward_ready - forward)
    older += min(places - forward - older, older_ready - older)
    left = quota.forward + quota.older - forward - older
    forward_dry = forward == forward_ready < page_size
    older_dry = older == older_ready < page_size
    pages = quota.pages - 1
    if pages == 0 or left == 0 or (forward_dry and older_dry):
        return Split(forward, older, None)
    if forward_dry:
        return Split(forward, older, Quota(pages, 0, left))
    if older_dry:
        return Split(forward, older, Quota(pages, left, 0))
    return Split(forward, older, Quota(pages, quota.forward - forward, quota.older - older))


@contextmanager
def immediate(db: sqlite3.Connection) -> Iterator[None]:
    """Run a block in one ``BEGIN IMMEDIATE`` write on an autocommit connection; roll back on error."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def reserve(
    db: sqlite3.Connection, clock: Clock, binding: Binding, cursor: str | None, saved: Positions,
    *, seconds: float = READ_RESERVATION_SECONDS,
) -> Reservation:
    """Reserve the binding's drain for one page under the caller's ``BEGIN IMMEDIATE`` write.

    ``saved`` holds the durable positions the caller read in the same write. With no cursor a new
    drain starts from them and any earlier continuation is retired. A cursor must be the binding's
    current continuation, and its positions must still equal ``saved``. Any other cursor, including a
    pending ``next_token`` not yet settled, raises ``InvalidInput`` (reason ``invalid_cursor``). Otherwise
    ``Busy`` is raised while another reservation is live. The returned reservation carries the
    ``next_token`` the caller writes as ``next_after`` before settling.
    """
    _require_write(db)
    _check_positions(saved)
    if not (math.isfinite(seconds) and 0 < seconds <= MAX_RESERVATION_SECONDS):
        raise InvalidInput(reason="invalid_reservation")
    if cursor is not None and not is_continuation(cursor):
        raise _invalid_cursor()
    now = clock.now()
    row = db.execute(
        """SELECT continuation_id,expected_group,forward_after,older_after,pages_left,forward_left,older_left,
                  reservation_id,reserved_until,fence FROM wake_read_drains WHERE agent=? AND generation=?""",
        (binding.agent, binding.generation),
    ).fetchone()
    # Only the installed continuation is accepted; a pending one is refused even while its write is in flight.
    if cursor is not None and (
        row is None or row[0] is None or not secrets.compare_digest(row[0], cursor) or Positions(row[2], row[3]) != saved
    ):
        raise _invalid_cursor()
    if row is not None and row[7] is not None and row[8] > now:
        _log.info("wake_read_busy")
        raise Busy("A wake read is already in progress")
    held = Reservation(
        binding, secrets.token_urlsafe(_TOKEN_BYTES), _new_continuation(), (row[9] if row is not None else 0) + 1,
        now + seconds, "forward", saved, FRESH_QUOTA,
    )
    if cursor is None:
        _start(db, held)
        return held
    db.execute(
        "UPDATE wake_read_drains SET reservation_id=?,reserved_until=?,pending_id=?,fence=? WHERE agent=? AND generation=?",
        (held.reservation_id, held.expires_at, held.next_token, held.fence, binding.agent, binding.generation),
    )
    return replace(held, group=row[1], quota=Quota(row[4], row[5], row[6]))


def settle(db: sqlite3.Connection, clock: Clock, held: Reservation, positions: Positions, quota: Quota | None) -> str | None:
    """Save a written page's positions and install ``held.next_token``, or no token when the turn is over.

    Returns the installed continuation (the one the page already carried) or None. Runs under the caller's
    ``BEGIN IMMEDIATE`` write. The reservation id, its pending token, fence and prior positions must still
    match and the reservation must be live; otherwise ``Busy`` (reason ``reservation_lost``) is raised and
    nothing changes.
    """
    _require_write(db)
    _check_positions(positions)
    if positions.forward < held.positions.forward or positions.older < held.positions.older:
        raise InvalidInput(reason="invalid_position")
    if quota is not None:
        _check_quota(quota, max_pages=held.quota.pages - 1)
    token = held.next_token if quota is not None else None
    left = quota if quota is not None else Quota(0, 0, 0)
    group: Group = "forward" if left.forward > 0 else "older"
    updated = db.execute(
        """UPDATE wake_read_drains SET continuation_id=?,expected_group=?,forward_after=?,older_after=?,
                  pages_left=?,forward_left=?,older_left=?,reservation_id=NULL,reserved_until=NULL,pending_id=NULL
           WHERE agent=? AND generation=? AND reservation_id=? AND pending_id=? AND fence=? AND reserved_until>?
             AND forward_after=? AND older_after=?""",
        (token, group, positions.forward, positions.older, left.pages, left.forward, left.older,
         held.binding.agent, held.binding.generation, held.reservation_id, held.next_token, held.fence, clock.now(),
         held.positions.forward, held.positions.older),
    ).rowcount
    if updated != 1:
        _log.warning("wake_read_settle_fenced")
        raise Busy("The wake read reservation is no longer held", reason="reservation_lost")
    return token


def release(db: sqlite3.Connection, held: Reservation) -> bool:
    """Drop a reservation and its pending token after a failed page write; positions and continuation stay."""
    _require_write(db)
    released = db.execute(
        """UPDATE wake_read_drains SET reservation_id=NULL,reserved_until=NULL,pending_id=NULL
           WHERE agent=? AND generation=? AND reservation_id=? AND fence=?""",
        (held.binding.agent, held.binding.generation, held.reservation_id, held.fence),
    ).rowcount == 1
    if not released:
        _log.info("wake_read_release_stale")
    return released


def _start(db: sqlite3.Connection, held: Reservation) -> None:
    """Begin a new drain: retire the old continuation and reserve from the saved positions."""
    db.execute(
        """INSERT INTO wake_read_drains(agent,generation,continuation_id,expected_group,forward_after,older_after,
                  pages_left,forward_left,older_left,reservation_id,reserved_until,pending_id,fence)
           VALUES (?,?,NULL,'forward',?,?,0,0,0,?,?,?,?)
           ON CONFLICT(agent,generation) DO UPDATE SET continuation_id=NULL,expected_group='forward',
                  forward_after=excluded.forward_after,older_after=excluded.older_after,pages_left=0,forward_left=0,
                  older_left=0,reservation_id=excluded.reservation_id,reserved_until=excluded.reserved_until,
                  pending_id=excluded.pending_id,fence=excluded.fence""",
        (held.binding.agent, held.binding.generation, held.positions.forward, held.positions.older,
         held.reservation_id, held.expires_at, held.next_token, held.fence),
    )


def _new_continuation() -> str:
    return _PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)


def _require_write(db: sqlite3.Connection) -> None:
    if not db.in_transaction:
        raise InvalidInput(reason="write_required")


def _invalid_cursor() -> InvalidInput:
    _log.info("wake_read_invalid_cursor")
    return InvalidInput("Cursor does not match this binding's read drain", reason="invalid_cursor")


def _count(value: object, limit: int) -> bool:
    return type(value) is int and 0 <= value <= limit


def _check_positions(positions: Positions) -> None:
    limit = 2**63 - 1
    if not (_count(positions.forward, limit) and _count(positions.older, limit)):
        raise InvalidInput(reason="invalid_position")


def _check_quota(quota: Quota, *, max_pages: int) -> None:
    valid = (
        _count(quota.pages, max_pages) and quota.pages > 0
        and _count(quota.forward, TURN_ITEMS) and _count(quota.older, TURN_ITEMS)
        and 0 < quota.forward + quota.older <= PAGE_SIZE * quota.pages
    )
    if not valid:
        raise InvalidInput(reason="invalid_quota")
