"""The wake limits: what they allow, and how a held wake is shown."""

from collections.abc import Iterator
from datetime import datetime
import time

import pytest

from agent_board import api_wake, cli_pickup, store_wake_dispatch as dispatch
from agent_board.board_policy import BoardPolicy
from agent_board.wake_channel_registry import ChannelRegistry
from _wake_recovery import RecoveryBoard, _RECOVERY_CHANNEL, _RECOVERY_THREAD

METHODS = ("codex_queue", "claude_channel")
DAY, HOUR = 86400.0, 3600.0
START = 1_000_000.0
DAILY, HOURLY = 200, 10


class Desk:
    """One bound agent on a test board, and what its owner can see."""

    def __init__(self, board: RecoveryBoard) -> None:
        self.board, self.agent, self.channel, self.sender = board, board.window.name, _RECOVERY_CHANNEL, board.sender
        self.clock.advance(START - self.clock.now())
        board.bind(2)

    @property
    def clock(self):
        return self.board.clock

    @property
    def store(self):
        return self.board.store

    @property
    def doorbells(self):
        return self.board.doorbells

    def spend(self, ages) -> None:
        """Record earlier wakes, each ``age`` seconds ago."""
        with self.store._write() as now:
            spend(self.store._db, self.agent, [now - age for age in ages])

    def full_day(self, *, oldest: float = DAY - 5000, count: int = DAILY) -> float:
        """Use the day's wakes, well before the last hour, and return when the first one leaves the window."""
        self.spend([oldest - index * 60 for index in range(count)])
        return self.clock.now() - oldest + DAY

    def ask(self, count: int = 1):
        return self.board.questions(count)

    def done(self, question) -> None:
        self.board.resolve(question)

    def reads(self) -> None:
        """The agent reads its open work, so the next work needs a wake of its own."""
        self.board.page()

    def step(self, seconds: float = 0) -> None:
        self.board.tick(seconds)

    def sent(self) -> int:
        return len(self.board.notices)

    def restart(self) -> None:
        self.board.restart()

    def show(self) -> dict[str, object]:
        channels = ChannelRegistry(clock=self.clock.now)
        channels.register(self.agent, self.board.window.handle, _RECOVERY_THREAD, _RECOVERY_THREAD, capacity=1)
        return api_wake.dispatch(self.store, self.agent, self.board.window.handle, "GET", "/wake", {},
                                 wake_available=True, channels=channels)[0]

    def limit(self) -> tuple[object, object]:
        shown = self.show()
        return shown.get("wake_limit"), shown.get("next_wake_at")


def spend(db, agent: str, times) -> None:
    for at in times:
        attempt = db.execute("INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'sent') RETURNING id", (agent, at)).fetchone()[0]
        db.execute("INSERT INTO wake_budget_charges(agent,at,legacy_attempt_id) VALUES (?,?,?)", (agent, at, attempt))


@pytest.fixture
def desk(request, tmp_path) -> Iterator[Desk]:
    board = RecoveryBoard(tmp_path / "board.sqlite", getattr(request, "param", "codex_queue"))
    try:
        yield Desk(board)
    finally:
        board.store.close()


every_method = pytest.mark.parametrize("desk", METHODS, indirect=True)


# What the limits allow.

def test_the_limits_of_a_board() -> None:
    policy = BoardPolicy()
    assert (policy.wake_minute_budget, policy.wake_hourly_budget, policy.wake_daily_budget) == (2, HOURLY, DAILY)


@every_method
def test_the_last_wake_of_the_day_goes_out_and_the_next_one_waits_for_its_time(desk: Desk) -> None:
    opens = desk.full_day(count=DAILY - 1)
    first, = desk.ask()
    desk.step(3)
    assert desk.sent() == 1 and desk.limit() == (None, None)
    desk.ask(3)
    desk.step(120)
    assert desk.sent() == 1
    assert desk.limit() == ("day", opens)
    desk.step(opens - 1 - desk.clock.now())
    assert desk.sent() == 1 and desk.limit() == ("day", opens)
    desk.step(1)
    assert desk.sent() == 2 and desk.limit() == (None, None)


@every_method
def test_the_eleventh_wake_of_an_hour_waits(desk: Desk) -> None:
    desk.spend([HOUR - 500 - 60 * index for index in range(HOURLY - 1)])
    opens = START + 500
    desk.ask()
    desk.step(3)
    assert desk.sent() == 1
    desk.ask()
    desk.step(120)
    assert desk.sent() == 1 and desk.limit() == ("hour", opens)
    desk.step(opens - 1 - desk.clock.now())
    assert desk.sent() == 1 and desk.limit() == ("hour", opens)
    desk.step(1)
    assert desk.sent() == 2


@every_method
def test_all_work_kept_back_arrives_in_one_wake_with_its_count(desk: Desk) -> None:
    opens = desk.full_day()
    asked = desk.ask(4)
    desk.step(3)
    assert desk.sent() == 0
    desk.done(asked[1])
    desk.step(opens - desk.clock.now())
    assert desk.sent() == 1
    assert desk.board.notices[-1][2] == 3
    assert desk.board.page().ids == tuple(event.id for event in asked if event is not asked[1])


# How a held wake is shown.

def _sent_once(desk: Desk, outcome: str = "uncertain") -> None:
    """One wake went out and its work stays open."""
    desk.board.send_outcome = outcome
    desk.ask()
    desk.step(3)
    assert desk.sent() == 1


@pytest.mark.parametrize("before", ["Delivery unconfirmed", "Awaiting pickup", "stalled"])
def test_the_limit_is_shown_instead_of_what_the_last_wake_did(desk: Desk, before: str) -> None:
    opens = desk.full_day(count=DAILY - 1)
    _sent_once(desk)
    if before == "Awaiting pickup":
        with desk.store._write():
            desk.store._db.execute("UPDATE wake_dispatch_attempts SET native_item_id='item' WHERE agent=?", (desk.agent,))
    if before == "stalled":
        desk.step(HOUR + 60)
    assert desk.show()["delivery_state"] == before, "Nothing is due yet, so the limit holds nothing back"
    assert desk.limit() == (None, None)
    desk.ask()
    desk.step(3)
    shown = desk.show()
    assert (shown["delivery_state"], shown["wake_limit"], shown["next_wake_at"]) == ("daily wake limit reached", "day", opens)


@pytest.mark.parametrize("desk", ["claude_channel"], indirect=True)
def test_a_reminder_that_is_due_is_held_too(desk: Desk) -> None:
    opens = desk.full_day(count=DAILY - 1)
    _sent_once(desk, "sent")
    desk.step(60)
    assert desk.limit() == (None, None)
    desk.step(120)
    assert desk.sent() == 1 and desk.limit() == ("day", opens)


def test_the_hour_limit_has_its_own_words(desk: Desk) -> None:
    desk.spend([HOUR - 500 - 60 * index for index in range(HOURLY)])
    desk.ask()
    desk.step(3)
    assert desk.show()["delivery_state"] == "hourly wake limit reached"


def test_the_minute_limit_is_not_shown(desk: Desk) -> None:
    desk.spend([20, 10])
    desk.ask()
    desk.step(3)
    assert desk.sent() == 0 and desk.limit() == (None, None)
    assert "limit" not in str(desk.show()["delivery_state"])


def test_the_limit_that_opens_last_is_named_with_the_time_of_the_wake(desk: Desk) -> None:
    desk.full_day(oldest=DAY - 100, count=DAILY - HOURLY)
    desk.spend([HOUR - 500 - 60 * index for index in range(HOURLY)])
    desk.ask()
    desk.step(3)
    assert desk.limit() == ("hour", START + 500)


def test_the_minute_limit_can_still_move_the_shown_time(desk: Desk) -> None:
    desk.full_day(oldest=DAY - 20, count=DAILY - 2)
    desk.spend([10, 10])
    desk.ask()
    desk.step(3)
    assert desk.limit() == ("day", START + 50)
    desk.step(START + 49 - desk.clock.now())
    assert desk.sent() == 0
    desk.step(1)
    assert desk.sent() == 1


def test_nothing_waiting_shows_no_limit(desk: Desk) -> None:
    desk.full_day()
    desk.step(3)
    assert desk.limit() == (None, None)
    question, = desk.ask()
    desk.step(3)
    assert desk.limit()[0] == "day"
    desk.board.resolve(question)
    assert desk.limit() == (None, None) and "limit" not in str(desk.show()["delivery_state"])


@pytest.mark.parametrize("desk", ["claude_channel"], indirect=True)
def test_a_permission_prompt_and_an_ended_binding_are_not_hidden(desk: Desk) -> None:
    desk.full_day()
    desk.ask()
    desk.step(3)
    key = desk.board.key
    with desk.store._write() as now:
        assert dispatch.hold_for_permission(desk.store._db, key, now)
    assert desk.show()["delivery_state"] == "needs permission" and desk.limit() == (None, None)
    desk.step(dispatch.PERMISSION_HOLD_SECONDS + 3)
    assert desk.show()["delivery_state"] == "daily wake limit reached (permission prompt open)"
    with desk.store._write() as now:
        desk.store._db.execute("UPDATE wake_targets SET expires_at=? WHERE agent=?", (now, desk.agent))
    shown = desk.show()
    assert shown["binding_state"] == "expired" and desk.limit() == (None, None) and "limit" not in str(shown["delivery_state"])


@pytest.fixture
def in_kolkata(monkeypatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _local(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%H:%M")


def test_the_text_names_the_limit_and_the_local_time(desk: Desk, in_kolkata) -> None:
    opens = desk.full_day()
    assert _local(opens) == "20:40"
    desk.ask()
    desk.step(3)
    assert "| daily wake limit reached, next wake possible at 20:40" in cli_pickup._wake_format("show", desk.show())[0]
