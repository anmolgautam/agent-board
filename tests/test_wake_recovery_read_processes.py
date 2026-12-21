"""Exercise paging through the authenticated pending responder across processes."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Barrier
from pathlib import Path
import re
from typing import cast

import pytest

import _wake_recovery
from _sqlite_procs import ChildProcess, PROCESS_TIMEOUT, SPAWN, spawn_worker
from _wake_recovery import RecoveryBoard, WAKE_RECOVERY_PAGE as PAGE, WAKE_RECOVERY_TURN as TURN, wake_recovery as wake_recovery
from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.server_wait import drain_pending
from agent_board.store import Store
from agent_board.store_identity import Session


_LEASE_SECONDS = 20.0  # T363 e-10990
_BUSY = ("busy", None)
_INVALID_CURSOR = ("invalid_input", "invalid_cursor")


@dataclass(frozen=True)
class _Page:
    ids: tuple[str, ...]
    cursor: str | None = field(repr=False)


@dataclass(frozen=True)
class _Outcome:
    pages: tuple[_Page, ...] = ()
    error: tuple[str, str | None] | None = None
    safe_error: bool = True


def _read_pages(
    pipe: Connection,
    path: Path,
    identity: tuple[str, str, str],
    at: float,
    after: str | None,
    count: int,
    pause: bool,
    start: Barrier | None,
    written: bool,
    private: tuple[str, ...],
) -> None:
    clock = FakeClock(at)
    query = {"mode": "wake", "limit": str(PAGE)}
    if after is not None:
        query["after"] = after
    pages = []

    def send(payload: dict[str, object]) -> bool:
        rows = cast(list[dict[str, object]], payload["entries"])
        page = _Page(tuple(cast(str, row["id"]) for row in rows), cast(str | None, payload["next_after"]))
        pages.append(page)
        if pause:
            pipe.send(page)
            if not pipe.poll(PROCESS_TIMEOUT):
                raise TimeoutError("Wake read fixture did not release the response")
            clock.advance(cast(float, pipe.recv()) - clock.now())
        return written

    with pipe, closing(Store(path, clock=clock)) as store:
        if start is not None:
            start.wait(timeout=PROCESS_TIMEOUT)
        for _ in range(count):
            try:
                drain_pending(store, Session(*identity), query, send)
            except BoardError as exc:
                reason = exc.details.get("reason")
                text = f"{exc} {exc.details}"
                hidden = (*private, after) if after is not None else private
                safe = exc.details.keys() <= {"reason"} and all(
                    not re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text) for value in hidden
                )
                pipe.send(_Outcome(tuple(pages), (exc.code, cast(str | None, reason)), safe))
                return
            cursor = pages[-1].cursor
            if cursor is None:
                break
            query["after"] = cursor
        pipe.send(_Outcome(tuple(pages)))


@contextmanager
def _reader(
    board: RecoveryBoard,
    *,
    at: float | None = None,
    after: str | None = None,
    count: int = 1,
    pause: bool = False,
    start: Barrier | None = None,
    written: bool = True,
    private: tuple[str, ...] = (),
) -> Iterator[ChildProcess]:
    window = board.window
    with spawn_worker(
        _read_pages, board.path, (window.name, window.handle, window.secret),
        board.clock.now() if at is None else at, after, count, pause, start, written, private,
    ) as child:
        yield child


def _result(child: ChildProcess) -> _Outcome:
    result = child.receive()
    child.wait()
    if not isinstance(result, _Outcome):
        raise ChildProcessError("Wake read worker did not complete its response")
    return result


def _read(
    board: RecoveryBoard,
    *,
    at: float | None = None,
    after: str | None = None,
    count: int = 1,
    written: bool = True,
    private: tuple[str, ...] = (),
) -> _Outcome:
    with _reader(board, at=at, after=after, count=count, written=written, private=private) as child:
        return _result(child)


def _paused(child: ChildProcess) -> _Page:
    message = child.receive()
    if not isinstance(message, _Page):
        raise ChildProcessError("Wake read worker did not reach its response boundary")
    return message


def _one(outcome: _Outcome) -> _Page:
    assert outcome.error is None
    assert len(outcome.pages) == 1, "One pending call must write exactly one response"
    return outcome.pages[0]


def _next(page: _Page) -> str:
    assert page.cursor is not None, "Expected more work in this turn"
    return page.cursor


def _refused(outcome: _Outcome, code: tuple[str, str | None]) -> None:
    assert outcome.error == code, f"Expected {code[0]} before writing the response"
    assert not outcome.pages, "A refusal cannot also send a page"
    assert outcome.safe_error, "A refusal cannot expose a cursor or a position"


def _older(board: RecoveryBoard, count: int) -> tuple[str, ...]:
    ids = tuple(event.id for event in board.questions(count))
    if ids and not board.record_forward_receipt(int(ids[-1].removeprefix("e-"))):
        pytest.fail("Could not record the fixture's initial forward receipt")
    return ids


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: same-binding reads need one live reservation")
def test_simultaneous_read_writes_one_page(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    new = tuple(event.id for event in board.questions(3 * PAGE + 1))
    position = new[PAGE - 1]
    cursor = _next(_one(_read(board)))
    private = (position, position.removeprefix("e-"))
    start = SPAWN.Barrier(2)

    with _reader(board, after=cursor, pause=True, start=start, private=private) as first:
        with _reader(board, after=cursor, pause=True, start=start, private=private) as second:
            observations = [(child, child.receive()) for child in (first, second)]
            writers = [(child, page) for child, page in observations if isinstance(page, _Page)]
            refusals = [(child, result) for child, result in observations if isinstance(result, _Outcome)]
            assert len(writers) == 1, "Exactly one process may enter the response callback"
            assert len(refusals) == 1
            winner, page = writers[0]
            loser, refused = refusals[0]
            loser.wait()
            _refused(refused, _BUSY)
            assert page.ids == new[PAGE:2 * PAGE]
            winner.connection.send(board.clock.now())
            assert _one(_result(winner)) == page

    resumed = _one(_read(board, after=_next(page)))
    assert resumed.ids == new[2 * PAGE:3 * PAGE]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: expired responses cannot settle older work")
def test_expired_response_cannot_overwrite_newer_older_position(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    older = _older(board, 3 * PAGE + 1)
    forward = board.receipt_mark()
    expired_at = board.clock.now() + _LEASE_SECONDS

    with _reader(board, pause=True) as slow:
        offered = _paused(slow)
        replacement = _read(board, at=expired_at, count=2)
        last_good_read = board.latest_read_time()
        slow.connection.send(expired_at + 1)
        assert offered.ids == older[:PAGE], "The reservation must acquire the first older page"
        assert replacement.error is None
        assert [page.ids for page in replacement.pages] == [older[:PAGE], older[PAGE:2 * PAGE]]
        assert _result(slow).pages == (offered,)
        assert board.receipt_mark() == forward
        assert board.latest_read_time() == last_good_read, "An expired write cannot settle as a successful read"

    resumed = _one(_read(board, at=expired_at + 1, after=_next(replacement.pages[-1])))
    assert resumed.ids == older[2 * PAGE:3 * PAGE], "The next older page must use the replacement position"
    assert board.receipt_mark() == forward


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: an expired lease is fenced even without a replacement")
def test_expired_response_cannot_settle_forward_without_a_replacement(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    new = tuple(event.id for event in board.questions(2 * PAGE + 1))
    cursor = _next(_one(_read(board)))
    prior = board.receipt_mark()
    expired_at = board.clock.now() + _LEASE_SECONDS

    with _reader(board, after=cursor, pause=True) as slow:
        offered = _paused(slow)
        slow.connection.send(expired_at)
        assert _result(slow).pages == (offered,)

    assert board.receipt_mark() == prior, "A reservation stops permitting settle exactly at its expiry"
    retry = _one(_read(board, at=expired_at, after=cursor))
    assert retry.ids == offered.ids == new[PAGE:2 * PAGE]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: a crashed response holds no progress but its lease still expires")
def test_killed_response_can_retry_same_page_after_expiry(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    new = tuple(event.id for event in board.questions(3 * PAGE + 1))
    cursor = _next(_one(_read(board)))
    before = board.receipt_mark()
    expire_at = board.clock.now() + _LEASE_SECONDS

    with _reader(board, after=cursor, pause=True) as abandoned:
        offered = _paused(abandoned)
        abandoned.kill()

    assert board.receipt_mark() == before, "A killed response must leave the previous receipt intact"
    before_expiry = _read(board, at=expire_at - 1, after=cursor, written=False)
    retry = _one(_read(board, at=expire_at, after=cursor))
    assert offered.ids == retry.ids == new[PAGE:2 * PAGE]
    assert _one(_read(board, at=expire_at, after=_next(retry))).ids == new[2 * PAGE:3 * PAGE]
    _refused(before_expiry, _BUSY)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: an older pass has a fixed ceiling")
def test_older_pass_has_no_repeats_and_preserves_new_arrivals(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    older = _older(board, TURN)
    forward = board.receipt_mark()

    first = _one(_read(board))
    assert first.ids == older[:PAGE], "Start the older pass at its oldest open duty"
    (arrived,) = board.questions(1)
    remaining = _read(board, after=_next(first), count=TURN // PAGE - 1)
    assert remaining.error is None
    ids = first.ids + tuple(event_id for page in remaining.pages for event_id in page.ids)
    assert ids == older, "The old pass stops at its original end and does not repeat"
    assert board.receipt_mark() == forward, "An older-only continuation cannot advance the forward receipt"
    assert _one(_read(board)).ids[0] == arrived.id, "The new arrival is next in the forward group"


@pytest.mark.parametrize(
    ("old_count", "new_count", "expected_old", "expected_new"),
    (
        (PAGE + 1, TURN + 1, PAGE, TURN - PAGE),
        (0, TURN + 1, 0, TURN),
        (TURN + 1, 0, TURN, 0),
    ),
    ids=("both-groups", "spare-old-share", "spare-new-share"),
)
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: turns need independent old and new page quotas")
def test_turn_keeps_old_share_and_reuses_unused_share(
    wake_recovery: RecoveryBoard, old_count: int, new_count: int, expected_old: int, expected_new: int,
) -> None:
    board = wake_recovery
    old = _older(board, old_count)
    new = tuple(event.id for event in board.questions(new_count))
    result = _read(board, count=TURN // PAGE)
    assert result.error is None
    assert [len(page.ids) for page in result.pages] == [PAGE] * (TURN // PAGE)
    assert tuple(event_id for page in result.pages for event_id in page.ids) == new[:expected_new] + old[:expected_old]
    has_next_page = result.pages[-1].cursor is not None
    assert not has_next_page, "Page four must end this turn"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T363 step 4: cursors must belong to one binding and position")
def test_cursor_refusals_are_bound_to_agent_generation_and_position(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = wake_recovery
    new = tuple(event.id for event in board.questions(3 * PAGE + 1))
    cursor = _next(_one(_read(board)))
    mark = board.receipt_mark()
    private = (new[PAGE - 1], str(mark))

    other = board.store.join("recovery-peer", "claude", channels=["general"])
    with monkeypatch.context() as restore:
        restore.setattr(board, "window", other)
        restore.setattr(board, "key", board.key)
        restore.setattr(_wake_recovery, "_RECOVERY_THREAD", "24242424-2424-4242-8242-242424242424")
        board.bind(1)
        assert board.record_forward_receipt(mark)
        wrong_agent = _read(board, after=cursor, written=False, private=private)

    assert _one(_read(board, after=cursor)).ids == new[PAGE:2 * PAGE]
    moved_position = _read(board, after=cursor, written=False, private=private)

    board.bind(2)
    assert board.record_forward_receipt(mark)
    retired_generation = _read(board, after=cursor, written=False, private=private)
    assert board.receipt_mark() == mark
    assert _one(_read(board)).ids == new[PAGE:2 * PAGE]

    for named, result in (
        ("another agent", wrong_agent),
        ("a moved position", moved_position),
        ("an older generation", retired_generation),
    ):
        assert result.error == _INVALID_CURSOR, f"Refuse a token from {named}"
        _refused(result, _INVALID_CURSOR)
