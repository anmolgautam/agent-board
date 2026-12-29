"""The facts of the page and of `board status` against what waking a real OpenCode lane produces."""

import sys

import pytest

from agent_board import cli_opencode, store_chat_owner
from agent_board.health import read_health
from agent_board.health_read import WakeRuntime, read_people, wake_view
from agent_board.store_threads import AllBoards
from agent_board.store_wake_hold import QUEUED, TOLD
from agent_board.wake_opencode import HOST_REASONS
from chat_board import AGENT, CHANNEL, CHAT, chat_board
import opencode_standin as standin

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
REASONS = sorted({*HOST_REASONS, *TOLD, *cli_opencode.WAITS})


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
    assert _wake(board).works and _wake(board, QUEUED).works


def test_an_interrupted_chat_is_a_problem_until_somebody_writes_in_it(board):
    standin.update(board.program, long_turns=True)
    board.ask()
    board.step(3)
    standin.press_stop(board.program, CHAT)
    board.run(3600)
    assert board.runtime.hold_reason(AGENT, board.key.generation) == "interrupted"
    problem = _problem(board)
    assert problem.state == "not_reachable" and problem.fix.text == "Check the board."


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
