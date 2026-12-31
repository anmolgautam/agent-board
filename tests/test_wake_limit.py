"""The wake limits: what they allow, how a held wake is shown, and the one message about the daily limit."""

from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
import time

import pytest

from agent_board import api_wake, cli_pickup, pickup_runtime, store_wake_dispatch as dispatch, store_wake_limit
from agent_board.board_policy import BoardPolicy
from agent_board.clock import FakeClock
from agent_board.store import Store
from agent_board.wake_channel_registry import ChannelRegistry
from _sqlite_procs import SPAWN, spawn_worker
from _wake_recovery import RecoveryBoard, _RECOVERY_CHANNEL, _RECOVERY_THREAD
from chat_board import AGENT, CHANNEL, LEAD, chat_board, pretend_macos
from waits import MUST_HAPPEN

METHODS = ("codex_queue", "claude_channel", "opencode_session")
DAY, HOUR = 86400.0, 3600.0
START = 1_000_000.0
DAILY, HOURLY = 200, 10


class Desk:
    """One bound agent with either of the two test boards behind it, and what its owner can see."""

    def __init__(self, board, agent, channel, sender) -> None:
        self.board, self.agent, self.channel, self.sender = board, agent, channel, sender
        self.clock.advance(START - self.clock.now())
        board.bind(*((2,) if isinstance(board, RecoveryBoard) else ()))

    @property
    def clock(self):
        return self.board.clock

    @property
    def store(self):
        return self.board.store

    @property
    def doorbells(self):
        return self.board.doorbells if isinstance(self.board, RecoveryBoard) else self.board.runtime._doorbells

    def spend(self, ages) -> None:
        """Record earlier wakes, each ``age`` seconds ago."""
        with self.store._write() as now:
            spend(self.store._db, self.agent, [now - age for age in ages])

    def full_day(self, *, oldest: float = DAY - 5000, count: int = DAILY) -> float:
        """Use the day's wakes, well before the last hour, and return when the first one leaves the window."""
        self.spend([oldest - index * 60 for index in range(count)])
        return self.clock.now() - oldest + DAY

    def ask(self, count: int = 1):
        if isinstance(self.board, RecoveryBoard):
            return self.board.questions(count)
        return [self.board.ask(f"Question {index}") for index in range(count)]

    def done(self, question) -> None:
        self.board.resolve(question) if isinstance(self.board, RecoveryBoard) else self.board.answer(question)

    def reads(self) -> None:
        """The agent reads its open work, so the next work needs a wake of its own."""
        self.board.page() if isinstance(self.board, RecoveryBoard) else self.board.reads_pending()

    def step(self, seconds: float = 0) -> None:
        self.board.tick(seconds) if isinstance(self.board, RecoveryBoard) else self.board.step(seconds)

    def sent(self) -> int:
        return len(self.board.notices) if isinstance(self.board, RecoveryBoard) else self.board.sends()

    def restart(self) -> None:
        self.board.restart()

    def show(self) -> dict[str, object]:
        if not isinstance(self.board, RecoveryBoard):
            return self.board.show()
        channels = ChannelRegistry(clock=self.clock.now)
        channels.register(self.agent, self.board.window.handle, _RECOVERY_THREAD, _RECOVERY_THREAD, capacity=1)
        return api_wake.dispatch(self.store, self.agent, self.board.window.handle, "GET", "/wake", {},
                                 wake_available=True, channels=channels)[0]

    def limit(self) -> tuple[object, object]:
        shown = self.show()
        return shown.get("wake_limit"), shown.get("next_wake_at")

    def told(self) -> list[tuple[str, int, list[str]]]:
        """The board's own posts about the limit: text, thread and recipients."""
        with self.store._read():
            rows = self.store._db.execute(
                """SELECT json_extract(e.data,'$.text') AS text,e.thread_id,(SELECT json_group_array(agent) FROM inbox WHERE event_id=e.id) AS who
                   FROM events e WHERE e.author IS NULL AND e.type='post' AND json_extract(e.data,'$.text') LIKE '%daily limit%' ORDER BY e.id""",
            ).fetchall()
        return [(row["text"], row["thread_id"], row["who"]) for row in rows]


def spend(db, agent: str, times) -> None:
    for at in times:
        attempt = db.execute("INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,'sent') RETURNING id", (agent, at)).fetchone()[0]
        db.execute("INSERT INTO wake_budget_charges(agent,at,legacy_attempt_id) VALUES (?,?,?)", (agent, at, attempt))


@pytest.fixture
def desk(request, tmp_path, monkeypatch) -> Iterator[Desk]:
    method = getattr(request, "param", "codex_queue")
    if method == "opencode_session":
        pretend_macos(tmp_path, monkeypatch)
        with chat_board(tmp_path, monkeypatch) as board:
            yield Desk(board, AGENT, CHANNEL, LEAD)
        return
    board = RecoveryBoard(tmp_path / "board.sqlite", method)
    try:
        yield Desk(board, board.window.name, _RECOVERY_CHANNEL, board.sender)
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
    assert desk.sent() == 2 and desk.told() == []


@every_method
def test_all_work_kept_back_arrives_in_one_wake_with_its_count(desk: Desk) -> None:
    opens = desk.full_day()
    asked = desk.ask(4)
    desk.step(3)
    assert desk.sent() == 0
    desk.done(asked[1])
    desk.step(opens - desk.clock.now())
    assert desk.sent() == 1
    if isinstance(desk.board, RecoveryBoard):
        assert desk.board.notices[-1][2] == 3
        assert desk.board.page().ids == tuple(event.id for event in asked if event is not asked[1])
    else:
        message, = desk.board.inside()["messages"]
        assert "3 " in str(message)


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
    assert desk.doorbells.limits.hold(desk.agent, desk.board.key.generation).waiting == 1
    assert len(desk.told()) == 1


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


@pytest.mark.parametrize(("day_opens", "named"), [(100, "hour"), (900, "day")])
def test_the_limit_that_opens_last_is_named_with_the_time_of_the_wake(desk: Desk, day_opens: float, named: str) -> None:
    desk.full_day(oldest=DAY - day_opens, count=DAILY - HOURLY)
    desk.spend([HOUR - 500 - 60 * index for index in range(HOURLY)])
    desk.ask()
    desk.step(3)
    assert desk.limit() == (named, START + max(500, day_opens))
    assert len(desk.told()) == int(named == "day")
    with desk.store._write() as now:
        assert (store_wake_limit.tell(desk.store, desk.board.key, now) is None) is (named == "hour")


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
    assert "| daily wake limit reached, next wake possible at 20:40" in cli_pickup.wake_text("show", desk.show())


# The one message.

def test_the_coordinator_hears_once_what_waits_and_until_when(desk: Desk, in_kolkata) -> None:
    opens = desk.full_day()
    first, *_ = desk.ask(4)
    desk.step(3)
    assert desk.told() == [(
        f"Wake for {desk.agent} is at its daily limit of 200. 4 requests wait. The next wake is possible at {_local(opens)}. "
        "The owner can write in its chat to continue now.",
        _thread(desk, first), f'["{desk.sender}"]',
    )]
    with desk.store._read():
        cause = desk.store._db.execute("SELECT cause FROM events WHERE author IS NULL AND type='post'").fetchone()[0]
    assert cause == int(first.id[2:])


def _thread(desk: Desk, event) -> int:
    with desk.store._read():
        return desk.store._db.execute("SELECT thread_id FROM events WHERE id=?", (int(event.id[2:]),)).fetchone()[0]


def test_requests_that_the_agent_has_read_do_not_wait_for_the_wake(desk: Desk) -> None:
    desk.full_day()
    desk.ask(2)
    desk.reads()
    newer, = desk.ask()
    desk.step(3)
    (text, thread, _), = desk.told()
    assert "1 request waits." in text and thread == _thread(desk, newer)


def test_one_request_is_named_in_the_singular(desk: Desk) -> None:
    desk.full_day()
    desk.ask()
    desk.step(3)
    assert "1 request waits." in desk.told()[0][0]


@every_method
def test_a_hold_is_told_once_through_scans_new_work_restarts_and_single_slots(desk: Desk) -> None:
    opens = desk.full_day()
    desk.ask()
    desk.step(3)
    for _ in range(5):
        desk.step(15)
    assert len(desk.told()) == 1
    desk.restart()
    desk.ask()
    for _ in range(3):
        desk.step(15)
    assert len(desk.told()) == 1
    desk.step(opens - desk.clock.now())
    assert desk.sent() == 1
    for _ in range(4):
        desk.reads()
        desk.ask()
        desk.step(10)
    assert desk.sent() < 5 and desk.limit()[0] == "day", "The day's limit must be reached again at once"
    assert len(desk.told()) == 1


def test_a_new_hold_a_day_later_is_told_again(desk: Desk) -> None:
    desk.full_day()
    question, = desk.ask()
    desk.step(3)
    desk.board.resolve(question)
    told_at = desk.clock.now()
    desk.step(DAY - 10)
    desk.full_day()
    desk.ask()
    desk.step(3)
    assert desk.limit()[0] == "day" and len(desk.told()) == 1
    desk.step(told_at + DAY - desk.clock.now())
    desk.step(15)
    assert len(desk.told()) == 2


def test_the_lead_of_the_channel_gets_no_message_about_itself(desk: Desk) -> None:
    with desk.store._write():
        desk.store._db.execute("UPDATE channels SET lead=? WHERE channel=?", (desk.agent, desk.channel))
    desk.full_day()
    desk.ask()
    desk.step(3)
    assert desk.limit()[0] == "day" and desk.told() == []


def test_a_message_waits_until_somebody_can_get_it(desk: Desk, monkeypatch) -> None:
    desk.full_day()
    desk.ask()
    monkeypatch.setattr(store_wake_limit, "recipient", lambda *_: None)
    desk.step(3)
    assert desk.told() == []
    monkeypatch.undo()
    desk.step(15)
    assert len(desk.told()) == 1


def test_the_search_for_an_earlier_message_reads_only_one_day(desk: Desk) -> None:
    db = desk.store._db
    with desk.store._write() as now:
        db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<20000)
                      INSERT INTO events(thread_id,type,author,state,created_at,data)
                      SELECT (SELECT min(id) FROM threads),'post',NULL,'',?,json_object('text','Old') FROM n""", (now - 2 * DAY,))
    desk.ask()
    steps = [0]

    def count() -> int:
        steps[0] += 1
        return 0

    db.set_progress_handler(count, 100)
    try:
        assert store_wake_limit.told_at(db, desk.agent, desk.clock.now()) is None
    finally:
        db.set_progress_handler(None, 0)
    assert steps[0] < 50


def test_a_listening_agent_needs_no_wake_and_no_message(desk: Desk, monkeypatch) -> None:
    desk.full_day()
    listening = [True]
    monkeypatch.setattr(desk.doorbells.limits, "_listener_live", lambda *_: listening[0])
    desk.ask()
    desk.step(3)
    assert desk.told() == [] and desk.doorbells.limits.hold(desk.agent, desk.board.key.generation) is None
    listening[0] = False
    desk.step(15)
    assert len(desk.told()) == 1


def _another_wake_takes_the_last_slot(desk: Desk, monkeypatch, ages) -> None:
    """Between the scan and the send, another attempt of the same agent uses up a limit."""
    begin, taken = dispatch.begin, []

    def late(db, key, now, **options):
        if not taken:
            taken.append(key)
            spend(db, desk.agent, [now - age for age in ages])
        return begin(db, key, now, **options)

    monkeypatch.setattr(dispatch, "begin", late)
    desk.ask()
    desk.step(3)
    assert taken == [desk.board.key] and desk.sent() == 0


@pytest.mark.parametrize("restarts", [False, True])
@every_method
def test_a_slot_lost_between_scan_and_send_is_still_shown_and_told(desk: Desk, monkeypatch, restarts: bool) -> None:
    opens = desk.full_day(count=DAILY - 1)
    _another_wake_takes_the_last_slot(desk, monkeypatch, [0])
    if restarts:
        desk.restart()
    for _ in range(12):
        desk.step(30)
        found = desk.doorbells.limits.hold(desk.agent, desk.board.key.generation)
        assert found is not None and (found.limit, found.opens_at, found.waiting) == ("day", opens, 1)
        assert desk.limit() == ("day", opens)
    assert len(desk.told()) == 1 and desk.sent() == 0
    desk.step(opens - desk.clock.now())
    assert desk.sent() == 1 and len(desk.told()) == 1


def test_an_hour_slot_lost_between_scan_and_send_is_still_shown(desk: Desk, monkeypatch) -> None:
    desk.spend([HOUR - 500 - 60 * index for index in range(HOURLY - 1)])
    _another_wake_takes_the_last_slot(desk, monkeypatch, [0])
    desk.step(30)
    found = desk.doorbells.limits.hold(desk.agent, desk.board.key.generation)
    assert found is not None and (found.limit, found.opens_at) == ("hour", START + 500)
    assert desk.told() == []


def test_a_slot_lost_after_the_reservation_is_still_shown_and_told(desk: Desk, monkeypatch) -> None:
    desk.full_day(count=DAILY - 1)
    emit, taken = dispatch.mark_emitting, []

    def late(db, attempt, now):
        if not taken:
            taken.append(attempt)
            spend(db, desk.agent, [now])
        return emit(db, attempt, now)

    monkeypatch.setattr(dispatch, "mark_emitting", late)
    desk.ask()
    for _ in range(12):
        desk.step(30)
    assert taken and desk.sent() == 0 and len(desk.told()) == 1
    assert desk.doorbells.limits.hold(desk.agent, desk.board.key.generation) is not None


def test_a_slot_that_is_given_back_is_used_at_once(desk: Desk, monkeypatch) -> None:
    desk.full_day(count=DAILY - 1)
    _another_wake_takes_the_last_slot(desk, monkeypatch, [0])
    with desk.store._write() as now:
        desk.store._db.execute("DELETE FROM wake_budget_charges WHERE agent=? AND at=?", (desk.agent, now))
    desk.step(1)
    assert desk.sent() == 1


@pytest.mark.parametrize("charges", [DAILY, DAILY - 1])
@every_method
def test_work_that_an_earlier_version_put_off_is_found_after_the_start(desk: Desk, charges: int) -> None:
    opens = desk.full_day(count=charges)
    desk.ask()
    with desk.store._write():
        desk.store._db.execute("UPDATE wake_dispatch SET retry_at=? WHERE agent=?", (opens, desk.agent))
    desk.restart()
    desk.step(3)
    held = desk.doorbells.limits.hold(desk.agent, desk.board.key.generation)
    if charges == DAILY:
        assert held is not None and len(desk.told()) == 1 and desk.sent() == 0
    else:
        assert held is None and desk.told() == [] and desk.sent() == 1


def test_a_restart_does_not_shorten_the_wait_after_a_failed_send(desk: Desk) -> None:
    desk.board.send_outcome = "failed"
    desk.ask()
    desk.step(3)
    sent = desk.sent()
    desk.restart()
    desk.step(4)
    assert sent == desk.sent() == 1
    desk.step(1)
    assert desk.sent() == 2


def _scan_together(pipe, path, now, barrier) -> None:
    from agent_board import store_actions

    with closing(Store(path, clock=FakeClock(now))) as store:
        doorbells = pickup_runtime._Doorbells(store, store_actions.wake_duty_ids, store_actions.wake_duty_count,
                                              lambda *_: False, lambda *_: True, lambda *_: "sent")
        barrier.wait(timeout=MUST_HAPPEN)
        doorbells._scan()
        pipe.send(doorbells.limits.hold("recovery-window", 2) is not None)


def test_four_processes_write_one_message(desk: Desk) -> None:
    from contextlib import ExitStack

    desk.full_day()
    desk.ask()
    desk.clock.advance(3)
    barrier = SPAWN.Barrier(5)
    with ExitStack() as cleanup:
        children = [cleanup.enter_context(spawn_worker(_scan_together, desk.board.path, desk.clock.now(), barrier)) for _ in range(4)]
        barrier.wait(timeout=MUST_HAPPEN)
        assert [child.receive() for child in children] == [True] * 4
        for child in children:
            child.wait()
    assert len(desk.told()) == 1


# What the running server remembers for the page.

def test_the_scan_keeps_the_hold_for_the_page_and_lets_it_go(desk: Desk) -> None:
    opens = desk.full_day()
    question, = desk.ask()
    generation = desk.board.key.generation
    limits = desk.doorbells.limits
    assert limits.hold(desk.agent, generation) is None
    desk.step(3)
    found = limits.hold(desk.agent, generation)
    assert (found.limit, found.opens_at, found.waiting) == ("day", opens, 1)
    assert limits.hold(desk.agent, generation + 1) is None
    desk.reads()
    desk.done(question)
    desk.step(15)
    assert limits.hold(desk.agent, generation) is None
    desk.ask()
    desk.step(15)
    assert limits.hold(desk.agent, generation) is not None
    desk.clock.advance(opens - desk.clock.now())
    assert limits.hold(desk.agent, generation) is None, "The time has come, although no scan ran yet"


def test_a_scan_without_a_hold_reads_nothing_about_limits(desk: Desk) -> None:
    desk.ask()
    desk.step(3)
    desk.step(3)
    ran: list[str] = []
    desk.store._db.set_trace_callback(ran.append)
    try:
        desk.doorbells.limits.look([])
    finally:
        desk.store._db.set_trace_callback(None)
    assert ran == []


def test_a_held_binding_is_looked_at_again_only_after_a_while(desk: Desk) -> None:
    desk.full_day()
    desk.ask()
    desk.step(3)

    def statements(seconds: float) -> int:
        ran: list[str] = []
        desk.clock.advance(seconds)
        desk.store._db.set_trace_callback(ran.append)
        try:
            desk.doorbells.limits.look([desk.board.key])
        finally:
            desk.store._db.set_trace_callback(None)
        return len(ran)

    assert statements(2) == 0
    assert 0 < statements(10) < 20


# The owner page.

def _on_the_page(desk: Desk, **runtime):
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import read_presence
    from agent_board.web_api.context import WakeRuntime

    live = {"codex_available": True, "channel_connected": lambda *_: True, "limit_hold": desk.doorbells.limits.hold, **runtime}
    statements: list[str] = []
    desk.store._db.set_trace_callback(statements.append)
    try:
        with desk.store._read() as now:
            items = read_presence(desk.store._db, AllBoards(), board=desk.channel, before=None, limit=50, now=now, wake=WakeRuntime(**live))
    finally:
        desk.store._db.set_trace_callback(None)
    return next(item for item in items if item.name == desk.agent), statements


@every_method
def test_the_page_names_the_limit_and_the_time_without_a_query(desk: Desk) -> None:
    opens = desk.full_day()
    assert _on_the_page(desk)[0].wake_limit is None
    question, = desk.ask()
    desk.step(3)
    item, before = _on_the_page(desk, limit_hold=lambda *_: None)
    assert item.wake_limit is None
    item, held = _on_the_page(desk)
    assert item.wake.state == "verified"
    assert (item.wake_limit.limit, item.wake_limit.next_wake_at.timestamp()) == ("day", opens)
    assert len(held) == len(before)
    assert not any("wake_budget_charges" in statement for statement in held)
    desk.done(question)
    desk.step(15)
    assert _on_the_page(desk)[0].wake_limit is None


def test_the_page_names_no_limit_for_a_wake_that_cannot_work(desk: Desk) -> None:
    desk.full_day()
    desk.ask()
    desk.step(3)
    item, _ = _on_the_page(desk, codex_available=False)
    assert item.wake.state == "unavailable" and item.wake_limit is None


def test_the_server_hands_the_hold_to_the_page(desk: Desk, monkeypatch) -> None:
    from types import SimpleNamespace
    from agent_board.web_api.context import ApiContext

    runtime = SimpleNamespace(wake_available=True, codex_reason=None, hold_reason=lambda *_: None, limit_hold=desk.doorbells.limits.hold,
                              last_ran=lambda *_: None)
    context = SimpleNamespace(_service=SimpleNamespace(pickup_runtime=runtime))
    assert ApiContext.wake_runtime(context).limit_hold == desk.doorbells.limits.hold
