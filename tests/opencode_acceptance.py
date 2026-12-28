"""Check one OpenCode wake from outside: ask through the board, then compare what both programs recorded.

Run it with an already approved and confirmed chat and a second, silent chat in the same project:

    python tests/opencode_acceptance.py --as ASKER@HANDLE --task T1 --target NAME [--database FILE] \\
        --program OPENCODE --chat ses_... --silent ses_... SCENARIO

``wake``     the chat is idle: one notice, one charge, one pickup, the right answer, then a quiet tail
``busy``     the same, while the owner's own turn runs
``round``    the target answers, then asks ``--relay``, which asks the target back: two notices, or three
             when the answer of ``--relay`` arrives on its own
``quiet``    nothing may be sent for the time of ``--quiet``: after a Stop, with OpenCode stopped, or with wake off

It asks the board with the usual command and reads the two chats with the product's own guarded adapter. With
``--database`` it opens the board's database for reading only. Without it, it uses board commands alone and says at
the end which checks were lost. ``wake show`` answers the agent itself and a lead of its channel, so name one of them
with ``--reader`` when the asker is neither. It never writes into a chat and prints no chat text, no full id and no secret.
"""

import argparse
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Protocol

from agent_board.wake_opencode import HostUnavailable, OpenCode

SCENARIOS = ("wake", "busy", "round", "quiet")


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
    relay: str | None = None
    patience: float = 300
    # Longer than the last of the three reminders.
    tail: float = 2100
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


@dataclass
class Report:
    """Numbered evidence. Only a full set of true lines is a pass."""

    lines: list[tuple[bool, str]] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)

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


class Records(Protocol):
    """What the board recorded about the target. ``start`` marks the moment from which the rest counts."""

    lost: tuple[str, ...]

    def binding(self, chat: str) -> tuple[bool, str, object]:
        """Return whether it is verified for this chat, words for the report, and what must not change."""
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

    def binding(self, chat: str) -> tuple[bool, str, object]:
        row, = self._rows("SELECT thread_uuid,state,generation,session_handle FROM wake_targets WHERE agent=?", self._target)
        return row[:2] == (chat, "verified"), f"binding generation {row[2]}", row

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
        "two submissions within fifteen seconds would be counted as one",
    )

    def __init__(self, board: list[str], reader: str, target: str) -> None:
        self._board, self._reader, self._target = board, reader, target
        self._before: object = None
        self._seen: dict[object, Sent] = {}

    def _show(self) -> dict[str, object]:
        return _command(self._board, self._reader, "wake", "show", self._target)

    def binding(self, chat: str) -> tuple[bool, str, object]:
        shown = self._show()
        found = shown["thread"], shown["wake"], shown.get("binding_state"), _member(self._board, self._reader, self._target)["session"]
        return found[:3] == (f"…{chat[-4:]}", "verified", "ready"), f"binding {found[2]}", found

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
        events = _command(self._board, self._reader, "read", task, "--all")["events"]
        assert isinstance(events, list)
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


def _chat(setup: Setup, chat: str) -> dict[str, object]:
    """Return what changes with a new turn or message: outcome, times, token counts and the queue."""
    shown = _read(setup, "session.get", chat)
    waiting = _read(setup, "session.inbox.list", chat)
    assert isinstance(shown, dict) and isinstance(waiting, list)
    return {**{name: shown.get(name) for name in ("outcome", "time", "tokens", "cost")}, "waiting": len(waiting)}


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


def _ask(setup: Setup, text: str) -> int:
    return _number(_command(setup.board, setup.asker, "ask", setup.task, setup.target, text)["id"])


def wake(setup: Setup, scenario: str) -> Report:
    """Ask one fresh question and check everything that may and may not follow."""
    records = setup.records
    report, questions_due = Report(lost=list(records.lost)), 2 if scenario == "round" else 1
    is_bound, words, before = records.binding(setup.chat)
    quiet_before, chat = _chat(setup, setup.silent), _chat(setup, setup.chat)
    report.check(is_bound, f"bound chat …{setup.chat[-4:]}, silent chat …{setup.silent[-4:]}, {words}")
    look = setup.host.look(setup.chat)
    report.check(look.is_busy == (scenario == "busy") and chat["waiting"] == 0 and not look.was_interrupted,
                 f"before the question the chat is {'busy' if look.is_busy else 'idle'} and its queue is empty")
    report.check(_member(setup.board, setup.asker, setup.target)["waiting_since"] is None, "no foreground listener of the target is live")

    records.start()
    value, asked_at = secrets.token_hex(6), setup.now()
    text = f"Pick this up and answer with exactly this value: {value}"
    if scenario == "round":
        text += (f". Then ask {setup.relay} on this task: please ask {setup.target} on this task for the word {value}-back. "
                 f"When {setup.relay} asks you, answer with that word.")
    first = _ask(setup, text)

    askers = [setup.asker.split("@", 1)[0], *([str(setup.relay)] if scenario == "round" else [])]
    for asker in askers:
        _until(setup, lambda asker=asker: bool((found := records.answers(setup.task, first, asker)) and found[0].author), setup.patience)  # type: ignore[misc]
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
    report.check(records.binding(setup.chat)[2] == before, "the binding is unchanged")
    report.check(True, f"the last {setup.tail:.0f} seconds are part of these counts")
    print("By hand: nobody typed or clicked after the setup, and the app shows the label Agent Board.")
    return report


def quiet(setup: Setup) -> Report:
    """Ask, and check that nothing enters either chat. The question stays open for the next scenario."""
    records = setup.records
    # The other two lost checks of ``wake`` do not exist here.
    report = Report(lost=[records.lost[0], records.lost[-1]] if records.lost else [])
    records.start()

    def chats() -> object:
        try:
            return _chat(setup, setup.chat), _chat(setup, setup.silent)
        except HostUnavailable as error:
            return error.reason

    def processes() -> int:
        listed = subprocess.run(["/bin/ps", "-axo", "args="], capture_output=True, text=True, timeout=10, check=True).stdout
        # The board's own status command ends by itself and is not a started OpenCode.
        return sum(line.startswith(f"{setup.host._find()} ") and not line.endswith("service status") for line in listed.splitlines())

    before = chats()
    peak = processes() if before == "opencode_stopped" else None
    _ask(setup, "Answer with the word later.")
    ends = setup.now() + setup.tail
    while setup.now() < ends:
        _pause(setup, min(15.0, setup.tail))
        if peak is not None:
            peak = max(peak, processes())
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
    parser.add_argument("--relay")
    parser.add_argument("--quiet", type=float, default=300)
    parser.add_argument("--tail", type=float, default=2100)
    parser.add_argument("scenario", choices=SCENARIOS)
    given = parser.parse_args(arguments)
    if given.scenario == "round" and given.relay is None:
        parser.error("round needs --relay")
    with tempfile.TemporaryDirectory(prefix="board-check-") as folder:
        place = Path(folder) / "program"
        place.write_text(f"{given.program}\n")
        place.chmod(0o600)
        records: Records = (Commands([given.board], given.reader or given.asker, given.target) if given.database is None
                            else Database(given.database.resolve(), given.target))
        setup = Setup(
            [given.board], given.asker, given.task, given.target, records, OpenCode(place, Path(folder)),
            given.chat, given.silent, given.relay, tail=given.quiet if given.scenario == "quiet" else given.tail)
        report = quiet(setup) if given.scenario == "quiet" else wake(setup, given.scenario)
    for lost in report.lost:
        print(f"   not checked: {lost}")
    print(("PASS, without the checks named above" if report.lost else "PASS") if report.passed else "FAIL")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
