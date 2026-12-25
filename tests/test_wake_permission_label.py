"""The wake label keeps naming a reported permission prompt after the hold lapses, until it is cleared."""

import pytest

from agent_board import api_wake, store_wake_budget, store_wake_dispatch as dispatch
from agent_board import store_wake_permission as permission
from agent_board.wake_channel_registry import ChannelRegistry
from _wake_recovery import _RECOVERY_THREAD, RecoveryBoard, WAKE_RECOVERY_POLICY as POLICY, wake_recovery as wake_recovery

_OPEN = " (permission prompt open)"
_HOLD = dispatch.PERMISSION_HOLD_SECONDS


def _label(board: RecoveryBoard) -> str | None:
    """Read the exact delivery label the CLI, MCP and web clients receive."""
    channels = ChannelRegistry(clock=board.clock.now)
    channels.register(board.window.name, board.window.handle, _RECOVERY_THREAD, _RECOVERY_THREAD, capacity=1)
    view, _ = api_wake.dispatch(
        board.store, board.window.name, board.window.handle, "GET", "/wake", {}, wake_available=True, channels=channels,
    )
    state = view.get("delivery_state")
    assert state is None or isinstance(state, str)
    return state


def _report(board: RecoveryBoard) -> None:
    with board.store._write() as now:
        assert permission.report(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def _clear(board: RecoveryBoard) -> None:
    with board.store._write() as now:
        assert permission.clear(board.store._db, board.window.name, board.window.handle, _RECOVERY_THREAD, now)


def _replay(board: RecoveryBoard, *, hold: bool, gap: float, until: float) -> tuple[float, list[tuple[float, str | None]]]:
    """Optionally report a prompt, ask one question ``gap`` seconds later, then scan every second."""
    if hold:
        _report(board)
    board.clock.advance(gap)
    asked = board.clock.now()
    board.questions(1)
    changes: list[tuple[float, str | None]] = []
    while board.clock.now() - asked < until:
        board.tick(1)
        label = _label(board)
        if not changes or changes[-1][1] != label:
            changes.append((board.clock.now() - asked, label))
    return asked, changes


def test_the_live_timeline_names_the_prompt_at_every_stage_after_the_lapse(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _, changes = _replay(board, hold=True, gap=6, until=POLICY.stall_after + 60)
    labels = [label for _, label in changes]
    # During the hold the label is unchanged; once it lapses, every label carries the suffix.
    assert labels == [
        "needs permission",
        "queued" + _OPEN,
        "sent (pickup unconfirmed)" + _OPEN,
        "awaiting pickup" + _OPEN,
        "sent (pickup unconfirmed)" + _OPEN,
        "awaiting pickup" + _OPEN,
        "sent (pickup unconfirmed)" + _OPEN,
        "awaiting pickup" + _OPEN,
        "needs owner" + _OPEN,
        "stalled" + _OPEN,
    ]
    assert len(board.notices) == 4  # The first notice and the 2/10/30 reminders ran after the lapse.
    _clear(board)
    assert _label(board) == "stalled"


def test_during_the_hold_an_escalated_duty_keeps_the_combined_label(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    board.read_initial(1)
    for _ in range(POLICY.stall_after // 60 + 1):
        board.tick(60)
    assert _label(board) == "stalled"
    _report(board)
    assert _label(board) == "stalled" + _OPEN
    board.tick(_HOLD)
    assert _label(board) == "stalled" + _OPEN  # Same words once the hold has lapsed.


def _lapse(board: RecoveryBoard) -> None:
    board.read_initial(1)
    _report(board)
    board.tick(_HOLD)
    assert _label(board) is not None and _label(board) != "needs permission"


_BASES = [
    # (dispatch state, recovery status, sent_at, received_at, plain label)
    ("queued", None, None, None, "queued"),
    ("dispatching", None, None, None, "queued"),
    ("sent", None, 100.0, None, "sent (pickup unconfirmed)"),
    ("sent", None, 40.0, None, "awaiting pickup"),
    ("idle", None, None, 90.0, "received"),
    ("deferred", None, None, None, "deferred (waiting for the window)"),
    ("uncertain", None, None, None, "uncertain"),
    ("failed", None, None, None, "failed"),
    ("queued", "budget held", None, None, "budget held"),
    ("sent", "needs owner", 40.0, None, "needs owner"),
    ("sent", "stalled", 40.0, None, "stalled"),
    ("sent", "Awaiting pickup", 40.0, None, "Awaiting pickup"),
    ("sent", "Delivery unconfirmed", 40.0, None, "Delivery unconfirmed"),
]


@pytest.mark.parametrize("state,recovery,sent_at,received_at,plain", _BASES)
def test_every_label_gains_the_suffix_only_while_a_lapsed_prompt_is_recorded(
    state: str, recovery: str | None, sent_at: float | None, received_at: float | None, plain: str,
) -> None:
    def label(reported_at: float | None) -> str | None:
        return api_wake._delivery_label(state, recovery, 110.0, sent_at=sent_at, received_at=received_at,
                                        reported_at=reported_at)

    assert label(None) == plain
    assert label(5.0) == plain + _OPEN


@pytest.mark.parametrize("recovery,expected", [
    (None, "needs permission"),
    ("stalled", "stalled" + _OPEN),
    ("needs owner", "needs owner" + _OPEN),
    ("budget held", "budget held"),
])
@pytest.mark.parametrize("reported_at", [None, 5.0])
def test_during_the_hold_the_label_is_unchanged(recovery: str | None, expected: str, reported_at: float | None) -> None:
    assert api_wake._delivery_label("needs_permission", recovery, 110.0, sent_at=None, received_at=None,
                                    reported_at=reported_at) == expected


@pytest.mark.parametrize("state,received_at", [(None, None), ("idle", None), ("expired", None), ("revoked", 90.0)])
def test_a_missing_label_never_gains_a_suffix(state: str | None, received_at: float | None) -> None:
    assert api_wake._delivery_label(state, None, 110.0, sent_at=None, received_at=received_at, reported_at=5.0) is None


def test_budget_held_gains_the_suffix_after_the_lapse(
    wake_recovery: RecoveryBoard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = wake_recovery
    _lapse(board)
    with board.store._write():
        board.store._db.execute("UPDATE wake_dispatch SET state='queued',retry_at=1e9 WHERE agent=?", (board.key.agent,))
    monkeypatch.setattr(store_wake_budget, "available_at", lambda _db, _agent, now: now + 60)
    assert _label(board) == "budget held" + _OPEN
    _clear(board)
    assert _label(board) == "budget held"


def test_nothing_to_label_stays_unlabelled(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _report(board)
    assert _label(board) == "needs permission"
    board.tick(_HOLD)
    assert _label(board) is None  # Idle and never read: no delivery label to extend.


def test_a_bound_read_after_the_lapse_drops_the_suffix(wake_recovery: RecoveryBoard) -> None:
    board = wake_recovery
    _lapse(board)
    assert _label(board).endswith(_OPEN)
    board.pending_read()
    assert not _label(board).endswith(_OPEN)


def test_a_lapsed_hold_moves_the_schedule_end_onto_the_stall_alarm(tmp_path) -> None:
    # The hold length plus the last reminder delay equals the stall age, so after a lapsed hold the
    # schedule ends just as the stall alarm fires, and stalled (checked first) wins almost at once.
    assert dispatch.PERMISSION_HOLD_SECONDS + POLICY.retry_delays[-1] == POLICY.stall_after

    def window(hold: bool) -> tuple[float, float]:
        board = RecoveryBoard(tmp_path / f"timing-{hold}.sqlite", "claude_channel")
        try:
            _, changes = _replay(board, hold=hold, gap=6 if hold else 0, until=POLICY.stall_after + 60)
        finally:
            board.store.close()
        owner = next(at for at, label in changes if label and label.startswith("needs owner"))
        stalled = next(at for at, label in changes if label and label.startswith("stalled"))
        return owner, stalled

    owner, stalled = window(hold=False)
    assert (owner, stalled) == (1802, POLICY.stall_after)  # About 30 minutes of needs owner first.
    owner, stalled = window(hold=True)
    assert stalled == POLICY.stall_after
    assert 0 < stalled - owner < 60  # Needs owner shows for seconds; the 2/10/30 schedule ended late.
