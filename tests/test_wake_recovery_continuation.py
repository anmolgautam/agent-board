"""Recovery turns keep both newer and older actionable pages moving."""

from math import ceil

import pytest

from _wake_recovery import (
    RecoveryBoard,
    WAKE_RECOVERY_PAGE as PAGE,
    WAKE_RECOVERY_POLICY as POLICY,
    WAKE_RECOVERY_TIMING as TIMING,
    WAKE_RECOVERY_TURN as TURN,
    wake_recovery as wake_recovery,
)


def _turn(board: RecoveryBoard) -> tuple[tuple[str, ...], str | None]:
    seen = []
    cursor = None
    for _ in range(TURN // PAGE):
        page = board.page(cursor)
        assert len(page.ids) <= PAGE
        seen.extend(page.ids)
        cursor = page.cursor
        if cursor is None:
            break
        board.tick(TIMING.scan_interval)
    return tuple(seen), cursor


def _older_work(board: RecoveryBoard, count: int) -> tuple[str, ...]:
    ids = tuple(event.id for event in board.questions(count))
    # Model a bound window that had already paged through this backlog before recovery.
    assert board.record_forward_receipt(int(ids[-1][2:]))
    return ids


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: forward pending reads never revisit old open work")
def test_two_hundred_read_duties_and_one_new_duty_are_both_covered(wake_recovery: RecoveryBoard) -> None:
    older = _older_work(wake_recovery, TURN)
    new, = wake_recovery.questions(1)

    first, _ = _turn(wake_recovery)
    assert first[:1] == (new.id,), "The first item on the turn must be the unseen duty"
    covered = list(first)
    if set(covered) != {*older, new.id}:
        second, _ = _turn(wake_recovery)
        covered.extend(second)

    assert set(covered) == {*older, new.id}, "The forward receipt must not hide the already-read open duties"
    assert len(set(covered[:TURN + 1])) == TURN + 1, "No duty may repeat before the first pass finishes"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: older duties have no reserved capacity or saved position")
def test_older_work_cannot_starve_while_new_work_arrives_every_turn(wake_recovery: RecoveryBoard) -> None:
    older = _older_work(wake_recovery, TURN + 1)
    backlog = set(older)
    unseen = set()
    covered = []

    for _ in range(ceil(len(older) / POLICY.older_share)):
        unseen.update(event.id for event in wake_recovery.questions(TURN))
        turn, _ = _turn(wake_recovery)
        assert turn and turn[0] in unseen
        unseen.difference_update(turn)
        covered.extend(item for item in turn if item in backlog)
        if len(covered) >= len(older):
            break

    assert covered[:len(older)] == list(older), "The older pass must reach all 201 original duties without gaps or repeats"


@pytest.mark.parametrize("use_returned_cursor", [True, False], ids=["cursor", "implicit"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: no durable older cursor exists across restart")
def test_restart_during_older_pass_continues_at_the_next_page(
    wake_recovery: RecoveryBoard, use_returned_cursor: bool,
) -> None:
    older = _older_work(wake_recovery, TURN + 1)
    forward = wake_recovery.receipt_mark()
    first = wake_recovery.page()
    wake_recovery.tick(TIMING.scan_interval)
    wake_recovery.restart()
    second = wake_recovery.page(first.cursor if use_returned_cursor else None)

    assert first.ids == older[:PAGE], "The older pass must start even after the forward receipt catches up"
    assert first.cursor is not None
    assert second.ids == older[PAGE:PAGE * 2], "The older pass must resume without repeats or gaps"
    assert wake_recovery.receipt_mark() == forward


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="T359: the last page of a turn still offers a fifth page")
def test_forward_turn_stops_at_two_hundred_with_an_implicit_continuation(wake_recovery: RecoveryBoard) -> None:
    new = wake_recovery.questions(TURN + 1)
    page, cursor = _turn(wake_recovery)

    assert page == tuple(event.id for event in new[:TURN])
    assert cursor is None, "Page four must end the current turn"
    assert wake_recovery.page().ids[:1] == (new[-1].id,), "The next turn must begin with the remaining unseen duty"
