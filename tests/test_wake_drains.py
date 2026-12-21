"""Bound wake reads drain through fenced, server-issued continuations."""

from collections.abc import Callable, Iterator
import logging
import multiprocessing
from multiprocessing.connection import Connection
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from agent_board import store_wake_drains as drains
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, Busy, InvalidInput
from agent_board.store import Store
from agent_board.store_wake_drains import FRESH_QUOTA, Binding, Positions, Quota, Reservation, Split


AGENT, OTHER = "drain-reader", "drain-other"
BOUND = Binding(AGENT, 2)
OLD_GENERATION = Binding(AGENT, 1)
OTHER_BOUND = Binding(OTHER, 1)
# Distinctive numbers so a leak scan can find them in any message.
START = Positions(forward=424242, older=313131)
MOVED = Positions(forward=424299, older=313187)
SECONDS = drains.READ_RESERVATION_SECONDS
PAGE = drains.PAGE_SIZE


def _connect(path: Path | str) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    db.execute("PRAGMA foreign_keys=ON")
    return db


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "board.sqlite"
    store = Store(path, clock=FakeClock(100))
    try:
        store.bootstrap_owner("claude", channels=["#drains"])
        for name in (AGENT, OTHER):
            store.join(name, "codex", channels=["#drains"])
    finally:
        store.close()
    db = _connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "INSERT INTO wake_targets(agent,method,state,set_at) VALUES (?,'parent','verified',100)", [(AGENT,), (OTHER,)],
        )
        db.executemany(
            "INSERT INTO wake_dispatch(agent,generation,state) VALUES (?,?,?)",
            [(AGENT, 1, "expired"), (AGENT, 2, "idle"), (OTHER, 1, "idle")],
        )
        db.execute("COMMIT")
    finally:
        db.close()
    return path


@pytest.fixture
def db(db_path: Path) -> Iterator[sqlite3.Connection]:
    connection = _connect(db_path)
    try:
        yield connection
    finally:
        connection.close()


def _reserve(
    db: sqlite3.Connection, now: float, cursor: str | None = None, saved: Positions = START, binding: Binding = BOUND,
) -> Reservation:
    with drains.immediate(db):
        return drains.reserve(db, FakeClock(now), binding, cursor, saved)


def _settle(db: sqlite3.Connection, now: float, held: Reservation, positions: Positions, quota: Quota | None) -> str | None:
    with drains.immediate(db):
        return drains.settle(db, FakeClock(now), held, positions, quota)


def _release(db: sqlite3.Connection, held: Reservation) -> bool:
    with drains.immediate(db):
        return drains.release(db, held)


def _row(db: sqlite3.Connection, binding: Binding = BOUND) -> tuple[Any, ...] | None:
    row: tuple[Any, ...] | None = db.execute(
        """SELECT continuation_id,expected_group,forward_after,older_after,pages_left,forward_left,older_left,
                  reservation_id,reserved_until,fence FROM wake_read_drains WHERE agent=? AND generation=?""",
        (binding.agent, binding.generation),
    ).fetchone()
    return row


def _positions(db: sqlite3.Connection) -> Positions:
    row = _row(db)
    assert row is not None
    return Positions(row[2], row[3])


def _token(db: sqlite3.Connection, now: float = 100.0) -> str:
    """Start a drain and settle its first page, returning the continuation."""
    held = _reserve(db, now)
    token = _settle(db, now + 1, held, START, Quota(3, 100, 50))
    assert token is not None
    return token


def _refusal(action: Callable[[], object]) -> BoardError:
    with pytest.raises(BoardError) as caught:
        action()
    return caught.value


# --- the quota split (pure) ---------------------------------------------------------------


def _turn(forward_waiting: int, older_waiting: int) -> tuple[int, int, int]:
    """Drive a whole turn through split_quota; return (forward, older, pages)."""
    quota: Quota | None = FRESH_QUOTA
    forward = older = pages = 0
    while quota is not None:
        split = drains.split_quota(quota, min(PAGE, forward_waiting - forward), min(PAGE, older_waiting - older))
        assert split.forward + split.older <= PAGE
        forward, older, pages, quota = forward + split.forward, older + split.older, pages + 1, split.after
    return forward, older, pages


def test_turn_is_four_pages_of_fifty_with_150_new_and_50_older_when_both_wait() -> None:
    assert drains.TURN_PAGES == 4 and PAGE == 50
    assert Quota(4, 150, 50) == FRESH_QUOTA
    assert _turn(1000, 1000) == (150, 50, 4)


@pytest.mark.parametrize(
    ("forward_waiting", "older_waiting", "expected"),
    [
        (1000, 0, (200, 0, 4)),
        (0, 1000, (0, 200, 4)),
        (1000, 30, (170, 30, 4)),
        (20, 1000, (20, 180, 4)),
        (1, 200, (1, 199, 4)),
        (70, 10, (70, 10, 2)),
        (0, 0, (0, 0, 1)),
    ],
    ids=["new-only", "older-only", "older-short", "new-short", "one-new", "both-short", "idle"],
)
def test_unused_share_passes_across(forward_waiting: int, older_waiting: int, expected: tuple[int, int, int]) -> None:
    assert _turn(forward_waiting, older_waiting) == expected


def test_new_work_leads_each_page() -> None:
    assert drains.split_quota(FRESH_QUOTA, PAGE, PAGE) == Split(PAGE, 0, Quota(3, 100, 50))
    assert drains.split_quota(Quota(1, 0, 50), PAGE, PAGE) == Split(0, PAGE, None)
    assert drains.split_quota(FRESH_QUOTA, 1, PAGE) == Split(1, 49, Quota(3, 0, 150))
    # New work ran dry inside a page whose older share was smaller than the page: older takes the spare places.
    assert drains.split_quota(Quota(1, 30, 20), 10, PAGE) == Split(10, 40, None)


@pytest.mark.parametrize(
    ("quota", "forward_ready", "older_ready"),
    [(Quota(0, 0, 0), 1, 1), (Quota(5, 150, 50), 1, 1), (Quota(4, 151, 50), 1, 1), (Quota(4, -1, 50), 1, 1),
     (FRESH_QUOTA, -1, 0), (FRESH_QUOTA, 0, PAGE + 1)],
)
def test_split_refuses_out_of_range_input(quota: Quota, forward_ready: int, older_ready: int) -> None:
    error = _refusal(lambda: drains.split_quota(quota, forward_ready, older_ready))
    assert isinstance(error, InvalidInput)


# --- tokens -------------------------------------------------------------------------------


def test_tokens_are_opaque_and_distinct_from_event_cursors(db: sqlite3.Connection) -> None:
    token = _token(db)
    assert drains.is_continuation(token)
    assert str(START.forward) not in token and str(START.older) not in token
    assert AGENT not in token
    for legacy in ("e-17", "", "rd.", "rd.short", "x" * 300, "rd." + "!" * 24):
        assert not drains.is_continuation(legacy)
    held = _reserve(db, 110, token)
    second = _settle(db, 111, held, START, Quota(2, 50, 50))
    assert second is not None and second != token and drains.is_continuation(second)


# --- reserve: new drains, continuations and refusals ---------------------------------------


def test_no_cursor_starts_a_fresh_drain_from_the_saved_positions(db: sqlite3.Connection) -> None:
    held = _reserve(db, 100)
    assert (held.binding, held.positions, held.quota, held.group) == (BOUND, START, FRESH_QUOTA, "forward")
    assert held.expires_at == 100 + SECONDS
    assert SECONDS == 20.0

    token = _settle(db, 101, held, MOVED, Quota(3, 100, 50))
    resumed = _reserve(db, 102, token, saved=MOVED)
    assert (resumed.positions, resumed.quota, resumed.group) == (MOVED, Quota(3, 100, 50), "forward")
    assert resumed.fence > held.fence


def test_active_reservation_is_busy_for_every_reader(db: sqlite3.Connection) -> None:
    token = _token(db)
    _reserve(db, 110, token)
    for cursor in (token, None):
        error = _refusal(lambda cursor=cursor: _reserve(db, 110 + SECONDS - 0.001, cursor))
        assert type(error) is Busy and error.code == "busy"
        assert error.details == {}, "An active reservation is a plain busy refusal with no reason"
    assert _reserve(db, 110 + SECONDS, token).positions == START


@pytest.mark.parametrize("case", ["unknown", "malformed", "legacy", "other-agent", "old-generation", "moved", "replaced"])
def test_bad_continuations_are_refused_as_invalid_cursor(db: sqlite3.Connection, case: str) -> None:
    token = _token(db)
    other = _token_for(db, OTHER_BOUND)
    cursor, binding, saved = {
        "unknown": ("rd." + "A" * 24, BOUND, START),
        "malformed": ("rd.not a token", BOUND, START),
        "legacy": ("e-424242", BOUND, START),
        "other-agent": (other, BOUND, START),
        "old-generation": (token, OLD_GENERATION, START),
        "moved": (token, BOUND, MOVED),
        "replaced": (token, BOUND, START),
    }[case]
    if case == "replaced":
        _settle(db, 111, _reserve(db, 110, token), START, Quota(2, 50, 50))
    error = _refusal(lambda: _reserve(db, 120, cursor, saved=saved, binding=binding))
    assert type(error) is InvalidInput and error.code == "invalid_input"
    assert error.details == {"reason": "invalid_cursor"}
    assert _positions(db) == START


def _token_for(db: sqlite3.Connection, binding: Binding) -> str:
    with drains.immediate(db):
        held = drains.reserve(db, FakeClock(100), binding, None, START)
    with drains.immediate(db):
        token = drains.settle(db, FakeClock(101), held, START, Quota(3, 100, 50))
    assert token is not None
    return token


def test_a_cursorless_read_supersedes_the_previous_continuation(db: sqlite3.Connection) -> None:
    token = _token(db)
    fresh = _reserve(db, 110, saved=MOVED)
    assert (fresh.positions, fresh.quota) == (MOVED, FRESH_QUOTA)
    _release(db, fresh)
    error = _refusal(lambda: _reserve(db, 111, token, saved=MOVED))
    assert error.details == {"reason": "invalid_cursor"}


def test_reads_need_the_callers_write_transaction(db: sqlite3.Connection) -> None:
    error = _refusal(lambda: drains.reserve(db, FakeClock(100), BOUND, None, START))
    assert isinstance(error, InvalidInput)
    assert _row(db) is None


@pytest.mark.parametrize("seconds", [0.0, -1.0, float("inf"), float("nan"), 301.0])
def test_reservation_length_is_bounded(db: sqlite3.Connection, seconds: float) -> None:
    with drains.immediate(db):
        error = _refusal(lambda: drains.reserve(db, FakeClock(100), BOUND, None, START, seconds=seconds))
    assert isinstance(error, InvalidInput)


def test_negative_or_non_integer_positions_are_refused(db: sqlite3.Connection) -> None:
    for saved in (Positions(-1, 0), Positions(0, -1), Positions(True, 0)):
        with drains.immediate(db):
            error = _refusal(lambda saved=saved: drains.reserve(db, FakeClock(100), BOUND, None, saved))
        assert isinstance(error, InvalidInput)


# --- settle and release --------------------------------------------------------------------


def test_settle_saves_positions_and_issues_a_replacement(db: sqlite3.Connection) -> None:
    held = _reserve(db, 100)
    token = _settle(db, 100 + SECONDS - 0.001, held, MOVED, Quota(3, 100, 50))
    row = _row(db)
    assert row is not None
    assert row[0] == token and row[1:7] == ("forward", MOVED.forward, MOVED.older, 3, 100, 50)
    assert row[7] is None and row[8] is None


def test_settle_after_expiry_is_refused_and_changes_nothing(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    error = _refusal(lambda: _settle(db, 110 + SECONDS, held, MOVED, Quota(2, 50, 50)))
    assert type(error) is Busy and error.details == {"reason": "reservation_lost"}
    assert _positions(db) == START
    assert _reserve(db, 110 + SECONDS, token).positions == START


def test_expiry_boundary_is_exact(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    assert _refusal(lambda: _reserve(db, 110 + SECONDS - 0.5, token)).code == "busy"
    assert _refusal(lambda: _settle(db, 110 + SECONDS, held, MOVED, Quota(2, 50, 50))).details == {"reason": "reservation_lost"}
    retaken = _reserve(db, 110 + SECONDS, token)
    assert _settle(db, 110 + 2 * SECONDS - 0.5, retaken, MOVED, Quota(2, 50, 50)) is not None
    assert _positions(db) == MOVED


def test_settle_with_a_replaced_reservation_is_refused(db: sqlite3.Connection) -> None:
    token = _token(db)
    first = _reserve(db, 110, token)
    second = _reserve(db, 110 + SECONDS, token)
    error = _refusal(lambda: _settle(db, 111, first, MOVED, Quota(2, 50, 50)))
    assert error.details == {"reason": "reservation_lost"}
    assert _settle(db, 131, second, MOVED, Quota(2, 50, 50)) is not None
    assert _positions(db) == MOVED


@pytest.mark.parametrize(
    "change", ["fence=fence+1", "forward_after=forward_after+1", "older_after=older_after+1", "pending_id='rd.'||hex(randomblob(12))"],
)
def test_settle_compares_fence_and_prior_positions(db: sqlite3.Connection, change: str) -> None:
    # Only this module writes the row, so model another writer moving it under a live reservation.
    held = _reserve(db, 100)
    db.execute(f"UPDATE wake_read_drains SET {change}")
    error = _refusal(lambda: _settle(db, 101, held, MOVED, Quota(3, 100, 50)))
    assert error.details == {"reason": "reservation_lost"}
    row = _row(db)
    assert row is not None and row[2] < MOVED.forward and row[3] < MOVED.older


def test_last_page_of_a_turn_returns_no_continuation(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    assert _settle(db, 111, held, MOVED, None) is None
    row = _row(db)
    assert row is not None and row[0] is None and row[2:7] == (MOVED.forward, MOVED.older, 0, 0, 0)
    error = _refusal(lambda: _reserve(db, 112, token, saved=MOVED))
    assert error.details == {"reason": "invalid_cursor"}
    assert _reserve(db, 112, saved=MOVED).quota == FRESH_QUOTA


@pytest.mark.parametrize(
    ("positions", "quota"),
    [
        (Positions(START.forward - 1, START.older), Quota(3, 100, 50)),
        (Positions(START.forward, START.older - 1), Quota(3, 100, 50)),
        (START, Quota(4, 100, 50)),
        (START, Quota(3, 0, 0)),
        (START, Quota(3, 151, 50)),
        (START, Quota(3, -1, 50)),
    ],
    ids=["forward-back", "older-back", "no-page-used", "empty-quota", "too-many", "negative"],
)
def test_settle_refuses_backward_positions_and_bad_quota(db: sqlite3.Connection, positions: Positions, quota: Quota) -> None:
    held = _reserve(db, 100)
    error = _refusal(lambda: _settle(db, 101, held, positions, quota))
    assert type(error) is InvalidInput
    assert _positions(db) == START
    assert _row(db) is not None


def test_release_frees_the_reservation_and_keeps_positions(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    assert _release(db, held)
    assert not _release(db, held)
    row = _row(db)
    assert row is not None and row[0] == token and row[7] is None and _positions(db) == START
    again = _reserve(db, 111, token)
    assert (again.positions, again.quota) == (START, Quota(3, 100, 50))


def test_release_of_a_replaced_reservation_leaves_the_new_holder(db: sqlite3.Connection) -> None:
    token = _token(db)
    first = _reserve(db, 110, token)
    second = _reserve(db, 110 + SECONDS, token)
    assert not _release(db, first)
    assert _settle(db, 131, second, MOVED, None) is None


# --- the next continuation is known before the page is written ----------------------------------


def test_next_token_is_issued_before_the_write_and_installed_by_settle(db: sqlite3.Connection) -> None:
    held = _reserve(db, 100)
    next_after = held.next_token
    assert drains.is_continuation(next_after)
    assert _settle(db, 101, held, MOVED, Quota(3, 100, 50)) == next_after
    resumed = _reserve(db, 102, next_after, saved=MOVED)
    assert (resumed.positions, resumed.quota) == (MOVED, Quota(3, 100, 50))
    assert resumed.next_token not in (next_after, held.next_token)


def test_pending_token_is_refused_as_invalid_cursor_while_the_write_is_in_flight(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    error = _refusal(lambda: _reserve(db, 111, held.next_token))
    assert type(error) is InvalidInput and error.details == {"reason": "invalid_cursor"}


def test_failed_write_keeps_the_old_token_and_never_accepts_the_pending_one(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    assert _release(db, held)
    error = _refusal(lambda: _reserve(db, 111, held.next_token))
    assert error.details == {"reason": "invalid_cursor"}
    again = _reserve(db, 112, token)
    assert (again.positions, again.quota) == (START, Quota(3, 100, 50))
    assert _row(db) is not None and _row(db)[0] == token  # type: ignore[index]


def test_turn_end_installs_no_token_and_the_pending_one_stays_unusable(db: sqlite3.Connection) -> None:
    token = _token(db)
    held = _reserve(db, 110, token)
    assert _settle(db, 111, held, MOVED, None) is None
    for cursor in (token, held.next_token):
        assert _refusal(lambda cursor=cursor: _reserve(db, 112, cursor, saved=MOVED)).details == {"reason": "invalid_cursor"}


def test_slow_holders_pending_token_is_never_usable(db: sqlite3.Connection) -> None:
    token = _token(db)
    slow = _reserve(db, 110, token)
    assert _refusal(lambda: _settle(db, 110 + SECONDS, slow, MOVED, Quota(2, 50, 50))).details == {"reason": "reservation_lost"}
    assert _refusal(lambda: _reserve(db, 131, slow.next_token)).details == {"reason": "invalid_cursor"}
    fast = _reserve(db, 131, token)
    assert _settle(db, 132, fast, MOVED, Quota(2, 50, 50)) == fast.next_token
    assert _refusal(lambda: _reserve(db, 133, slow.next_token, saved=MOVED)).details == {"reason": "invalid_cursor"}
    assert _reserve(db, 134, fast.next_token, saved=MOVED).positions == MOVED


# --- schema ----------------------------------------------------------------------------------


_GOOD = {
    "agent": AGENT, "generation": 2, "continuation_id": "rd." + "A" * 24, "expected_group": "forward",
    "forward_after": 1, "older_after": 1, "pages_left": 3, "forward_left": 100, "older_left": 50,
    "reservation_id": None, "reserved_until": None, "pending_id": None, "fence": 1,
}


def _insert(db: sqlite3.Connection, **changes: object) -> None:
    row = {**_GOOD, **changes}
    db.execute(
        f"INSERT INTO wake_read_drains({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_group": "sideways"}, {"forward_after": -1}, {"older_after": "x"}, {"pages_left": 4},
        {"pages_left": 0}, {"continuation_id": None}, {"forward_left": 0, "older_left": 0}, {"forward_left": 151},
        {"older_left": 201}, {"reservation_id": "B" * 24}, {"reserved_until": 120.0},
        {"reservation_id": "B" * 24, "reserved_until": 120.0}, {"pending_id": "rd." + "D" * 24},
        {"reservation_id": "B" * 24, "reserved_until": 120.0, "pending_id": "short"},
        {"fence": -1}, {"generation": 3}, {"continuation_id": "short"},
    ],
)
def test_schema_checks_refuse_inconsistent_rows(db: sqlite3.Connection, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _insert(db, **changes)


def test_schema_accepts_a_consistent_row_and_cascades_with_the_binding(db: sqlite3.Connection) -> None:
    _insert(db)
    _insert(db, agent=OTHER, generation=1, continuation_id=None, pages_left=0, forward_left=0, older_left=0,
            reservation_id="C" * 24, reserved_until=120.0, pending_id="rd." + "E" * 24)
    with pytest.raises(sqlite3.IntegrityError):
        _insert(db, agent=OTHER, generation=1)
    db.execute("DELETE FROM wake_dispatch WHERE agent=? AND generation=2", (AGENT,))
    assert _row(db) is None
    assert _row(db, OTHER_BOUND) is not None


def test_reserve_and_settle_use_the_binding_key() -> None:
    db = _connect(":memory:")
    db.execute("CREATE TABLE wake_dispatch(agent TEXT, generation INTEGER, PRIMARY KEY(agent,generation))")
    for statement in drains.WAKE_READ_DRAINS_DDL:
        db.execute(statement)
    for sql in ("SELECT * FROM wake_read_drains WHERE agent=? AND generation=?",
                "UPDATE wake_read_drains SET fence=fence+1 WHERE agent=? AND generation=? AND reservation_id='x'"):
        plan = " ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", ("a", 1)))
        assert "(agent=? AND generation=?)" in plan, plan
    db.close()


# --- no leaks ----------------------------------------------------------------------------------


def test_refusals_and_logs_carry_codes_only(db: sqlite3.Connection, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    token = _token(db)
    held = _reserve(db, 110, token)
    errors = [
        _refusal(lambda: _reserve(db, 111, token)),
        _refusal(lambda: _settle(db, 140, held, MOVED, Quota(2, 50, 50))),
        _refusal(lambda: _reserve(db, 141, token, saved=MOVED)),
        _refusal(lambda: _reserve(db, 142, token, binding=OLD_GENERATION)),
        _refusal(lambda: _reserve(db, 143, "rd." + token[3:][::-1])),
    ]
    fresh = _reserve(db, 150, token)
    errors.append(_refusal(lambda: _settle(db, 151, fresh, Positions(0, 0), None)))
    secrets_seen = (token, token[3:], held.reservation_id, fresh.reservation_id, held.next_token, fresh.next_token, AGENT)
    numbers = tuple(str(value) for value in (START.forward, START.older, MOVED.forward, MOVED.older))
    for error in errors:
        texts = (str(error), repr(error), repr(error.details), repr(error.args))
        for text in texts:
            for value in (*secrets_seen, *numbers):
                assert value not in text, (error.code, text)
    assert held.reservation_id not in repr(held) and held.next_token not in repr(held)
    logged = caplog.text
    for value in (*secrets_seen, *numbers):
        assert value not in logged
    assert "wake_read_" in logged


# --- real multi-process races on one SQLite file -------------------------------------------------


def _actor(path: str, barrier: Any, pipe: Connection) -> None:
    """Serve drain commands on an independent connection until told to stop or killed."""
    db = _connect(path)
    held: list[Reservation] = []
    while True:
        command, now, args = pipe.recv()
        if command == "stop":
            break
        try:
            if command == "race":
                barrier.wait(timeout=30)
                command = "reserve"
            if command == "reserve":
                held.append(_reserve(db, now, *args))
                pipe.send(("ok", held[-1]))
            elif command == "settle":
                pipe.send(("ok", _settle(db, now, held[-1], *args)))
            elif command == "hang":
                db.execute("BEGIN IMMEDIATE")
                drains.settle(db, FakeClock(now), held[-1], *args)
                pipe.send(("written", None))
                pipe.recv()
        except BoardError as error:
            if db.in_transaction:
                db.execute("ROLLBACK")
            pipe.send(("error", error.code, error.details.get("reason")))
    db.close()


class _Actor:
    def __init__(self, context: Any, path: Path, barrier: Any) -> None:
        self.pipe, child = context.Pipe()
        self.barrier = barrier  # The child unpickles the barrier after start; keep it alive until then.
        self.process = context.Process(target=_actor, args=(str(path), barrier, child), daemon=True)
        self.process.start()

    def send(self, command: str, now: float, *args: object) -> None:
        self.pipe.send((command, now, args))

    def result(self) -> tuple[Any, ...]:
        if not self.pipe.poll(60):
            raise AssertionError("actor did not answer")
        answer: tuple[Any, ...] = self.pipe.recv()
        return answer

    def call(self, command: str, now: float, *args: object) -> tuple[Any, ...]:
        self.send(command, now, *args)
        return self.result()

    def stop(self) -> None:
        if self.process.is_alive():
            self.pipe.send(("stop", 0, ()))
        self.process.join(30)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(30)


@pytest.fixture
def actors(db_path: Path) -> Iterator[Callable[[int], list[_Actor]]]:
    context = multiprocessing.get_context("spawn")
    started: list[_Actor] = []

    def start(count: int) -> list[_Actor]:
        barrier = context.Barrier(count)
        group = [_Actor(context, db_path, barrier) for _ in range(count)]
        started.extend(group)
        return group

    try:
        yield start
    finally:
        for actor in started:
            actor.stop()


@pytest.mark.parametrize("with_cursor", [True, False], ids=["cursor", "cursorless"])
def test_parallel_reservers_have_exactly_one_winner(
    db: sqlite3.Connection, actors: Callable[[int], list[_Actor]], with_cursor: bool,
) -> None:
    token = _token(db)
    group = actors(4)
    for actor in group:
        actor.send("race", 120, token if with_cursor else None)
    answers = [actor.result() for actor in group]
    winners = [answer for answer in answers if answer[0] == "ok"]
    assert len(winners) == 1, answers
    assert sorted(answer[1:] for answer in answers if answer[0] != "ok") == [("busy", None)] * 3
    row = _row(db)
    assert row is not None and row[7] is not None and _positions(db) == START


def test_slow_holder_cannot_settle_over_a_newer_drain(db: sqlite3.Connection, actors: Callable[[int], list[_Actor]]) -> None:
    token = _token(db)
    slow, fast = actors(2)
    assert slow.call("reserve", 110, token)[0] == "ok"
    taken = fast.call("reserve", 110 + SECONDS, token)
    assert taken[0] == "ok" and taken[1].positions == START
    newer = fast.call("settle", 131, MOVED, Quota(2, 50, 50))
    assert newer[0] == "ok"

    assert slow.call("settle", 132, Positions(MOVED.forward + 50, MOVED.older), Quota(2, 50, 50)) == (
        "error", "busy", "reservation_lost",
    )
    assert slow.call("settle", 115, Positions(MOVED.forward + 50, MOVED.older), Quota(2, 50, 50)) == (
        "error", "busy", "reservation_lost",
    )
    assert _positions(db) == MOVED
    assert _reserve(db, 133, newer[1], saved=MOVED).quota == Quota(2, 50, 50)


def test_holder_killed_mid_write_leaves_positions_and_expires(
    db: sqlite3.Connection, actors: Callable[[int], list[_Actor]],
) -> None:
    token = _token(db)
    holder, = actors(1)
    reserved = holder.call("reserve", 110, token)
    assert reserved[0] == "ok"
    pending = reserved[1].next_token
    assert holder.call("hang", 111, MOVED, Quota(2, 50, 50)) == ("written", None)
    holder.process.kill()
    holder.process.join(30)

    row = _row(db)
    assert row is not None and row[0] == token and _positions(db) == START and row[7] is not None
    error = _refusal(lambda: _reserve(db, 110 + SECONDS - 0.001, token))
    assert error.code == "busy"
    error = _refusal(lambda: _reserve(db, 110 + SECONDS, pending))
    assert error.details == {"reason": "invalid_cursor"}
    reclaimed = _reserve(db, 110 + SECONDS, token)
    assert (reclaimed.positions, reclaimed.quota) == (START, Quota(3, 100, 50))
    assert _settle(db, 131, reclaimed, MOVED, Quota(2, 50, 50)) == reclaimed.next_token
    assert _refusal(lambda: _reserve(db, 132, pending, saved=MOVED)).details == {"reason": "invalid_cursor"}


@pytest.mark.parametrize("page_size", [1, 7, 50])
def test_requested_page_size_limits_the_turn_and_keeps_an_older_page(page_size: int) -> None:
    quota = FRESH_QUOTA
    seen = []
    for _ in range(4):
        split = drains.split_quota(quota, page_size, page_size, page_size=page_size)
        seen.append((split.forward, split.older))
        if split.after is None:
            break
        quota = split.after
    assert seen == [(page_size, 0)] * 3 + [(0, page_size)]
    assert split.after is None
