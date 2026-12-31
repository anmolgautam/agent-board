"""The facts of the page and of `board status` against what waking a real OpenCode lane produces."""

from datetime import UTC, datetime
import sys
from types import SimpleNamespace

import pytest

from agent_board import cli_opencode, cli_pickup, cli_status, next_steps, server_status, store_chat_owner
from agent_board.health import read_health
from agent_board.health_read import SENT_BY_ITSELF, WakeRuntime, read_people, wake_view
from agent_board.store_threads import AllBoards
from agent_board.store_wake_hold import INTERRUPTED, QUEUED, TOLD
from agent_board.wake_opencode import HOST_REASONS
from agent_board.web_api import boards, task_catalog
from chat_board import AGENT, CHANNEL, CHAT, chat_board
import opencode_standin as standin

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
REASONS = sorted({*HOST_REASONS, *TOLD, *cli_opencode.WAITS} - SENT_BY_ITSELF)


@pytest.fixture
def board(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch) as opened:
        yield opened


def _runtime(board, hold=None):
    return WakeRuntime(hold_reason=board.runtime.hold_reason if hold is None else lambda *_: hold, limit_hold=board.runtime.limit_hold,
                       last_ran=board.runtime.last_ran)


def _wake(board, hold=None):
    with board.store._read() as now:
        row = read_people(board.store._db, {(CHANNEL, AGENT)})[CHANNEL, AGENT]
        return wake_view(row, _runtime(board, hold), now, (CHANNEL,))


def _problem(board):
    with board.store._read() as now:
        return read_health(board.store._db, AllBoards(), CHANNEL, now, None, _runtime(board))[CHANNEL].item(AGENT)


@pytest.mark.parametrize("reason", REASONS)
def test_every_reason_that_holds_a_chat_says_that_it_cannot_be_started(board, reason):
    view = _wake(board, reason)
    assert (view.state, view.reason, view.works) == ("unavailable", "wake_on_hold", False)


def test_a_notice_that_already_waits_in_the_chat_is_no_hold(board):
    assert _wake(board).works and all(_wake(board, reason).works for reason in SENT_BY_ITSELF)
    assert QUEUED in SENT_BY_ITSELF and INTERRUPTED not in SENT_BY_ITSELF


def _archive(board, archived=True):
    with standin._locked(board.program.parent) as state:
        state["chats"][CHAT]["time"] = {"created": 1, **({"archived": 5} if archived else {})}


@pytest.mark.parametrize(("hold", "reason", "words"), [
    (_archive, "opencode_archived", "That chat is archived. Restore it to wake it."),
    (lambda board: standin.revert(board.program, CHAT, commit=False), "revert", "Finish or undo the revert in OpenCode."),
])
def test_the_page_names_the_same_step_as_wake_show(board, hold, reason, words):
    hold(board)
    board.ask()
    board.run(3600)
    assert board.show()["unavailable_reason"] == reason and words in cli_pickup.wake_text("show", board.show())
    fix = _problem(board).fix
    assert (fix.say, fix.text) == (f"Open its OpenCode chat. {words} Then paste:", "Check the board.")


def test_a_wake_that_ends_soon_names_what_comes_before_the_line(board):
    _archive(board)
    board.ask()
    board.step(3)
    board.clock.advance(6.5 * 86_400)
    board.store._db.execute("UPDATE sessions SET last_seen=?", (board.clock.now(),))
    board.step(3)
    with board.store._read() as now:
        found = read_health(board.store._db, AllBoards(), CHANNEL, now, None, _runtime(board))[CHANNEL]
    assert [wake.fix.say for wake in found.wakes] == [
        "Open its OpenCode chat. That chat is archived. Restore it to wake it. Then paste:"]


def test_a_restored_chat_gets_its_wake_without_the_line(board):
    _archive(board)
    board.ask()
    board.run(1200)
    assert (board.sends(), _wake(board).works) == (0, False)
    _archive(board, archived=False)
    board.run(660)
    assert board.sends() > 0 and _wake(board).works


def test_a_lost_notice_is_explained_as_in_wake_show(board):
    board.ask()
    board.step(3)
    standin.revert(board.program, CHAT, commit=True)
    board.run(3600)
    assert board.show()["unavailable_reason"] == "notice_unknown"
    assert _problem(board).fix.then == cli_opencode.WAITS["notice_unknown"]


def test_a_chat_that_was_deleted_before_its_wake_was_confirmed_is_gone(board):
    assert _wake(board, "opencode_gone").chat_gone


def test_an_interrupted_chat_is_a_problem_until_somebody_writes_in_it(board):
    standin.update(board.program, long_turns=True)
    board.ask()
    board.step(3)
    standin.press_stop(board.program, CHAT)
    board.run(3600)
    assert board.runtime.hold_reason(AGENT, board.key.generation) == "interrupted"
    problem = _problem(board)
    assert problem.state == "not_reachable" and problem.fix.text == "Check the board."
    assert problem.fix.then == cli_opencode.WAITS["interrupted"]


def _stop_then_write_again(board):
    """The person presses Stop, work comes and waits for an hour, and then the person writes a long turn."""
    standin.update(board.program, long_turns=True)
    standin.start_turn(board.program, CHAT)
    standin.press_stop(board.program, CHAT)
    board.ask()
    board.run(3600)
    assert _problem(board) is not None
    standin.start_turn(board.program, CHAT)
    board.run(660)
    assert board.runtime.hold_reason(AGENT, board.key.generation) == "interrupted_running"


def _page(board):
    """The side list and the agent's row on the Agents page."""
    live = {"activity": None, "wake": _runtime(board)}
    with board.store._read() as now:
        lane = task_catalog.read_lane(board.store._db, AllBoards(), CHANNEL, now, 0, 1, **live)
        rows = boards.read_presence(board.store._db, AllBoards(), board=CHANNEL, before=None, limit=50, now=now, **live)
    return lane.needs_you, next(row for row in rows if row.name == AGENT)


def _status(board):
    """What `board status` prints, from the facts of this board."""
    service = SimpleNamespace(store=board.store, version="0.4.0")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server_status, "snapshot_activity", lambda _: None)
        patch.setattr(server_status, "wake_runtime", lambda _: _runtime(board))
        report = server_status.for_owner(service, None, {})
    return cli_status.render({**report, "running": True}, outdated=False, apps=[], now=datetime.fromtimestamp(board.clock.now(), UTC))


def test_needs_you_does_not_name_a_chat_that_runs_again(board):
    _stop_then_write_again(board)
    needs, _ = _page(board)
    assert (needs.unreachable.count, needs.problems.count, needs.count) == (0, 0, 0)


def test_the_agents_page_asks_nothing_for_a_chat_that_runs_again(board):
    _stop_then_write_again(board)
    _, row = _page(board)
    assert (row.needs_you, row.fix, row.wake.state, row.wake.unavailable_reason) == (False, None, "verified", None)


def test_board_status_calls_a_chat_that_runs_again_no_problem(board):
    _stop_then_write_again(board)
    code, lines = _status(board)
    assert (code, lines[0]) == (0, "All is well.")


def test_a_chat_that_was_stopped_once_more_is_a_problem_in_every_place(board):
    _stop_then_write_again(board)
    standin.press_stop(board.program, CHAT)
    board.run(1200)
    assert board.runtime.hold_reason(AGENT, board.key.generation) == "interrupted"
    needs, row = _page(board)
    code, lines = _status(board)
    assert (needs.unreachable.count, row.needs_you, row.wake.unavailable_reason) == (1, True, "wake_on_hold")
    assert code == 1 and any(cli_opencode.WAITS["interrupted"] in line for line in lines)


def test_the_end_of_a_turn_that_the_board_saw_is_a_sign_of_life(board):
    _stop_then_write_again(board)
    standin.end_turn(board.program, CHAT)
    board.run(60)
    assert board.sends() == 1 and _problem(board) is None
    board.run(500)
    assert _problem(board) is None
    board.run(120)
    assert _problem(board).state == "no_answer"


def test_a_second_stop_leaves_ten_minutes_before_the_chat_is_a_problem(board):
    _stop_then_write_again(board)
    standin.press_stop(board.program, CHAT)
    board.run(500)
    assert board.runtime.hold_reason(AGENT, board.key.generation) == "interrupted" and _problem(board) is None
    board.run(160)
    assert _problem(board).state == "not_reachable"


def test_a_running_chat_that_waits_for_its_person_comes_back_to_the_owner(board):
    _stop_then_write_again(board)
    standin.ask_person(board.program, CHAT, "session.permission.list")
    # The next look finds it, and nobody waits ten minutes more.
    board.run(40)
    needs, row = _page(board)
    code, lines = _status(board)
    assert (needs.unreachable.count, row.needs_you, row.wake.unavailable_reason, code) == (1, True, "wake_on_hold", 1)
    assert _problem(board).fix.say == f"Open its OpenCode chat. {cli_opencode.WAITS['interrupted_asks']} Then paste:"
    # A turn that stands still is no sign of life.
    ran_at = board.runtime.last_ran(AGENT, board.key.generation)
    board.run(120)
    assert board.runtime.last_ran(AGENT, board.key.generation) == ran_at
    standin.ask_person(board.program, CHAT, None)
    board.run(60)
    assert _problem(board) is None


def test_a_turn_of_an_earlier_wake_is_no_sign_of_life(board):
    _stop_then_write_again(board)
    generation = board.key.generation
    assert board.runtime.last_ran(AGENT, generation) is not None
    assert board.runtime.last_ran(AGENT, generation + 1) is None


def test_the_page_says_how_to_repeat_a_confirmation_that_was_not_sent(board):
    with board.store._write():
        board.store._db.execute("UPDATE wake_targets SET state='approved'")
    view = _wake(board, "opencode_stopped")
    fix = next_steps.reachable_again(next_steps.Chat(AGENT, "OpenCode"), "opencode", view)
    assert view.reason == "wake_on_hold" and fix.then == "OpenCode is not running, so the confirmation was not sent. " \
        "Open it, then enable wake again in the chat."
    archived = next_steps.reachable_again(next_steps.Chat(AGENT, "OpenCode"), "opencode", _wake(board, "opencode_archived"))
    assert archived.say == "Open its OpenCode chat. That chat is archived. Restore it, and enable wake again in the chat. Then paste:"


def test_a_deleted_chat_is_gone_and_a_moved_agent_is_not(board):
    board.ask()
    standin.update(board.program, chats={})
    board.step(3)
    assert _wake(board).chat_gone
    board.run(3600)
    assert _problem(board).state == "chat_ended"
    with board.store._write():
        store_chat_owner.move(board.store._db, AGENT, CHAT, "ses_thenewchat00001")
    moved = _wake(board)
    assert (moved.state, moved.chat_gone, moved.works) == ("off", False, False)
    assert _problem(board).state == "not_reachable"
