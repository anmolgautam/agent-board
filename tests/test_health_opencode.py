"""The facts of the page and of `board status` against what waking a real OpenCode lane produces."""

import sys

import pytest

from agent_board import cli_opencode, cli_pickup, store_chat_owner
from agent_board.health import read_health
from agent_board.health_read import SENT_BY_ITSELF, WakeRuntime, read_people, wake_view
from agent_board.store_threads import AllBoards
from agent_board.store_wake_hold import INTERRUPTED, QUEUED, TOLD
from agent_board.wake_opencode import HOST_REASONS
from chat_board import AGENT, CHANNEL, CHAT, chat_board
import opencode_standin as standin

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
REASONS = sorted({*HOST_REASONS, *TOLD, *cli_opencode.WAITS} - SENT_BY_ITSELF)


@pytest.fixture
def board(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch) as opened:
        yield opened


def _runtime(board, hold=None):
    return WakeRuntime(hold_reason=board.runtime.hold_reason if hold is None else lambda *_: hold, limit_hold=board.runtime.limit_hold)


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
