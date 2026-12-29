"""The whole path with a real board, real commands and the stand-in, and the check that a person runs later."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import fcntl
import json
import logging
import re
import sqlite3
import subprocess
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace

import pytest

from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.wake_opencode import OpenCode
from conftest import BUILDER, COORDINATOR, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401
import opencode_acceptance as acceptance
import opencode_standin as standin
from test_wake_opencode_binding import CHAT, NAME, OTHER_CHAT, TITLE, _join, _sql

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")
SECOND = "second"


class RunningClock(FakeClock):
    """The fixture's clock, made to run. Its users keep the bound ``now`` that they were given."""

    @property
    def timestamp(self) -> float:
        return 100 + self.ahead + time.monotonic() - self.started

    @classmethod
    def start(cls, clock: FakeClock) -> None:
        clock.__dict__.update(ahead=0.0, started=time.monotonic())
        clock.__class__ = cls


class Room:
    """A running board whose clock runs, with two OpenCode chats and a stand-in for the model in each."""

    def __init__(self, board, folder) -> None:
        self.board = board
        RunningClock.start(board.clock)
        project = folder / "repository"
        self.program = standin.install(folder / "host", chats={CHAT: standin.chat(project), OTHER_CHAT: standin.chat(project)}, pid=4242)
        path_file = Paths().opencode_path_file
        path_file.parent.mkdir(parents=True, exist_ok=True)
        path_file.write_text(f"{self.program}\n")
        path_file.chmod(0o600)
        _sql(board, "INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", CHANNEL)
        for name, chat in ((NAME, CHAT), (SECOND, OTHER_CHAT)):
            Paths().save_session(_join(board, name, opencode_chat=chat))
        self.task = board.create()["task_id"]
        self._over = Event()
        self.failed: list[str] = []
        self.log = folder / "runs.txt"
        self._turns = [Thread(target=self._model, args=chat) for chat in ((NAME, CHAT), (SECOND, OTHER_CHAT))]
        for turn in self._turns:
            turn.start()

    def close(self) -> None:
        self._over.set()
        for turn in self._turns:
            turn.join(timeout=60)

    def sleep(self, seconds: float) -> None:
        """Let a long wait pass quickly. The board's rounds still run in real time."""
        while seconds > 0:
            step = min(seconds, 30.0)
            self.board.clock.ahead += step
            seconds -= step
            time.sleep(0.15 if step < 30 else 0.1)

    def selector(self, name: str) -> str:
        return self.board.tokens[name].split(".", 1)[0]

    def command(self, name: str, *arguments: str) -> dict[str, object]:
        ran = subprocess.run(
            [sys.executable, "-m", "agent_board.cli", "--as", self.selector(name), *arguments, "--json"],
            capture_output=True, text=True, timeout=30, check=False)
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout)

    def _model(self, name: str, chat: str) -> None:
        """Do in every new turn what the skill tells a woken chat: read, pick up, and answer from the board."""
        done = 0
        while not self._over.wait(0.05):
            turns = standin.inside(self.program, chat)["turns"]
            if turns == done:
                continue
            done = turns
            if "wake confirm" in standin.inside(self.program, chat)["messages"][-1]["text"]:
                continue
            try:
                self._work(name)
            except AssertionError as error:
                print(f"The stand-in for the model failed: {error}")
                self.failed.append(str(error))

    def _work(self, name: str) -> None:
        for entry in self.command(name, "pending")["entries"]:
            if entry["type"] == "question.answer":
                self.command(name, "ack", entry["id"])
        for number, event in _sql(self.board, "SELECT id,ask_event_id FROM questions WHERE target=? AND answer_event_id IS NULL", name):
            asked = json.dumps(self.command(name, "show", f"e-{event}"))
            self.command(name, "pickup", f"e-{event}")
            word = next(iter(re.findall(r"(?:value: |word )([0-9a-f]{12}(?:-back)?)", asked)), "later")
            self.command(name, "answer", f"Q-{number}", word)
            if "Then ask" in asked:
                self.command(name, "ask", self.task, SECOND, f"Please ask {name} for the word {word}-back")
            if name == SECOND:
                self.command(name, "ask", self.task, NAME, f"The word {word} please")

    def enable(self, name: str, chat: str) -> dict[str, object]:
        reply = self.board.ok("POST", "/wake/enable", as_agent=name, body={"opencode_session": chat, "opencode_pids": [11, 4242]})
        owner = {"headers": {"Authorization": f"Owner {self.board.tokens[OWNER]}"}, "unix": True}
        shown = self.board.ok("POST", "/owner/wake/approve", body={"agent": name}, **owner)
        assert reply["state"] == "pending" and shown["title"] == TITLE
        self.board.ok("POST", "/owner/wake/approve", body={"agent": name, "request": shown["request"]}, **owner)
        assert acceptance._until(self.setup(), lambda: bool(standin.inside(self.program, chat)["messages"]), 30)
        # The chat runs the command that the confirmation names.
        said = standin.inside(self.program, chat)["messages"][-1]["text"]
        start = f"Agent Board: to confirm wake for this window run: board --as {self.selector(name)} wake confirm "
        assert said.startswith(start)
        return self.board.ok("POST", "/wake/confirm", as_agent=name, body={"nonce": said.removeprefix(start), "opencode_session": chat})

    def commands(self) -> acceptance.Commands:
        """The same record by board commands alone. The asker here is the lead, who may see it."""
        return acceptance.Commands([sys.executable, "-m", "agent_board.cli"], self.selector(COORDINATOR), NAME)

    def setup(self, **changes: object) -> acceptance.Setup:
        host = OpenCode(Paths().opencode_path_file, self.board.database.parent)
        return acceptance.Setup(
            **{"board": [sys.executable, "-m", "agent_board.cli"], "asker": self.selector(COORDINATOR), "task": self.task, "target": NAME,
               "records": acceptance.Database(self.board.database, NAME), "host": host, "chat": CHAT, "silent": OTHER_CHAT, "relay": SECOND, "patience": 600,
               "series": acceptance.Series(self.log),
               "now": self.board.clock.now, "sleep": self.sleep, **changes})


@pytest.fixture
def room(http_board, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    opened = Room(http_board, tmp_path)
    try:
        yield opened
        assert opened.failed == []
        chats = standin.everything(opened.program)
        assert not any(chat["repeats"] for chat in chats.values())
        assert not any((opened.program.parent / name).exists() for name in ("started", "killed"))
    finally:
        opened.close()


def _pass(report: acceptance.Report) -> None:
    assert report.passed, [text for passed, text in report.lines if not passed]


def test_one_question_wakes_the_idle_chat_once_and_nothing_follows(room):
    assert room.enable(NAME, CHAT)["state"] == "verified"
    report = acceptance.wake(room.setup(), "wake")
    _pass(report)
    assert len(report.lines) == 16
    # What the script concludes is also what the stand-in counted: the confirmation and one notice.
    assert (standin.inside(room.program, CHAT)["turns"], standin.inside(room.program, OTHER_CHAT)["turns"]) == (2, 0)


def test_board_commands_alone_come_to_the_same_result(room):
    room.enable(NAME, CHAT)
    report = acceptance.wake(room.setup(records=room.commands()), "wake")
    _pass(report)
    assert (len(report.lines), len(report.lost)) == (15, 5)


def test_board_commands_alone_see_a_second_submission_and_a_changed_window(room, monkeypatch):
    room.enable(NAME, CHAT)
    records = room.commands()
    before = records.binding(CHAT, 0).mark
    # The model never reads its work, so the reminders follow.
    monkeypatch.setattr(room, "_work", lambda _name: None)
    report = acceptance.wake(room.setup(records=records, patience=30, tail=300), "wake")
    failed = " ".join(text for passed, text in report.lines if not passed)
    assert "submissions ['sent', 'sent']" in failed and "pickups" in failed
    room.command(NAME, "wake", "disable")
    after = records.binding(CHAT, 0)
    assert after.mark != before and after.is_off and not after.is_bound


def test_work_that_was_open_before_wake_was_enabled_wakes_the_chat_once(room):
    asked = room.command(COORDINATOR, "ask", room.task, NAME, "An old question from before.")
    room.sleep(3600)
    assert _sql(room.board, "SELECT count(*) FROM wake_dispatch_attempts") == [(0,)]
    events = _sql(room.board, "SELECT count(*) FROM events WHERE type='question.ask'")
    room.enable(NAME, CHAT)
    setup = room.setup()
    assert acceptance._until(setup, lambda: _sql(room.board, "SELECT count(*) FROM questions WHERE answer_event_id IS NULL") == [(0,)], 60)
    setup.sleep(2100)
    # Nobody asked again, and the one wake was for the old question.
    assert _sql(room.board, "SELECT count(*) FROM events WHERE type='question.ask'") == events
    assert _sql(room.board, "SELECT state,event_id FROM wake_dispatch_attempts") == [("sent", int(str(asked["id"]).removeprefix("e-")))]
    assert standin.inside(room.program, CHAT)["turns"] == 2


def test_a_busy_chat_is_woken_after_its_own_turn(room):
    room.enable(NAME, CHAT)
    standin.start_turn(room.program, CHAT)
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(acceptance.wake, room.setup(), "busy")
        assert acceptance._until(room.setup(), lambda: bool(standin.inside(room.program, CHAT)["inbox"]), 600)
        standin.end_turn(room.program, CHAT)
        _pass(running.result(timeout=120))


def test_a_round_between_two_agents_wakes_the_chat_twice(room):
    room.enable(NAME, CHAT)
    room.enable(SECOND, OTHER_CHAT)
    # The other agent of the round has a chat of its own here, so a third one is the silent chat.
    third = "ses_thirdchat00000Cde56"
    with standin._locked(room.program.parent) as state:
        state["chats"][third] = standin.chat(room.board.repo)
    _pass(acceptance.wake(room.setup(silent=third), "round"))


@pytest.mark.parametrize("case", ["interrupted", "stopped", "disabled"])
def test_nothing_enters_the_chat_when_it_must_not(room, case):
    room.enable(NAME, CHAT)
    if case == "interrupted":
        standin.start_turn(room.program, CHAT)
        standin.press_stop(room.program, CHAT)
    elif case == "stopped":
        standin.update(room.program, service="stopped")
    else:
        room.command(NAME, "wake", "disable")
    _pass(acceptance.quiet(room.setup(tail=300, **({"records": room.commands()} if case == "disabled" else {}))))
    if case == "stopped":
        standin.update(room.program, service="running")
        assert acceptance._until(room.setup(), lambda: standin.inside(room.program, CHAT)["turns"] == 2, 60)


def test_a_silent_chat_that_is_used_during_the_run_is_seen(room):
    room.enable(NAME, CHAT)
    setup = room.setup(patience=4, tail=30)
    pause = setup.sleep
    # A person writes in the silent chat after the question.
    setup.sleep = lambda seconds: (pause(seconds), standin.start_turn(room.program, OTHER_CHAT))[0]
    report = acceptance.wake(setup, "wake")
    assert "the silent chat has no new turn" in _no(report)


def _no(report: acceptance.Report) -> str:
    return " | ".join(text for passed, text in report.lines if not passed)


class Quietly:
    """Try one run that must stop, and prove from the board and from the chats that it asked nothing."""

    def __init__(self, room: Room, records: str) -> None:
        self.room, self.records = room, records

    def _count(self) -> object:
        turns = {name: chat["turns"] for name, chat in standin.everything(self.room.program).items() if chat["turns"]}
        return _sql(self.room.board, "SELECT count(*) FROM events WHERE type='question.ask'"), turns

    def stops(self, scenario: str, reason: str, **changes: object) -> None:
        if self.records == "commands":
            changes = {"records": self.room.commands(), **changes}
        before = self._count()
        report = acceptance.run(self.room.setup(**changes), scenario)
        assert reason in _no(report), (reason, report.lines)
        assert report.stopped and not report.passed
        assert self._count() == before, reason


@pytest.fixture(params=["database", "commands"])
def quietly(room, request):
    return Quietly(room, request.param)


TWO_CHATS, BOUND = "two different chats", "is bound to the chat"


def test_a_wrong_name_or_chat_stops_before_the_question(quietly):
    room = quietly.room
    quietly.stops("wake", BOUND)
    room.enable(NAME, CHAT)
    # The reviewer's case: the agent is bound, but to another chat than the one that was named.
    quietly.stops("wake", BOUND, chat=OTHER_CHAT, silent=CHAT)
    for scenario in ("wake", "round", "quiet"):
        quietly.stops(scenario, TWO_CHATS, silent=CHAT)
    quietly.stops("wake", TWO_CHATS, silent="ses_x")
    quietly.stops("wake", "opencode_gone", silent="ses_nosuchchat0000Zzz99")
    quietly.stops("round", "three different agents", relay=NAME)
    quietly.stops("round", "three different agents", relay=COORDINATOR)
    room.enable(SECOND, OTHER_CHAT)
    quietly.stops("round", "silent chat belongs to neither")
    room.command(COORDINATOR, "wake", "disable", NAME)
    quietly.stops("wake", BOUND)


def test_a_chat_or_a_program_that_is_not_ready_stops_before_the_question(quietly):
    room = quietly.room
    room.enable(NAME, CHAT)
    quietly.stops("busy", "the chat is idle")
    for change, undo, reason in (
        ({"version": "2.0.9"}, {"version": "2.4.5"}, "opencode_version"),
        ({"service_version": "3.0.0"}, {"service_version": "2.4.5"}, "opencode_version"),
        ({"service": "stopped"}, {"service": "running"}, "opencode_stopped"),
        ({"urls": ["http://0.0.0.0:49374"]}, {"urls": ["http://127.0.0.1:49374"]}, "opencode_not_local"),
    ):
        standin.update(room.program, **change)
        quietly.stops("wake", f"the chat is {reason}")
        standin.update(room.program, **undo)
    standin.start_turn(room.program, OTHER_CHAT)
    quietly.stops("wake", "the silent chat is busy")
    standin.end_turn(room.program, OTHER_CHAT)
    standin.start_turn(room.program, CHAT)
    quietly.stops("wake", "the chat is busy")
    standin.press_stop(room.program, CHAT)
    quietly.stops("wake", "the chat is interrupted")
    standin.start_turn(room.program, CHAT)
    standin.end_turn(room.program, CHAT)
    standin.revert(room.program, CHAT, commit=False)
    quietly.stops("wake", "the chat is revert")
    standin.revert(room.program, CHAT, commit=True)
    with standin._locked(room.program.parent) as state:
        standin._inside(state, CHAT)["inbox"].append({"id": "msg_waiting", "text": "An older notice"})
    quietly.stops("wake", "with 1 notices in its queue")


def test_open_work_or_a_listener_stops_before_the_question(quietly, monkeypatch):
    room = quietly.room
    room.enable(NAME, CHAT)
    member = acceptance._member
    with monkeypatch.context() as patch:
        patch.setattr(acceptance, "_member", lambda *given: {**member(*given), "waiting_since": 1.0})
        for scenario in ("wake", "quiet"):
            quietly.stops(scenario, "no foreground listener")
    # The model leaves this one unread, so its reminders are still to come.
    monkeypatch.setattr(room, "_work", lambda _name: None)
    room.command(COORDINATOR, "ask", room.task, NAME, "An older question.")
    assert acceptance._until(room.setup(), lambda: standin.inside(room.program, CHAT)["turns"] == 2, 60)
    quietly.stops("wake", "nothing older waits for the target")


def test_a_check_that_nothing_is_sent_needs_a_reason_why(quietly):
    room, reason = quietly.room, "nothing may enter the chat"
    room.enable(NAME, CHAT)
    quietly.stops("quiet", reason)
    standin.start_turn(room.program, OTHER_CHAT)
    standin.press_stop(room.program, OTHER_CHAT)
    # That chat was interrupted, but the agent would be woken in its own one.
    quietly.stops("quiet", reason, chat=OTHER_CHAT, silent=CHAT)
    standin.start_turn(room.program, CHAT)
    standin.press_stop(room.program, CHAT)
    standin.start_turn(room.program, CHAT)
    # The person writes again, so the chat is free as soon as this turn ends.
    quietly.stops("quiet", reason)
    standin.end_turn(room.program, CHAT)
    standin.update(room.program, version="2.0.9")
    quietly.stops("quiet", reason)


def test_after_a_run_that_did_not_pass_the_next_one_asks_nothing(quietly, monkeypatch):
    room = quietly.room
    room.enable(NAME, CHAT)
    records = {"records": room.commands()} if quietly.records == "commands" else {}
    _pass(acceptance.run(room.setup(tail=0, **records), "wake"))
    quietly.stops("busy", "the chat is idle")
    # A run that stopped before its question spent nothing, so it does not count.
    assert room.log.read_text() == "wake asked\nwake passed\n"
    monkeypatch.setattr(acceptance.secrets, "token_hex", lambda _size: "not the form of a value")
    report = acceptance.run(room.setup(tail=0, **records), "wake")
    assert not report.passed and not report.stopped
    quietly.stops("wake", "the run before this one passed")
    # A run that was broken off after its question left only the first of its two lines.
    room.log.write_text("wake asked\n")
    quietly.stops("wake", "the run before this one passed")
    quietly.stops("quiet", "the run before this one passed")


def test_the_database_must_be_the_one_of_the_board_that_is_asked(room, tmp_path):
    room.enable(NAME, CHAT)
    copy = tmp_path / "copy.sqlite3"
    with closing(sqlite3.connect(room.board.database)) as db, closing(sqlite3.connect(copy)) as other:
        db.backup(other)
    room.command(COORDINATOR, "post", room.task, "Something newer.")
    Quietly(room, "database").stops("wake", "the same board", records=acceptance.Database(copy, NAME))


def test_the_only_place_that_asks_refuses_after_a_no(room):
    report = acceptance.Report()
    for passed in (None, True, False, True):
        if passed is not None:
            report.check(passed, "a check")
        if not report.passed:
            with pytest.raises(RuntimeError):
                acceptance._ask(room.setup(), report, "Anything")
    assert _sql(room.board, "SELECT count(*) FROM events WHERE type='question.ask'") == [(0,)] and not room.log.exists()


@pytest.mark.parametrize("mode", ["database", "commands"])
def test_the_program_ends_with_an_error_and_a_fixed_sentence(room, tmp_path, capsys, mode):
    room.enable(NAME, CHAT)
    board = tmp_path / "board"
    board.write_text(f'#!/bin/sh\nexec {sys.executable} -m agent_board.cli "$@"\n')
    board.chmod(0o700)
    arguments = ["--as", room.selector(COORDINATOR), "--task", room.task, "--target", NAME, "--program", str(room.program), "--board", str(board),
                 "--log", str(room.log), *(["--database", str(room.board.database)] if mode == "database" else []), "--tail", "0", "--chat", OTHER_CHAT]
    for given in (["--silent", CHAT, "wake"], ["--silent", OTHER_CHAT, "wake"], ["--silent", CHAT, "quiet"]):
        assert acceptance.main([*arguments, *given]) == 1
        shown = capsys.readouterr().out
        assert shown.endswith(f"{acceptance.STOPPED}\n") and "PASS" not in shown
    # The board refuses a command of a check: here an agent that it does not know.
    with pytest.raises(SystemExit, match="nobody"):
        acceptance.main([*arguments, "--silent", CHAT, "--target", "nobody", "--chat", "ses_thirdchat00000Cde56", "wake"])
    assert capsys.readouterr().out.endswith(f"{acceptance.STOPPED}\n")
    with room.log.open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="Another run"):
            acceptance.main([*arguments, "--silent", CHAT, "wake"])
    assert _sql(room.board, "SELECT count(*) FROM events WHERE type='question.ask'") == [(0,)]


def test_a_run_that_has_failed_says_how_to_end_the_reminders(room, monkeypatch, capsys):
    room.enable(NAME, CHAT)
    monkeypatch.setattr(room, "_work", lambda _name: None)
    assert not acceptance.wake(room.setup(patience=30, tail=30), "wake").passed
    shown = capsys.readouterr().out
    assert shown.count(f"wake disable {NAME}") == 1
    # It is said when the answer is overdue, not after the long quiet tail.
    assert shown.index("wake disable") < shown.index("questions, seconds until the answer")


def test_nothing_private_stays_in_the_database_or_the_logs(room, caplog):
    caplog.set_level(logging.DEBUG)
    room.enable(NAME, CHAT)
    _pass(acceptance.wake(room.setup(tail=30), "wake"))
    standin.update(room.program, chats={})
    room.command(COORDINATOR, "ask", room.task, NAME, "And now?")
    assert acceptance._until(room.setup(), lambda: _sql(room.board, "SELECT state FROM wake_targets WHERE agent=?", NAME) == [("stale",)], 60)
    notices = [row[0] for row in _sql(room.board, "SELECT native_item_id FROM wake_dispatch_attempts WHERE native_item_id IS NOT NULL")]
    logged = " ".join(record.getMessage() for record in caplog.records)
    spoken = json.dumps([room.command(NAME, "wake", "show"), room.command(COORDINATOR, "wake", "show", NAME)])
    folder = str(room.board.repo)
    assert notices and not any(mark in text for mark in (CHAT, *notices, TITLE, "wake confirm w-") for text in (logged, spoken))
    assert folder not in spoken
    kept: dict[str, str] = {}
    with sqlite3.connect(room.board.database) as db:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '%fts%'").fetchall():
            kept[table] = json.dumps(db.execute(f"SELECT * FROM {table}").fetchall(), default=repr)
    # The chat id is stored with the agent and with its binding, the notice id with its attempt, and the title nowhere.
    assert [table for table, rows in kept.items() if CHAT in rows] == ["agents", "wake_targets"]
    assert [table for table, rows in kept.items() if any(notice in rows for notice in notices)] == ["wake_dispatch_attempts"]
    assert not any(TITLE in rows or "w-" + "confirm" in rows for rows in kept.values())
