"""A confirmation that did not reach its chat, and what the board says until the next one can go out."""

import re
import sys

import pytest

from agent_board import api_wake, cli_opencode, store_wake, wake_lane
from agent_board.cli_pickup import wake_text
from chat_board import AGENT, CHAT, chat_board
import opencode_standin as standin
from test_health_opencode import _page, _status

LIMIT = store_wake._AGENT_WINDOW_SECONDS
OLD = "interrupted_unconfirmed"


@pytest.fixture
def board(tmp_path, monkeypatch):
    if sys.platform != "darwin":
        pytest.skip("the guard exists on macOS only")
    with chat_board(tmp_path, monkeypatch) as opened:
        yield opened


def _enable(board):
    """The agent asks for wake from inside its chat."""
    values = {"opencode_session": CHAT, "opencode_pids": [4242]}
    reply = api_wake.dispatch(board.store, AGENT, board.agent.handle, "POST", "/wake/enable", values, wake_available=False)
    return api_wake.complete(board.store, reply, board.runtime.enqueue_handshake, chats=board.runtime.chats)


def _confirm(board, code):
    values = {"nonce": code, "opencode_session": CHAT}
    reply = api_wake.dispatch(board.store, AGENT, board.agent.handle, "POST", "/wake/confirm", values, wake_available=False)
    return api_wake.complete(board.store, reply, board.runtime.enqueue_handshake, chats=board.runtime.chats)["state"]


def _codes(board):
    return re.findall(r"w-[0-9a-f]{16}", " ".join(message["text"] for message in board.inside()["messages"]))


def _held_back(board):
    """The person pressed Stop and wrote again. The agent asks for wake in that turn, so the code cannot go out."""
    standin.update(board.program, long_turns=True)
    standin.start_turn(board.program, CHAT)
    standin.press_stop(board.program, CHAT)
    standin.start_turn(board.program, CHAT)
    reply = _enable(board)
    board.step()
    standin.end_turn(board.program, CHAT)
    return reply


def _everywhere(board):
    """What the four places say: the agent's own command, the Agents page, Needs you and the owner's command."""
    needs, row = _page(board)
    return {"wake show": wake_text("show", board.show()), "Agents page": repr(row), "Needs you": repr(needs), "board status": repr(_status(board))}


@pytest.mark.parametrize(("owes_work", "places"), [
    (False, ["wake show", "Agents page"]), (True, ["wake show", "Agents page", "Needs you", "board status"]),
])
def test_the_old_reason_ends_with_the_next_confirmation(board, owes_work, places):
    if owes_work:
        board.ask()
        board.clock.advance(3600)
    assert _held_back(board)["handshake"] == "queued" and _codes(board) == []
    words = cli_opencode.waits(OLD)
    assert [place for place, shown in _everywhere(board).items() if words in shown] == places

    board.clock.advance(60)
    assert _enable(board)["handshake"] is None
    board.step()
    assert _codes(board) == []

    board.clock.advance(LIMIT - 45)
    assert _enable(board)["handshake"] == "queued"
    accepted = _everywhere(board)
    board.step()
    code, = _codes(board)
    for place, shown in (*accepted.items(), *_everywhere(board).items()):
        assert OLD not in shown and "enable wake again" not in shown.lower(), place

    board.clock.advance(3)
    assert _confirm(board, code) == "verified"


def test_an_old_reason_that_comes_late_goes_when_the_next_code_is_sent(board):
    """The earlier look at the chat can end after the next confirmation was accepted."""
    _held_back(board)
    board.clock.advance(LIMIT)
    _enable(board)
    board.runtime.lane._remember(wake_lane.dispatch.BindingKey(AGENT, 0), OLD)
    board.step()
    assert len(_codes(board)) == 1 and board.runtime.hold_reason(AGENT, 0) is None


def test_the_next_code_that_is_held_back_shows_its_own_reason(board):
    _held_back(board)
    board.clock.advance(LIMIT)
    standin.revert(board.program, CHAT, commit=False)
    _enable(board)
    board.step()
    assert _codes(board) == [] and board.runtime.hold_reason(AGENT, 0) == "revert"
