"""The whole path with a real board, real commands and the stand-in, and the check that a person runs later."""

from concurrent.futures import ThreadPoolExecutor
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
        for name in (NAME, SECOND):
            Paths().save_session(_join(board, name))
        self.task = board.create()["task_id"]
        self._over = Event()
        self.failed: list[str] = []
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
    assert len(report.lines) == 11
    # What the script concludes is also what the stand-in counted: the confirmation and one notice.
    assert (standin.inside(room.program, CHAT)["turns"], standin.inside(room.program, OTHER_CHAT)["turns"]) == (2, 0)


def test_board_commands_alone_come_to_the_same_result(room):
    room.enable(NAME, CHAT)
    report = acceptance.wake(room.setup(records=room.commands()), "wake")
    _pass(report)
    assert (len(report.lines), len(report.lost)) == (10, 4)


def test_board_commands_alone_see_a_second_submission_and_a_changed_window(room, monkeypatch):
    room.enable(NAME, CHAT)
    records = room.commands()
    before = records.binding(CHAT)[2]
    # The model never reads its work, so the reminders follow.
    monkeypatch.setattr(room, "_work", lambda _name: None)
    report = acceptance.wake(room.setup(records=records, patience=30, tail=300), "wake")
    failed = " ".join(text for passed, text in report.lines if not passed)
    assert "submissions ['sent', 'sent']" in failed and "pickups" in failed
    room.command(NAME, "wake", "disable")
    assert records.binding(CHAT)[2] != before and not records.binding(CHAT)[0]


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


def test_the_script_does_not_pass_by_itself(room):
    room.enable(NAME, CHAT)
    # A person writes in the silent chat, and the bound chat is woken twice.
    setup = room.setup(patience=4, tail=30)
    standin.update(room.program, long_turns=True)
    standin.start_turn(room.program, OTHER_CHAT)
    silent = acceptance._chat(setup, OTHER_CHAT)
    standin.end_turn(room.program, OTHER_CHAT)
    assert acceptance._chat(setup, OTHER_CHAT) != silent
    setup.sleep = lambda seconds: (room.sleep(seconds), standin.start_turn(room.program, OTHER_CHAT))[0]
    report = acceptance.wake(setup, "busy")
    assert not report.passed
    assert "before the question the chat is idle" in " ".join(text for passed, text in report.lines if not passed)
    assert "the silent chat has no new turn" in " ".join(text for passed, text in report.lines if not passed)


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
    # The chat id is stored where the binding is, the notice id with its attempt, and the title nowhere.
    assert [table for table, rows in kept.items() if CHAT in rows] == ["wake_targets"]
    assert [table for table, rows in kept.items() if any(notice in rows for notice in notices)] == ["wake_dispatch_attempts"]
    assert not any(TITLE in rows or "w-" + "confirm" in rows for rows in kept.values())
