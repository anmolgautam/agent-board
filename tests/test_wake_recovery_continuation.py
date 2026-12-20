"""Recovery turns keep both newer and older actionable pages moving."""

from math import ceil

import pytest

from agent_board import store_wake_dispatch as dispatch
from test_wake_recovery_reminders import PAGE, POLICY, TURN, RecoveryBoard, recovery  # noqa: F401


def _turn(board: RecoveryBoard) -> tuple[str, ...]:
    seen = []
    cursor = None
    for _ in range(TURN // PAGE):
        page = board.page(cursor)
        seen.extend(page.ids)
        cursor = page.cursor
        if cursor is None:
            break
        board.tick(30)
    return tuple(seen)


def _older_work(board: RecoveryBoard, count: int) -> tuple[str, ...]:
    ids = tuple(event.id for event in board.questions(count))
    # Model a bound window that had already paged through this backlog before recovery.
    with board.store._write() as now:
        assert dispatch.receipt(board.store._db, board.window.name, board.window.handle, int(ids[-1][2:]), now)
    return ids


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: forward pending reads never revisit old open work")
def test_two_hundred_read_duties_and_one_new_duty_are_both_covered(recovery: RecoveryBoard) -> None:
    older = _older_work(recovery, TURN)
    new, = recovery.questions(1)

    first = _turn(recovery)
    assert first[:1] == (new.id,), "The first item on the turn must be the unseen duty"
    covered = set(first)
    if covered != {*older, new.id}:
        covered.update(_turn(recovery))

    assert covered == {*older, new.id}, "The forward receipt must not hide the already-read open duties"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: older duties have no reserved capacity or saved position")
def test_older_work_cannot_starve_while_new_work_arrives_every_turn(recovery: RecoveryBoard) -> None:
    older = _older_work(recovery, TURN + 1)
    backlog = set(older)
    unseen = set()
    covered = []

    for _ in range(ceil(len(older) / POLICY.older_share)):
        unseen.update(event.id for event in recovery.questions(TURN))
        turn = _turn(recovery)
        assert len(turn) <= TURN
        assert turn and turn[0] in unseen
        unseen.difference_update(turn)
        covered.extend(item for item in turn if item in backlog)
        if len(covered) >= len(older):
            break

    assert covered[:len(older)] == list(older), "The older pass must reach all 201 original duties without gaps or repeats"


@pytest.mark.parametrize("use_returned_cursor", [True, False], ids=["cursor", "implicit"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no durable older cursor exists across restart")
def test_restart_during_older_pass_continues_at_the_next_page(
    recovery: RecoveryBoard, use_returned_cursor: bool,
) -> None:
    older = _older_work(recovery, TURN + 1)
    forward, _ = recovery.receipt()
    first = recovery.page()
    recovery.tick(30)
    recovery.restart()
    second = recovery.page(first.cursor if use_returned_cursor else None)

    assert first.ids == older[:PAGE], "The older pass must start even after the forward receipt catches up"
    assert first.cursor is not None
    assert second.ids == older[PAGE:PAGE * 2], "The older pass must resume without repeats or gaps"
    assert recovery.receipt()[0] == forward
