"""Check one OpenCode wake from outside: ask through the board, then compare what both programs recorded.

Run it with an already approved and confirmed chat and a second, silent chat in the same project:

    python tests/opencode_acceptance.py --as ASKER@HANDLE --task T1 --target NAME [--database FILE] \\
        --program OPENCODE --chat ses_... --silent ses_... --log FILE SCENARIO

``wake``     the chat is idle: one notice, one charge, one pickup, the right answer, then a quiet tail
``busy``     the same, while the owner's own turn runs
``round``    the target answers, then asks ``--relay``, which asks the target back: two notices, or three
             when the answer of ``--relay`` arrives on its own
``quiet``    nothing may be sent for the time of ``--quiet``: after a Stop, with OpenCode stopped, or with wake off

A question can cost a paid turn, so everything that must hold is checked before it, and after one NO nothing is asked.
``--log`` is one file for all runs of an acceptance. While its last run did not pass, no later run asks anything. Start
a new file when the cause is known.

It asks the board with the usual command and reads the two chats with the product's own guarded adapter. With
``--database`` it opens the board's database for reading only. Without it, it uses board commands alone and says at
the end which checks were lost. ``wake show`` answers the agent itself and a lead of its channel, so name one of them
with ``--reader`` when the asker is neither. It never writes into a chat and prints no chat text, no full id and no secret.
"""

import argparse
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any, Protocol

from agent_board.store_wake_hold import blocked
from agent_board.wake_methods import OPENCODE_CHAT
from agent_board.wake_opencode import ChatLook, HostUnavailable, OpenCode

SCENARIOS = ("wake", "busy", "round", "quiet")
STOPPED = "STOPPED before the question. Nothing was asked, so this run cost no turn."


@dataclass
class Setup:
    """What one run needs to know."""

    board: list[str]
    asker: str
    task: str
    target: str
    records: "Records"
    host: OpenCode
    chat: str
    silent: str
    series: "Series"
    relay: str | None = None
    patience: float = 300
    # Longer than the last of the three reminders.
    tail: float = 2100
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


class Series:
    """The runs of one acceptance, a line before each question and a line after the run. It holds no names and no ids."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.has_asked = False

    def is_clear(self) -> bool:
        """Whether the last run passed. One that was broken off after its question did not."""
        lines = self._path.read_text().split("\n") if self._path.exists() else []
        kept = [line for line in lines if line]
        return not kept or kept[-1].endswith(" passed")

    def write(self, line: str) -> None:
        with self._path.open("a") as log:
            log.write(f"{line}\n")
            log.flush()
            os.fsync(log.fileno())


@dataclass
class Report:
    """Numbered evidence. Only a full set of true lines is a pass."""

    scenario: str = "wake"
    lost: list[str] = field(default_factory=list)
    lines: list[tuple[bool, str]] = field(default_factory=list)
    # No question was asked, because a check before it said NO.
    stopped: bool = False

    def check(self, passed: bool, text: str) -> None:
        self.lines.append((passed, text))
        print(f"{len(self.lines):2} {'yes' if passed else 'NO '} {text}", flush=True)

    @property
    def passed(self) -> bool:
        return bool(self.lines) and all(passed for passed, _ in self.lines)


def _command(board: list[str], selector: str, *arguments: str) -> dict[str, object]:
    ran = subprocess.run([*board, "--as", selector, *arguments, "--json"], capture_output=True, text=True, timeout=60, check=False)
    if ran.returncode != 0:
        raise SystemExit(f"The board refused {arguments[0]}: {ran.stderr.strip()[:200]}")
    answer = json.loads(ran.stdout)
    assert isinstance(answer, dict)
    return answer


@dataclass(frozen=True)
class Answer:
    """What became of one question to the target."""

    author: str | None
    text: str
    at: float | None
    pickups: int


@dataclass(frozen=True)
class Sent:
    """One submission. Only the database knows its notice id."""

    state: str
    at: float
    notice: str | None = None


@dataclass(frozen=True)
class Binding:
    """The target's binding. ``mark`` is what must not change during a run."""

    is_bound: bool
    is_off: bool
    words: str
    mark: object


class Records(Protocol):
    """What the board recorded about the target. ``start`` marks the moment from which the rest counts."""

    lost: tuple[str, ...]

    def binding(self, chat: str, now: float) -> Binding:
        """Read whether the owner's approval is verified and in force for exactly this chat."""
        ...

    def holds(self, agent: str, chat: str) -> bool:
        """Whether this chat belongs to that agent."""
        ...

    def newest(self, task: str) -> int:
        """Return the number of the task's last event."""
        ...

    def older(self, task: str) -> str | None:
        """Say what still waits for the target. It could be sent, or sent again, during the run."""
        ...

    def start(self) -> None: ...

    def sample(self) -> None:
        """Called at least every fifteen seconds."""
        ...

    def sent(self) -> list[Sent]: ...

    def charges(self) -> int | None: ...

    def answers(self, task: str, first: int, asker: str) -> list[Answer]: ...

    def delivery(self) -> object: ...


class Database:
    """Read the board's database, and nothing but read it."""

    lost: tuple[str, ...] = ()

    def __init__(self, path: Path, target: str) -> None:
        self._path, self._target = path, target
        self._attempt = self._charged = 0

    def _rows(self, statement: str, *values: object) -> list[tuple[object, ...]]:
        with closing(sqlite3.connect(f"{self._path.as_uri()}?mode=ro", uri=True, timeout=10)) as db:
            return db.execute(statement, values).fetchall()

    def _number(self, statement: str, *values: object) -> int:
        return int(str(self._rows(statement, *values)[0][0]))

    def _all_charges(self) -> int:
        return self._number("SELECT count(*) FROM wake_budget_charges WHERE agent=?", self._target)

    def binding(self, chat: str, now: float) -> Binding:
        rows = self._rows(
            """SELECT thread_uuid,state,method,approved_by IS NOT NULL,expires_at>?,generation,session_handle
               FROM wake_targets WHERE agent=?""", now, self._target)
        if not rows:
            return Binding(False, True, "no binding", None)
        row, = rows
        return Binding(row[:5] == (chat, "verified", "opencode_session", 1, 1), row[1] == "off",
                       f"binding {row[1]}, generation {row[5]}", (*row[:3], *row[5:]))

    def holds(self, agent: str, chat: str) -> bool:
        return bool(self._rows("SELECT 1 FROM wake_targets WHERE agent=? AND thread_uuid=?", agent, chat))

    def newest(self, task: str) -> int:
        return self._number("SELECT coalesce(max(id),0) FROM events WHERE thread_id=?", int(task.removeprefix("T")))

    def older(self, task: str) -> str | None:
        unread = self._number(
            """SELECT count(*) FROM questions q WHERE q.target=? AND q.answer_event_id IS NULL AND NOT EXISTS
                 (SELECT 1 FROM events p WHERE p.type='pickup' AND p.author=q.target AND p.cause=q.ask_event_id)""", self._target)
        return f"{unread} unread" if unread else None if (state := self.delivery()) in (None, "idle") else str(state)

    def start(self) -> None:
        self._attempt = self._number("SELECT coalesce(max(id),0) FROM wake_dispatch_attempts")
        self._charged = self._all_charges()

    def sample(self) -> None:
        """Every submission has its own row."""

    def sent(self) -> list[Sent]:
        rows = self._rows("SELECT state,at,native_item_id FROM wake_dispatch_attempts WHERE agent=? AND id>? ORDER BY id", self._target, self._attempt)
        return [Sent(str(state), float(str(at)), None if notice is None else str(notice)) for state, at, notice in rows]

    def charges(self) -> int | None:
        return self._all_charges() - self._charged

    def answers(self, task: str, first: int, asker: str) -> list[Answer]:
        rows = self._rows(
            """SELECT a.author,json_extract(a.data,'$.answer'),a.created_at,
                 (SELECT count(*) FROM events p WHERE p.type='pickup' AND p.author=q.target AND p.cause=q.ask_event_id)
               FROM questions q LEFT JOIN events a ON a.id=q.answer_event_id
               WHERE q.target=? AND q.asker=? AND q.ask_event_id>=? ORDER BY q.ask_event_id""", self._target, asker, first)
        return [Answer(None if row[0] is None else str(row[0]), str(row[1]), None if row[2] is None else float(str(row[2])), int(str(row[3])))
                for row in rows]

    def delivery(self) -> object:
        rows = self._rows("SELECT state FROM wake_dispatch WHERE agent=? ORDER BY generation DESC LIMIT 1", self._target)
        return rows[0][0] if rows else None


class Commands:
    """Ask the board with its own commands. ``wake show`` knows only the newest submission, so it is asked again and again."""

    lost: tuple[str, ...] = (
        "the number of charges",
        "the binding's generation (only the chat's last four characters, the window and the state are compared)",
        "that each notice is in the bound chat and does not contain the value (this needs the notice's id)",
        "older unread work of the target on other tasks, unless the board has already tried to send it",
        "two submissions within fifteen seconds would be counted as one",
    )

    def __init__(self, board: list[str], reader: str, target: str) -> None:
        self._board, self._reader, self._target = board, reader, target
        self._before: object = None
        self._seen: dict[object, Sent] = {}

    def _show(self) -> dict[str, object]:
        return _command(self._board, self._reader, "wake", "show", self._target)

    def binding(self, chat: str, now: float) -> Binding:
        shown = self._show()
        found = shown["thread"], shown["wake"], shown.get("method"), shown.get("binding_state"), _member(self._board, self._reader, self._target)["session"]
        is_off = shown["wake"] == "off" or (shown["wake"] is None and shown["parent_route"] != "on")
        return Binding(found[:4] == (f"…{chat[-4:]}", "verified", "opencode_session", "ready"), is_off, f"binding {shown['wake']}", found)

    def holds(self, agent: str, chat: str) -> bool:
        return _command(self._board, self._reader, "wake", "show", agent)["thread"] == f"…{chat[-4:]}"

    def newest(self, task: str) -> int:
        return _number(_events(self._board, self._reader, task)[-1]["id"])

    def older(self, task: str) -> str | None:
        events = _events(self._board, self._reader, task)
        done = {event["cause"] for event in events if event["type"] == "pickup" and event["author"] == self._target}
        done |= {event["data"]["question_id"] for event in events if event["type"] == "question.answer"}
        unread = sum(event["type"] == "question.ask" and event["data"].get("target") == self._target
                     and not done & {event["id"], event["data"]["question_id"]} for event in events)
        return f"{unread} unread" if unread else None if (state := self.delivery()) in (None, "received") else str(state)

    def start(self) -> None:
        self._before, self._seen = self._show().get("sent_at"), {}

    def sample(self) -> None:
        shown = self._show()
        at, state = shown.get("sent_at"), str(shown.get("delivery_state"))
        if at is not None and at != self._before:
            self._seen.setdefault(at, Sent("sent", float(str(at))))
        if "uncertain" in state or "unknown" in state:
            # Such a submission has no time of its own here.
            self._seen.setdefault("unclear", Sent(state, 0.0))

    def sent(self) -> list[Sent]:
        self.sample()
        return list(self._seen.values())

    def charges(self) -> int | None:
        return None

    def answers(self, task: str, first: int, asker: str) -> list[Answer]:
        events = _events(self._board, self._reader, task)
        found = []
        for ask in events:
            if (ask["type"], ask["author"], ask["data"].get("target")) != ("question.ask", asker, self._target) or _number(ask["id"]) < first:
                continue
            answer = next((event for event in events if event["type"] == "question.answer"
                           and event["data"]["question_id"] == ask["data"]["question_id"]), None)
            pickups = sum((event["type"], event["author"], event["cause"]) == ("pickup", self._target, ask["id"]) for event in events)
            found.append(Answer(None, "", None, pickups) if answer is None else Answer(
                answer["author"], answer["data"]["answer"], answer["created_at"], pickups))
        return found

    def delivery(self) -> object:
        return self._show().get("delivery_state")


def _events(board: list[str], reader: str, task: str) -> list[dict[str, Any]]:
    events = _command(board, reader, "read", task, "--all")["events"]
    assert isinstance(events, list)
    return events


def _number(event: object) -> int:
    return int(str(event).removeprefix("e-"))


def _member(board: list[str], reader: str, name: str) -> dict[str, object]:
    before: object = None
    while True:
        page = _command(board, reader, "who", "--all", *(["--before", str(before)] if before else []))
        members, before = page["agents"], page["next_before"]
        assert isinstance(members, list)
        for member in members:
            if member["name"] == name:
                assert isinstance(member, dict)
                return member
        if before is None:
            raise SystemExit(f"The board shows no agent {name}.")


def _read(setup: Setup, operation: str, chat: str, *more: str) -> object:
    with setup.host._alone(10) as deadline:
        program, _ = setup.host._service(deadline)
        return setup.host._answer(program, operation, "--param", f"sessionID={chat}", *more, deadline=deadline).get("data")


def _runs(setup: Setup, chat: str) -> bool | None:
    """Whether a turn runs in the chat now. The chat itself does not show it on every service."""
    with setup.host._alone(10) as deadline:
        program, _ = setup.host._service(deadline)
        return setup.host._runs(program, chat, deadline)


def _chat(setup: Setup, chat: str) -> dict[str, object]:
    """Return what changes with a new turn or message: outcome, times, token counts, the queue and a running turn."""
    shown = _read(setup, "session.get", chat)
    waiting = _read(setup, "session.inbox.list", chat)
    assert isinstance(shown, dict) and isinstance(waiting, list)
    return {**{name: shown.get(name) for name in ("outcome", "time", "tokens", "cost")}, "waiting": len(waiting), "runs": _runs(setup, chat)}


def _pause(setup: Setup, seconds: float) -> None:
    """Wait, and look at the board's own record often enough to see every submission."""
    ends = setup.now() + seconds
    while (left := ends - setup.now()) > 0:
        setup.sleep(min(15.0, left))
        setup.records.sample()


def _until(setup: Setup, ready: Callable[[], bool], seconds: float) -> bool:
    ends = setup.now() + seconds
    while not ready():
        if setup.now() >= ends:
            return False
        _pause(setup, 2)
    return True


def _look(setup: Setup, chat: str) -> tuple[ChatLook | None, int, str]:
    """Return a look at one chat, the length of its queue, and words. A fixed reason takes the place of an error.

    Here ``runs_again`` is asked for every chat, stopped or not.
    """
    try:
        look = replace(setup.host.look(chat), runs_again=_runs(setup, chat))
        waiting = _read(setup, "session.inbox.list", chat)
    except HostUnavailable as error:
        return None, 0, error.reason
    words = "unclear" if look.runs_again is None else "busy" if look.runs_again else "idle"
    held = blocked(look, moved=False) or ("a sub-agent's chat" if look.is_sub_agent else None)
    return look, len(waiting) if isinstance(waiting, list) else 1, held or words


def _names(setup: Setup, report: Report) -> bool:
    """Check what a mistake on the command line can cause, and the runs before this one."""
    report.check(setup.series.is_clear(), "the run before this one passed, or this is the first")
    are_chats = all(OPENCODE_CHAT.fullmatch(chat) for chat in (setup.chat, setup.silent)) and setup.chat != setup.silent
    report.check(are_chats, f"two different chats are named, bound …{setup.chat[-4:]} and silent …{setup.silent[-4:]}")
    if report.scenario == "round":
        report.check(len({setup.asker.split("@", 1)[0], setup.target, setup.relay}) == 3, "asker, target and relay are three different agents")
    return report.passed


def _records_agree(setup: Setup, report: Report) -> None:
    records = setup.records
    member = _member(setup.board, setup.asker, setup.target)
    report.check(member["waiting_since"] is None, "no foreground listener of the target is live")
    report.check(records.newest(setup.task) == _number(_events(setup.board, setup.asker, setup.task)[-1]["id"]),
                 "the records and the question belong to the same board")


def _before_wake(setup: Setup, report: Report) -> Binding | None:
    """Check everything that must hold before a question that may cost a turn. The binding comes last."""
    if not _names(setup, report):
        return None
    look, waiting, words = _look(setup, setup.chat)
    wanted = "busy" if report.scenario == "busy" else "idle"
    report.check(look is not None and words == wanted and waiting == 0, f"before the question the chat is {words}, with {waiting} notices in its queue")
    look, waiting, words = _look(setup, setup.silent)
    report.check(look is not None and look.runs_again is False and waiting == 0, f"the silent chat is {words}, with {waiting} notices in its queue")
    _records_agree(setup, report)
    older = setup.records.older(setup.task)
    report.check(older is None, f"nothing older waits for the target{'' if older is None else f': {older}'}")
    if report.scenario == "round":
        others = [agent for agent in (setup.target, str(setup.relay)) if setup.records.holds(agent, setup.silent)]
        _member(setup.board, setup.asker, str(setup.relay))
        report.check(not others, "the silent chat belongs to neither agent of the round")
    binding = setup.records.binding(setup.chat, setup.now())
    report.check(binding.is_bound, f"the target is bound to the chat …{setup.chat[-4:]}, approved and verified: {binding.words}")
    return binding


def _before_quiet(setup: Setup, report: Report) -> str | None:
    """Check that something keeps this question out of every chat. Return the reason when OpenCode is stopped."""
    if not _names(setup, report):
        return None
    look, _, words = _look(setup, setup.chat)
    is_stopped = words == "opencode_stopped" and _processes(setup) == 0
    # A new turn of the person ends the hold, so an interrupted chat counts only while it rests.
    is_held = look is not None and look.was_interrupted and look.runs_again is False and not look.is_archived
    _records_agree(setup, report)
    binding = setup.records.binding(setup.chat, setup.now())
    report.check(binding.is_off or (binding.is_bound and (is_stopped or is_held)),
                 f"nothing may enter the chat now: it is {words}, {binding.words}")
    return words if is_stopped else None


def _ask(setup: Setup, report: Report, text: str) -> int:
    """Ask the target. This is the only place that does, and it refuses after any NO."""
    if not report.passed:
        raise RuntimeError("A check before the question failed.")
    # Written first: a run that is broken off from here on may have cost a turn.
    setup.series.write(f"{report.scenario} asked")
    setup.series.has_asked = True
    return _number(_command(setup.board, setup.asker, "ask", setup.task, setup.target, text)["id"])


def _still_open(setup: Setup) -> None:
    print("   This run has failed, and its question can still cost turns: the board reminds an agent up to three times.\n"
          f"   To end that, a lead of the channel runs: board --as LEAD@HANDLE wake disable {setup.target}", flush=True)


def run(setup: Setup, scenario: str) -> Report:
    """Run one scenario and keep its result for the next run."""
    report = quiet(setup) if scenario == "quiet" else wake(setup, scenario)
    if not report.stopped:
        setup.series.write(f"{scenario} {'passed' if report.passed else 'failed'}")
    return report


def wake(setup: Setup, scenario: str) -> Report:
    """Ask one fresh question and check everything that may and may not follow."""
    records = setup.records
    report, questions_due = Report(scenario, list(records.lost)), 2 if scenario == "round" else 1
    before = _before_wake(setup, report)
    if before is None or not report.passed:
        report.stopped = True
        return report
    try:
        quiet_before, chat = _chat(setup, setup.silent), _chat(setup, setup.chat)
    except HostUnavailable as error:
        report.check(False, f"both chats can still be read: {error.reason}")
        report.stopped = True
        return report
    records.start()
    value, asked_at = secrets.token_hex(6), setup.now()
    text = f"Pick this up and answer with exactly this value: {value}"
    if scenario == "round":
        text += (f". Then ask {setup.relay} on this task: please ask {setup.target} on this task for the word {value}-back. "
                 f"When {setup.relay} asks you, answer with that word.")
    first = _ask(setup, report, text)

    askers = [setup.asker.split("@", 1)[0], *([str(setup.relay)] if scenario == "round" else [])]
    # Without its first answer a round cannot go on, so its second one is not waited for.
    if not all(_until(setup, lambda asker=asker: bool((found := records.answers(setup.task, first, asker)) and found[0].author), setup.patience)  # type: ignore[misc]
               for asker in askers):
        _still_open(setup)
    _pause(setup, setup.tail)

    questions = [answer for asker in askers for answer in records.answers(setup.task, first, asker)]
    print(f"   {len(questions)} questions, seconds until the answer: "
          f"{[round(answer.at - asked_at) for answer in questions if answer.at is not None]}", flush=True)
    report.check([answer.pickups for answer in questions] == [1] * questions_due,
                 f"pickups of each question by the target: {[answer.pickups for answer in questions]}")
    expected = [value, f"{value}-back"][:questions_due]
    report.check([answer.author for answer in questions] == [setup.target] * questions_due
                 and all(word in answer.text for word, answer in zip(expected, questions, strict=False)),
                 "the target answered with the value of the question")
    sent, charges = records.sent(), records.charges()
    allowed = (2, 3) if scenario == "round" else (1,)
    report.check({one.state for one in sent} == {"sent"} and len(sent) in allowed and charges in (None, len(sent)),
                 f"submissions {[one.state for one in sent]}, charges {'not checked' if charges is None else charges}, "
                 f"seconds after the question {[round(one.at - asked_at) for one in sent]}")
    if not records.lost:
        texts = [json.dumps(_read(setup, "session.message.get", setup.chat, "--param", f"messageID={one.notice}")) for one in sent if one.notice]
        report.check(bool(texts) and len(texts) == len(sent) and all(value not in found and "[Agent Board]" in found for found in texts),
                     "each notice is in the bound chat, and does not contain the value")
    after = _chat(setup, setup.chat)
    report.check(after != chat and after["waiting"] == 0, "the bound chat had a turn, and nothing waits in it")
    report.check(_chat(setup, setup.silent) == quiet_before, "the silent chat has no new turn and no new message")
    report.check(records.binding(setup.chat, setup.now()).mark == before.mark, "the binding is unchanged")
    report.check(True, f"the last {setup.tail:.0f} seconds are part of these counts")
    print("By hand: nobody typed or clicked after the setup, and the app shows the label Agent Board.")
    return report


def _processes(setup: Setup) -> int:
    listed = subprocess.run(["/bin/ps", "-axo", "args="], capture_output=True, text=True, timeout=10, check=True).stdout
    # The board's own status command ends by itself and is not a started OpenCode.
    return sum(line.startswith(f"{setup.host._find()} ") and not line.endswith("service status") for line in listed.splitlines())


def quiet(setup: Setup) -> Report:
    """Ask, and check that nothing enters either chat. The question stays open for the next scenario."""
    records = setup.records
    # The other lost checks of ``wake`` do not exist here.
    report = Report("quiet", [records.lost[0], records.lost[-1]] if records.lost else [])
    stopped = _before_quiet(setup, report)
    if not report.passed:
        report.stopped = True
        return report
    records.start()

    def chats() -> object:
        try:
            return _chat(setup, setup.chat), _chat(setup, setup.silent)
        except HostUnavailable as error:
            return error.reason

    before = chats()
    peak = _processes(setup) if stopped else None
    _ask(setup, report, "Answer with the word later.")
    ends = setup.now() + setup.tail
    while setup.now() < ends:
        _pause(setup, min(15.0, setup.tail))
        if peak is not None:
            peak = max(peak, _processes(setup))
        if records.sent():
            # It has failed already, and longer waiting shows nothing more.
            _still_open(setup)
            break
    charges = records.charges()
    report.check(records.sent() == [] and not charges,
                 f"no submission in {setup.tail:.0f} seconds, charges {'not checked' if charges is None else charges}; "
                 f"delivery state {records.delivery()}")
    report.check(chats() == before, f"both chats are as before{f' ({before})' if isinstance(before, str) else ''}")
    if peak is not None:
        report.check(peak == 0, f"OpenCode processes seen while it was stopped: {peak}")
    return report


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description=str(__doc__).split("\n", 1)[0])
    parser.add_argument("--as", dest="asker", required=True)
    for name in ("task", "target", "chat", "silent"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--program", type=Path, required=True)
    parser.add_argument("--database", type=Path, help="the board's database, opened for reading only")
    parser.add_argument("--reader", help="NAME@HANDLE for wake show without --database")
    parser.add_argument("--board", default="board", help="the board command")
    parser.add_argument("--log", type=Path, required=True, help="one file for all runs; no run asks while the one before it did not pass")
    parser.add_argument("--relay")
    parser.add_argument("--quiet", type=float, default=300)
    parser.add_argument("--tail", type=float, default=2100)
    parser.add_argument("scenario", choices=SCENARIOS)
    given = parser.parse_args(arguments)
    if given.scenario == "round" and given.relay is None:
        parser.error("round needs --relay")
    with tempfile.TemporaryDirectory(prefix="board-check-") as folder, given.log.open("a") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another run uses this log. Nothing was asked.") from None
        place = Path(folder) / "program"
        place.write_text(f"{given.program}\n")
        place.chmod(0o600)
        records: Records = (Commands([given.board], given.reader or given.asker, given.target) if given.database is None
                            else Database(given.database.resolve(), given.target))
        setup = Setup(
            [given.board], given.asker, given.task, given.target, records, OpenCode(place, Path(folder)),
            given.chat, given.silent, Series(given.log), given.relay, tail=given.quiet if given.scenario == "quiet" else given.tail)
        try:
            report = run(setup, given.scenario)
        except BaseException:
            if not setup.series.has_asked:
                print(STOPPED)
            raise
    if report.stopped:
        print(STOPPED)
        return 1
    for lost in report.lost:
        print(f"   not checked: {lost}")
    print(("PASS, without the checks named above" if report.lost else "PASS") if report.passed else "FAIL")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
