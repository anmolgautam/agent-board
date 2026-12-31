"""What the board sends to an OpenCode chat, what it holds back, and what each side is told."""

import errno
import logging
import sys
import time

import pytest

from agent_board import cli_opencode, cli_pickup, reachability, store_repo, store_wake_dispatch as dispatch, store_wake_hold as holds, wake_lane
from agent_board.clock import FakeClock
from agent_board.pickup_scheduler import WakeScheduler
from agent_board.wake_opencode import OpenCode
from chat_board import AGENT, CHAT, StillThread, chat_board
import opencode_standin as standin

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
COUNT = "[Agent Board] 1 items waiting."
TEN_MINUTES = 600


@pytest.fixture
def board(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch) as opened:
        yield opened


def _state(board):
    return board.row("wake_dispatch")["state"]


def _said(board):
    """The state, the delivery and the reason as ``wake show`` gives them."""
    shown = board.show()
    return shown["wake"], shown["delivery_state"], shown.get("unavailable_reason")


# One notice for new work.

def test_an_idle_chat_is_woken_once_for_new_work(board):
    question = board.ask("the secret value 4711")
    board.step(1)
    assert board.sends() == 0
    board.step(2)
    message, = board.inside()["messages"]
    assert (message["text"], message["description"]) == (COUNT, "Agent Board")
    assert (board.inside()["turns"], board.charges(), [row["state"] for row in board.attempts()]) == (1, 1, ["sent"])
    assert board.attempts()[0]["native_item_id"] == message["id"]
    board.reads_pending()
    board.answer(question)
    board.run(2100)
    assert (board.sends(), board.charges(), board.told()) == (1, 1, [])


def test_new_work_waits_for_the_open_notice(board):
    board.ask()
    board.step(3)
    for _ in range(3):
        board.ask("more")
        board.step(5)
    assert (board.sends(), board.charges(), _state(board)) == (1, 1, "sent")


def test_reminders_have_new_ids_and_their_own_charges_and_then_stop(board):
    board.ask()
    board.run(4000)
    ids = [row["native_item_id"] for row in board.attempts()]
    assert len(ids) == len(set(ids)) == 4 == board.charges() == board.inside()["turns"]
    first, *later = [row["at"] for row in board.attempts()]
    assert [round((at - first) / 60) for at in later] == [2, 10, 30]
    assert board.show()["delivery_state"] in ("needs owner", "stalled")
    assert len(board.told()) == 1


def test_a_live_listener_keeps_the_lane_quiet(board, monkeypatch):
    lane = board.runtime.lane
    monkeypatch.setattr(lane, "_listener_live", lambda *_: True)
    monkeypatch.setattr(board.runtime._doorbells, "_listener_live", lambda *_: True)
    board.ask()
    board.run(60)
    assert (board.commands(), _state(board)) == (0, "queued")


# Holds. None of them makes an attempt or costs anything.

def _change_chat(board, chat=CHAT, **fields):
    with standin._locked(board.program.parent) as state:
        state["chats"][chat].update(fields)


_HELD = {
    "stopped": (lambda b: standin.update(b.program, service="stopped"), ("unavailable", "opencode_stopped")),
    "hanging": (lambda b: standin.update(b.program, slow=30), ("unavailable", "opencode_stopped")),
    "open to the network": (lambda b: standin.update(b.program, url="http://0.0.0.0:1"), ("unavailable", "opencode_not_local")),
    "wrong version": (lambda b: standin.update(b.program, service_version="3.0.0"), ("unavailable", "opencode_version")),
    "no program": (lambda b: b.program.chmod(0o600), ("unavailable", "opencode_missing")),
    "broken JSON": (lambda b: standin.update(b.program, urls=None), ("unavailable", "opencode_unclear")),
    "archived": (lambda b: _change_chat(b, time={"created": 1, "archived": 5}), ("unavailable", "opencode_archived")),
    "moved": (lambda b: _change_chat(b, location={"directory": "/"}), ("unavailable", "opencode_moved")),
    "interrupted": (lambda b: _change_chat(b, outcome="interrupted"), ("held", "interrupted")),
    "revert open": (lambda b: standin.revert(b.program, CHAT, commit=False), ("held", "revert")),
}


@pytest.mark.parametrize("case", _HELD)
def test_a_hold_costs_nothing_and_says_why(board, case):
    change, (wake, reason) = _HELD[case]
    change(board)
    board.ask()
    board.step(3)
    assert (board.sends(), board.charges(), board.attempts(), _state(board)) == (0, 0, [], "deferred")
    said = _said(board)
    assert (said[0], said[2]) == (wake, reason)
    assert reason in cli_opencode.WAITS


@pytest.mark.parametrize(("case", "undo", "after"), [
    ("stopped", lambda b: standin.update(b.program, service="running"), 60),
    ("hanging", lambda b: standin.update(b.program, slow=0), 60),
    ("no program", lambda b: b.program.chmod(0o700), 660),
    ("archived", lambda b: _change_chat(b, time={"created": 1}), 660),
    ("moved", lambda b: _change_chat(b, location={"directory": str(b.project)}), 660),
    ("interrupted", lambda b: _change_chat(b, outcome="succeeded"), 60),
    ("revert open", lambda b: _change_chat(b, revert=None), 660),
])
def test_the_work_goes_out_once_when_the_reason_ends(board, case, undo, after):
    _HELD[case][0](board)
    board.ask()
    board.step(3)
    undo(board)
    board.run(after)
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (1, 1, 1)
    assert _said(board)[0] == "verified"


def test_a_stopped_opencode_is_asked_once_in_thirty_seconds_and_only_while_work_waits(board):
    standin.update(board.program, service="stopped")
    board.run(300)
    assert board.commands() == 0
    question = board.ask()
    board.step(3)
    before = board.commands()
    board.run(300)
    statuses = [call["arguments"] for call in standin.calls(board.program)][before:]
    assert 9 <= len(statuses) <= 10
    assert all(arguments == ["service", "status"] for arguments in statuses)
    board.reads_pending()
    board.answer(question)
    before = board.commands()
    board.run(300)
    assert board.commands() == before


def test_a_stopped_opencode_is_asked_once_for_all_chats(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch, agents=3) as board:
        standin.update(board.program, service="stopped")
        for name in board.agents:
            board.ask(agent=name)
        board.step(3)
        assert [call["arguments"] for call in standin.calls(board.program)][1:] == [["service", "status"]]
        assert [board.show(name)["unavailable_reason"] for name in board.agents] == ["opencode_stopped"] * 3
        standin.update(board.program, service="running")
        board.run(100)
        assert [board.charges(name) for name in board.agents] == [1, 1, 1]


@pytest.mark.parametrize(("case", "words"), [
    ("stopped", "wake unavailable (opencode_stopped) "), ("interrupted", "wake held (interrupted) "), ("revert open", "wake held (revert) "),
    ("archived", "wake unavailable (opencode_archived) "),
])
def test_wake_show_says_what_ends_a_hold(board, case, words):
    _HELD[case][0](board)
    board.ask()
    board.step(3)
    text, status = cli_pickup._wake_format("show", board.show())
    assert status == 0 and f"{AGENT} {words}" in text and "deferred (waiting for the chat)" in text
    assert f"| {cli_opencode.WAITS[_HELD[case][1][1]]} |" in text


def test_wake_show_asks_nobody_to_write_in_a_chat_that_runs_again(board):
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    board.ask()
    board.step(3)
    text, status = cli_pickup._wake_format("show", board.show())
    assert status == 0 and f"{AGENT} wake verified " in text and "deferred (waiting for the chat)" in text
    assert "| The chat runs again. The wake goes out when this turn ends. |" in text and "Write in it" not in text
    # A second Stop ends that turn, so the chat waits for the person once more.
    standin.press_stop(board.program, CHAT)
    board.run(40)
    text, _ = cli_pickup._wake_format("show", board.show())
    assert f"{AGENT} wake held (interrupted) " in text and "Write in it" in text


def test_an_agent_that_resumes_while_its_chat_runs_again_hears_that_its_wake_is_on(board):
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    board.ask()
    board.step(3)
    assert reachability.note("opencode", AGENT, wake=board.show()) == reachability._ON


def test_the_coordinator_hears_only_of_a_chat_that_waits_for_a_person(board):
    _change_chat(board, outcome="interrupted")
    question = board.ask()
    board.run(300)
    standin.start_turn(board.program, CHAT)
    board.calls_board()
    board.run(3600)
    assert (_said(board)[2], board.told()) == ("interrupted_running", [])
    # The ten minutes begin with the second Stop.
    standin.press_stop(board.program, CHAT)
    board.run(600)
    assert (_said(board)[2], board.told()) == ("interrupted", [])
    board.run(60)
    told, = board.told()
    assert "waits until somebody writes" in told and question.id in told


@pytest.mark.parametrize("operation", standin._LISTS)
def test_a_chat_that_waits_for_its_person_is_a_hold_until_it_goes_on(board, operation):
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    standin.ask_person(board.program, CHAT, operation)
    question = board.ask()
    board.step(3)
    assert _said(board)[::2] == ("held", "interrupted_asks")
    assert cli_opencode.WAITS["interrupted_asks"] in cli_pickup.wake_text("show", board.show())
    board.run(660)
    told, = board.told()
    assert "waits for an answer or a permission in OpenCode" in told and question.id in told
    standin.ask_person(board.program, CHAT, None)
    board.run(40)
    assert _said(board)[::2] == ("verified", "interrupted_running") and board.sends() == 0
    standin.end_turn(board.program, CHAT)
    board.run(40)
    assert (board.sends(), board.charges()) == (1, 1)


def test_wake_show_names_a_lost_notice(board):
    board.ask()
    board.step(3)
    standin.revert(board.program, CHAT, commit=True)
    board.run(200)
    text, _ = cli_pickup._wake_format("show", board.show())
    assert "| delivery unknown |" in text and f"| {cli_opencode.WAITS['notice_unknown']} |" in text


def test_other_holds_are_looked_at_after_ten_minutes_or_when_the_agent_is_active(board):
    _HELD["archived"][0](board)
    board.ask()
    board.step(3)
    before = board.commands()
    board.run(500)
    assert board.commands() == before
    board.run(160)
    assert board.commands() == before + 3
    board.calls_board()
    board.run(60)
    assert board.commands() == before + 6


# An interrupted chat.

def test_nothing_enters_an_interrupted_chat_until_somebody_writes_in_it(board):
    standin.update(board.program, long_turns=True)
    board.ask()
    board.step(3)
    standin.press_stop(board.program, CHAT)
    board.run(300)
    board.ask("new work")
    board.run(3600)
    # Asking the board from another window of the same agent does not count as writing in the chat.
    board.calls_board()
    board.run(120)
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (1, 1, 1)
    assert _said(board)[::2] == ("held", "interrupted")
    assert len(board.told()) == 1
    # The person writes again. While that turn runs, the old outcome still stands.
    standin.start_turn(board.program, CHAT)
    board.run(660)
    assert board.sends() == 1
    standin.update(board.program, long_turns=False)
    standin.end_turn(board.program, CHAT)
    board.run(60)
    assert (board.sends(), board.charges()) == (2, 2)


@pytest.mark.parametrize("shows_busy", [False, True], ids=["as 2.1.4 answers", "with time.busy"])
def test_the_wake_goes_out_soon_after_the_turn_that_follows_a_stop(board, shows_busy):
    standin.update(board.program, shows_busy=shows_busy)
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    board.ask()
    board.run(300)
    assert board.sends() == 0
    standin.end_turn(board.program, CHAT)
    board.run(60)
    assert board.sends() == 1


def _looks(board, seconds, every=30):
    """Let time pass, and return after how many seconds the chat was looked at."""
    found = []
    for passed in range(every, int(seconds) + every, every):
        before = board.commands()
        board.run(every, every=every)
        if board.commands() > before:
            found.append(passed)
    return found


SOON = [30, 90, 210, 330, 450, 570]


@pytest.mark.parametrize("active", [None, "{"], ids=["at rest", "without an answer"])
def test_after_a_stop_the_pauses_between_looks_grow_to_two_minutes(board, active):
    _change_chat(board, outcome="interrupted")
    standin.update(board.program, active=active)
    board.ask()
    board.step(3)
    assert _looks(board, 570) == SOON
    # After ten minutes there is one more look, to tell the coordinator.
    board.run(1800, every=30)
    assert len(_looks(board, 1200)) == 10


def test_after_a_day_at_rest_a_stopped_chat_is_looked_at_every_ten_minutes(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.clock.advance(86_400)
    board.run(60, every=30)
    assert _looks(board, 3600) == [600, 1200, 1800, 2400, 3000, 3600]
    # A turn and another Stop start the pauses anew.
    standin.start_turn(board.program, CHAT)
    board.calls_board()
    board.run(30, every=30)
    assert _said(board)[2] == "interrupted_running"
    standin.press_stop(board.program, CHAT)
    board.run(30, every=30)
    assert _looks(board, 330) == [30, 90, 210, 330]


def test_a_closed_opencode_does_not_make_a_rested_chat_new_again(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.clock.advance(86_400)
    standin.update(board.program, service="stopped")
    board.run(60, every=30)
    assert _said(board)[2] == "opencode_stopped"
    standin.update(board.program, service="running")
    board.run(60, every=30)
    assert _said(board)[2] == "interrupted"
    assert _looks(board, 540) == []


def test_a_clock_set_back_begins_the_pauses_of_a_stopped_chat_again(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.run(1200, every=30)
    board.clock.timestamp -= 3600
    board.run(30, every=30)
    assert _looks(board, 210) == [30, 90, 210]


def test_a_restarted_board_begins_the_pauses_again(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.run(1200, every=30)
    board.restart()
    board.run(30, every=30)
    assert _looks(board, 210) == [30, 90, 210]


@pytest.mark.parametrize("wrote_after", [20, 100, 1000, 5000])
def test_the_wake_goes_out_within_two_minutes_after_a_short_turn(board, wrote_after):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.run(wrote_after)
    standin.start_turn(board.program, CHAT)
    standin.end_turn(board.program, CHAT)
    waited = 0
    while not board.sends():
        board.run(10)
        waited += 10
    assert waited <= 130 and board.charges() == 1


def test_thirty_stopped_chats_cost_little_and_let_new_work_pass(tmp_path, monkeypatch, caplog):
    with chat_board(tmp_path, monkeypatch, agents=31) as board:
        *stopped, fresh = board.agents
        for name in stopped:
            _change_chat(board, chat=board.chats[name], outcome="interrupted")
            board.ask(agent=name)
        board.step(3)
        board.run(1200, every=30)
        caplog.set_level(logging.INFO)
        before = board.commands()
        board.run(120, every=30)
        # One look with four commands for each chat in two minutes, and no new line in the log.
        assert board.commands() - before == 30 * 4
        assert "wake_hold" not in caplog.text
        # All thirty are due again when new work comes for another chat.
        lane = board.runtime.lane
        board.clock.advance(120)
        lane._maintain()
        assert len(lane._due) == 30
        board.ask(agent=fresh)
        board.clock.advance(3)
        for key in board.runtime._doorbells._scan():
            board.runtime._doorbells.deliver(key)
        before = board.commands()
        served = []
        serve = lane._serve
        monkeypatch.setattr(lane, "_serve", lambda key, *args, **options: served.append(key.agent) or serve(key, *args, **options))
        while lane._has_work():
            lane.round()
        assert fresh in served[:2] and board.sends() == 1
        assert sorted(served) == sorted(board.agents)


def test_a_notice_waiting_in_an_interrupted_chat_stays_there(board):
    standin.start_turn(board.program, CHAT)
    board.ask()
    board.step(3)
    assert len(board.inside()["inbox"]) == 1
    standin.press_stop(board.program, CHAT)
    board.ask("new work")
    board.run(2400)
    assert (board.sends(), board.charges(), board.inside()["turns"], len(board.inside()["inbox"])) == (1, 1, 0, 1)


def test_a_git_command_that_cannot_start_does_not_say_that_the_chat_moved(board, monkeypatch):
    def fails(*_, **__):
        raise OSError(errno.EMFILE, "no file")

    with monkeypatch.context() as patch:
        patch.setattr(store_repo.subprocess, "run", fails)
        board.ask()
        board.step(3)
    assert _said(board)[::2] == ("unavailable", "opencode_unclear")
    assert (board.sends(), board.charges()) == (0, 0)
    board.run(60)
    assert (_said(board)[0], board.sends(), board.charges()) == ("verified", 1, 1)


def test_a_damaged_project_does_not_say_that_the_chat_moved(board):
    config = board.project / ".git" / "config"
    sound = config.read_text()
    config.write_text(f"{sound}[broken\n")
    board.ask()
    board.run(1300)
    text, _ = cli_pickup._wake_format("show", board.show())
    assert _said(board)[2] == "opencode_unclear" and "another project" not in text and "project folder" in text
    assert (board.sends(), board.charges()) == (0, 0)
    config.write_text(sound)
    waited = 0
    while not board.sends():
        board.run(10)
        waited += 10
    assert waited <= 600 and (_said(board)[0], board.charges()) == ("verified", 1)
    # Later there are only the usual reminders.
    board.run(660)
    assert [round((row["at"] - board.attempts()[0]["at"]) / 60) for row in board.attempts()] == [0, 2, 10]


# A busy chat.

def test_a_busy_chat_gets_one_notice_and_new_work_no_second_one(board):
    standin.start_turn(board.program, CHAT)
    first = board.ask()
    board.step(3)
    second = board.ask("more")
    board.run(1500)
    assert (board.sends(), board.charges(), len(board.inside()["inbox"])) == (1, 1, 1)
    assert _said(board) == ("verified", "awaiting pickup", None)
    standin.end_turn(board.program, CHAT)
    assert (board.inside()["turns"], board.inside()["inbox"]) == (1, [])
    board.reads_pending()
    board.answer(first)
    board.answer(second)
    board.run(2400)
    assert (board.sends(), board.charges()) == (1, 1)


def test_work_read_while_the_notice_still_waits_does_not_bring_a_second_notice(board):
    standin.start_turn(board.program, CHAT)
    board.ask()
    board.step(3)
    board.reads_pending()
    board.ask("new work")
    board.run(300)
    assert (board.sends(), len(board.inside()["inbox"])) == (1, 1)


# A notice that cannot be found.

def test_a_reverted_notice_is_not_sent_again(board):
    board.ask()
    board.step(3)
    standin.revert(board.program, CHAT, commit=True)
    board.run(3600)
    board.ask("new work")
    board.run(120)
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (1, 1, 1)
    assert _said(board) == ("verified", "delivery unknown", "notice_unknown")
    assert len(board.told()) == 1


def test_an_unknown_notice_stops_mattering_when_the_agent_calls_the_board(board):
    board.ask()
    board.step(3)
    standin.revert(board.program, CHAT, commit=True)
    board.run(200)
    assert _said(board)[1] == "delivery unknown"
    board.calls_board()
    board.run(60)
    assert (board.sends(), board.charges()) == (2, 2)


def test_an_unknown_notice_ends_with_a_new_binding(board):
    question = board.ask()
    board.step(3)
    standin.revert(board.program, CHAT, commit=True)
    board.run(200)
    board.bind()
    key = board.key
    with board.store._write() as now:
        assert dispatch.offer_pending(board.store._db, key, now, lambda *_, **__: int(question.id[2:]))
    board.step(3)
    assert board.sends() == 2


def test_a_notice_in_transit_is_found_at_the_second_look(board):
    # Measured: for about a tenth of a second an accepted notice is neither queued nor delivered.
    standin.update(board.program, in_transit=True, lost_answer="")
    board.ask()
    board.step(3)
    assert board.attempts()[0]["state"] == "uncertain"
    board.run(40)
    assert _said(board)[1] == "delivery unknown"
    with standin._locked(board.program.parent) as state:
        state.update(in_transit=False, lost_answer=None)
        state["inside"][CHAT]["messages"].append({"id": board.attempts()[0]["native_item_id"], "text": COUNT})
    board.run(60)
    assert (board.attempts()[0]["state"], board.sends(), _state(board)) == ("sent", 1, "sent")


# How a send settles.

def test_a_lost_answer_is_looked_up_and_charged_once(board):
    standin.update(board.program, lost_answer="{")
    board.ask()
    board.step(3)
    assert (board.attempts()[0]["state"], board.charges(), _said(board)[1]) == ("uncertain", 1, "delivery uncertain")
    standin.update(board.program, lost_answer=None)
    board.run(60)
    assert ([row["state"] for row in board.attempts()], board.charges(), board.inside()["turns"]) == (["sent"], 1, 1)


def test_new_work_after_a_lost_answer_waits_for_the_look(board):
    standin.update(board.program, lost_answer="{")
    board.ask()
    board.step(3)
    board.ask("new work")
    standin.update(board.program, lost_answer=None)
    board.run(100)
    assert (board.sends(), board.charges(), board.attempts()[0]["state"]) == (1, 1, "sent")


def test_a_certain_refusal_gives_the_charge_back(board, monkeypatch):
    monkeypatch.setattr(OpenCode, "send", lambda *_: "refused")
    board.ask()
    board.step(3)
    assert (board.attempts()[0]["state"], board.charges()) == ("failed", 0)
    monkeypatch.undo()
    monkeypatch.setattr(wake_lane, "Thread", type(board.runtime.lane._thread))
    board.run(30)
    assert (board.sends(), board.charges()) == (1, 1)


@pytest.mark.parametrize("service", ["stopped", "hanging"])
def test_opencode_goes_away_between_the_look_and_the_send(board, service):
    standin.update(board.program, service_at={"session.synthetic": service}, pid=1)
    question = board.ask()
    board.step(3)
    assert (board.attempts()[0]["state"], board.charges(), board.inside()["turns"]) == ("uncertain", 1, 0)
    standin.update(board.program, service_at={}, service="stopped")
    board.run(100)
    standin.update(board.program, service="running")
    board.run(100)
    # It never arrived, but the board cannot know that. The work is still there.
    assert _said(board)[1] == "delivery unknown"
    board.reads_pending()
    board.answer(question)
    board.run(60)
    assert _state(board) == "idle"


# The chat is gone, or the binding is.

def test_a_deleted_chat_ends_the_binding(board):
    board.ask()
    standin.update(board.program, chats={})
    board.step(3)
    assert (board.row("wake_targets")["state"], _state(board), board.charges()) == ("stale", "expired", 0)
    shown = board.show()
    assert (shown["binding_state"], shown["unavailable_reason"]) == ("expired", "opencode_gone")
    before = board.commands()
    board.ask("more")
    board.run(300)
    assert board.commands() == before


def test_a_newer_binding_survives_the_end_of_the_old_chat(board, monkeypatch):
    look = OpenCode.look

    def rebound(host, *arguments, **options):
        try:
            return look(host, *arguments, **options)
        finally:
            board.bind()

    monkeypatch.setattr(OpenCode, "look", rebound)
    board.ask()
    standin.update(board.program, chats={})
    board.step(3)
    assert (board.row("wake_targets")["state"], board.key.generation) == ("verified", 2)


@pytest.mark.parametrize("change", ["disable", "bind", "handle"])
def test_nothing_is_sent_when_the_binding_changes_during_the_look(board, monkeypatch, change):
    look = OpenCode.look

    def changed(host, *arguments, **options):
        found = look(host, *arguments, **options)
        with board.store._write() as now:
            if change == "disable":
                board.store._db.execute("UPDATE wake_targets SET state='off' WHERE agent=?", (AGENT,))
            elif change == "handle":
                board.store._db.execute("UPDATE sessions SET ended_at=? WHERE name=?", (now, AGENT))
        if change == "bind":
            board.bind()
        return found

    monkeypatch.setattr(OpenCode, "look", changed)
    board.ask()
    board.step(3)
    assert (board.sends(), board.charges()) == (0, 0)


# The notice id.

def test_the_id_and_the_charge_are_stored_before_the_send(board, monkeypatch):
    seen = []
    send = OpenCode.send

    def watched(host, chat, notice, text):
        with board.store._read():
            row = board.store._db.execute(
                """SELECT a.native_item_id,g.emitting_at,c.at FROM wake_dispatch_attempts a JOIN wake_grants g ON g.attempt_id=a.id
                   JOIN wake_budget_charges c ON c.dispatch_attempt_id=a.id""").fetchone()
        seen.append((row[0] == notice, row[1] is not None, row[2] is not None))
        return send(host, chat, notice, text)

    monkeypatch.setattr(OpenCode, "send", watched)
    board.ask()
    board.step(3)
    assert seen == [(True, True, True)]


# After a restart.

def test_a_restart_keeps_holds_without_a_stored_reason(board):
    standin.update(board.program, service="stopped")
    board.ask()
    board.step(3)
    board.restart()
    assert "deferred" in _said(board)[1]
    board.run(40)
    assert _said(board)[2] == "opencode_stopped"
    standin.update(board.program, service="running")
    board.run(60)
    assert board.sends() == 1


@pytest.mark.parametrize(("case", "fields", "words"), [
    ("interrupted", {"outcome": "interrupted"}, "was interrupted"), ("revert open", {"revert": {"messageID": "msg_x"}}, "a revert is open"),
])
def test_a_long_hold_is_told_once_even_across_a_restart(board, case, fields, words):
    _change_chat(board, **fields)
    question = board.ask()
    board.run(590)
    assert board.told() == []
    board.run(60)
    told, = board.told()
    assert words in told and question.id in told and CHAT not in told
    board.ask("new work")
    board.run(1300)
    board.restart()
    board.run(1300)
    assert len(board.told()) == 1


def test_a_hold_that_ends_soon_is_not_told(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    _change_chat(board, outcome="succeeded")
    board.calls_board()
    board.run(700)
    assert board.sends() >= 1
    assert not any("on hold" in text for text in board.told())


def test_a_hold_that_is_looked_at_all_the_time_is_told_once(board):
    # The person's next turn waits for them, so every pass looks again and finds the same.
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    standin.ask_person(board.program, CHAT, "session.form.list")
    question = board.ask()
    board.step(3)
    board.run(570, every=30)
    assert board.told() == []
    board.run(120, every=30)
    assert (board.sends(), len(board.told())) == (0, 1) and question.id in board.told()[0]
    board.run(1800, every=30)
    board.restart()
    board.run(1800, every=30)
    assert (board.sends(), len(board.told())) == (0, 1)


def test_a_look_in_between_does_not_delay_the_notice(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.run(500)
    looked = board.commands()
    board.calls_board()
    board.run(40)
    assert board.commands() > looked and board.told() == []
    board.run(120)
    assert len(board.told()) == 1


def test_a_hold_that_ends_in_its_tenth_minute_is_not_told(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.step(3)
    board.run(590)
    _change_chat(board, outcome="succeeded")
    board.run(60)
    assert (board.sends(), board.told()) == (1, [])


def test_a_later_hold_has_its_own_ten_minutes_and_its_own_notice(board):
    _change_chat(board, outcome="interrupted")
    first = board.ask()
    board.run(660)
    assert len(board.told()) == 1
    # The work is done elsewhere, so nothing looks at the chat until there is new work.
    board.reads_pending()
    board.answer(first)
    board.run(300)
    second = board.ask("later work")
    board.run(590)
    assert len(board.told()) == 1
    board.run(60)
    assert len(board.told()) == 2 and second.id in board.told()[1]


def test_a_hold_counts_on_while_opencode_is_closed(board):
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.run(500)
    standin.update(board.program, service="stopped")
    board.calls_board()
    board.run(300)
    assert (_said(board)[2], board.told()) == ("opencode_stopped", [])
    standin.update(board.program, service="running")
    board.run(60)
    assert len(board.told()) == 1


def test_a_notice_without_a_recipient_is_tried_again(board, monkeypatch):
    asked = []
    monkeypatch.setattr(holds, "coordinator_for", lambda *_: asked.append(board.clock.now()))
    _change_chat(board, outcome="interrupted")
    standin.start_turn(board.program, CHAT)
    standin.ask_person(board.program, CHAT, "session.form.list")
    board.ask()
    board.run(3000, every=30)
    # Every ten minutes, although the chat is looked at every thirty seconds.
    assert board.told() == [] and len(asked) == 4
    monkeypatch.undo()
    monkeypatch.setattr(wake_lane, "Thread", StillThread)
    board.run(1500, every=30)
    assert len(board.told()) == 1


def test_a_notice_without_a_recipient_is_given_up_in_the_end(board, monkeypatch):
    asked = []
    monkeypatch.setattr(wake_lane, "_TELL_TRIES", 3)
    monkeypatch.setattr(holds, "coordinator_for", lambda *_: asked.append(1))
    _change_chat(board, outcome="interrupted")
    board.ask()
    board.run(7200, every=30)
    assert len(asked) == 3


# The computer's clock is set back.

@pytest.mark.parametrize(("case", "undo"), [
    ("stopped", lambda b: standin.update(b.program, service="running")), ("archived", lambda b: _change_chat(b, time={"created": 1})),
])
def test_a_clock_set_back_does_not_prolong_a_hold(board, case, undo):
    _HELD[case][0](board)
    board.ask()
    board.step(3)
    board.clock.timestamp -= 700
    undo(board)
    board.run(90)
    assert board.sends() == 1


def test_a_clock_set_back_does_not_prolong_a_rest(board):
    standin.update(board.program, lost_answer="{")
    board.ask()
    board.step(3)
    assert board.attempts()[0]["state"] == "uncertain"
    standin.update(board.program, lost_answer=None)
    board.clock.timestamp -= 700
    board.run(90)
    assert board.attempts()[0]["state"] == "sent"


def test_a_clock_set_back_does_not_stop_the_scheduler():
    clock, offered = FakeClock(1000), []
    key = dispatch.BindingKey(AGENT, 1)
    scheduler = WakeScheduler(lambda: [key], lambda _: offered.append(1) or False, clock=clock.now)
    assert scheduler._pool.start()
    try:
        for expected in (1, 2):
            scheduler.tick()
            until = time.monotonic() + 10
            while len(offered) < expected or key in scheduler._ready:
                assert time.monotonic() < until
                time.sleep(0.01)
            clock.timestamp -= 700
    finally:
        assert scheduler._pool.stop()


# A gap that stays open.

@pytest.mark.parametrize("was_busy", [False, True])
def test_a_stop_between_the_look_and_the_send_lets_one_notice_through(board, monkeypatch, was_busy):
    standin.update(board.program, long_turns=True)
    if was_busy:
        standin.start_turn(board.program, CHAT)
    look, pressed = OpenCode.look, []

    def stopped_after(host, *arguments, **options):
        found = look(host, *arguments, **options)
        if not pressed:
            pressed.append(1)
            if was_busy:
                standin.press_stop(board.program, CHAT)
        return found

    monkeypatch.setattr(OpenCode, "look", stopped_after)
    board.ask()
    board.step(3)
    # The notice starts one turn in the stopped chat, with one charge.
    assert (board.sends(), board.charges(), board.inside()["turns"], board.inside()["busy"]) == (1, 1, 1, True)
    # A second Stop, now in the woken turn, is seen. Nothing more comes.
    standin.press_stop(board.program, CHAT)
    board.ask("new work")
    board.run(3600)
    assert (board.sends(), board.charges(), board.inside()["turns"]) == (1, 1, 1)
    assert _said(board)[::2] == ("held", "interrupted")


def test_logs_name_no_chat_notice_or_text(board, caplog):
    caplog.set_level(logging.DEBUG)
    board.ask()
    board.step(3)
    standin.press_stop(board.program, CHAT)
    board.run(200)
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "wake_hold agent=opener" in logged and "reason=interrupted" in logged
    for private in (CHAT, board.attempts()[0]["native_item_id"], "Fix the login page", str(board.project), COUNT):
        assert private not in logged
