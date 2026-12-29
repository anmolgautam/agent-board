"""A confirmation that did not reach its chat, and what the board says until the next one can go out."""

import re
import sys

import pytest

from agent_board import api_wake, cli_opencode, store_wake, store_wake_delivery, wake_lane
from agent_board.cli_pickup import wake_text
from chat_board import AGENT, CHAT, chat_board
import opencode_standin as standin
from test_health_opencode import _page, _status
from test_wake_chat_link import FIRST, LEAD, SECOND, studio  # noqa: F401

LIMIT = store_wake._AGENT_WINDOW_SECONDS
OLD = "interrupted_unconfirmed"
HELD = re.compile(r"No confirmation was sent, because the board limits how often it sends one\. "
                  r"An earlier confirmation no longer works\. Enable wake again in this chat from \d\d:\d\d on\.")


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


def test_enabling_again_too_soon_says_that_nothing_was_sent_and_when_to_try(board):
    _held_back(board)
    board.clock.advance(60)
    reply = _enable(board)
    assert (reply["state"], reply["handshake"], reply["next_confirmation_at"]) == ("approved", None, 1000 + LIMIT)
    assert HELD.search(wake_text("enable", reply))
    board.clock.advance(LIMIT - 60)
    reply = _enable(board)
    assert reply["handshake"] == "queued" and "next_confirmation_at" not in reply
    assert "No confirmation" not in wake_text("enable", reply)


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


def test_a_codex_chat_hears_about_the_limit_too(studio):  # noqa: F811
    studio.wake_on(FIRST)
    studio.clock.advance(60)
    reply = studio.call(FIRST, "enable", codex_thread="13131313-1313-4313-8313-131313131313")
    assert (reply["state"], reply["handshake"], reply["next_confirmation_at"]) == ("approved", None, 1_000 + LIMIT)
    assert HELD.search(wake_text("enable", reply))
    studio.clock.advance(LIMIT - 60)
    reply = studio.call(FIRST, "enable", codex_thread="13131313-1313-4313-8313-131313131313")
    assert reply["handshake"] == "queued" and "next_confirmation_at" not in reply


@pytest.mark.parametrize("by_owner", [False, True])
def test_an_approval_that_sends_nothing_says_so(studio, by_owner):  # noqa: F811
    studio.wake_on(FIRST)
    studio.call(LEAD, "disable", agent=FIRST)
    assert studio.ask(FIRST) == "pending"
    if by_owner:
        shown, _ = api_wake.owner_approve(studio.store, "owner", {"agent": FIRST})
        given = api_wake.owner_approve(studio.store, "owner", {"agent": FIRST, "request": shown["request"]})
        reply = api_wake.complete(studio.store, given, lambda _: True)
    else:
        reply = studio.call(LEAD, "approve", agent=FIRST)
    assert (reply["handshake"], reply["next_confirmation_at"]) == (None, 1_000 + LIMIT)
    assert re.fullmatch(rf"wake approved for {FIRST}\. No confirmation was sent, because the board limits how often it sends one\. "
                        rf"{FIRST} enables wake again in its chat from \d\d:\d\d on\.", wake_text("approve", reply))


def test_the_time_is_the_later_one_of_both_limits(studio):  # noqa: F811
    """The whole board sends ten confirmations in an hour. The oldest of the last ten has to leave that hour."""
    with studio.store._write():
        studio.db.executemany("INSERT INTO wake_attempts(stage,agent,at,state) VALUES ('H',?,?,?)", [
            (FIRST, 100.0, "sent"), *((SECOND, 200.0 + index, "sent") for index in range(9)), (LEAD, 209.0, "sent"),
            (LEAD, 900.0, "rate_limited"),
        ])
    with studio.store._read():
        assert store_wake.next_handshake_at(studio.db, FIRST, 1_000) == 200 + store_wake._BOARD_WINDOW_SECONDS
        assert store_wake.next_handshake_at(studio.db, SECOND, 400) == 200 + store_wake._BOARD_WINDOW_SECONDS
        assert store_wake.next_handshake_at(studio.db, FIRST, 5_000) is None


def test_the_time_that_is_named_is_the_first_one_that_works(studio):  # noqa: F811
    studio.wake_on(FIRST)
    studio.ask(FIRST)
    with studio.store._write():
        at = store_wake.next_handshake_at(studio.db, FIRST, 1_010)
        assert store_wake_delivery.prepare_handshake(studio.db, FIRST, at - 0.001) is None
        assert store_wake_delivery.prepare_handshake(studio.db, FIRST, at) is not None


@pytest.mark.parametrize(("at", "named"), [(1_300.0, 1_320), (1_320.0, 1_320), (1_320.5, 1_380)])
def test_the_minute_that_is_printed_has_begun_after_the_limit(at, named):
    """The clock shows whole minutes. A minute that is too early would send the agent into the limit again."""
    from agent_board.cli_pickup import _clock_time

    reply = {"agent": "sage", "state": "approved", "thread": None, "handshake": None, "next_confirmation_at": at}
    assert f"from {_clock_time(named)} on." in wake_text("enable", reply)
