"""Check one OpenCode wake from outside: ask through the board, then compare what both programs recorded.

Run it with an already approved and confirmed chat and a second, silent chat in the same project:

    python tests/opencode_acceptance.py --as ASKER@HANDLE --task T1 --target NAME --database FILE \\
        --program OPENCODE --chat ses_... --silent ses_... SCENARIO

``wake``     the chat is idle: one notice, one charge, one pickup, the right answer, then a quiet tail
``busy``     the same, while the owner's own turn runs
``round``    the target answers, then asks ``--relay``, which asks the target back: two notices, or three
             when the answer of ``--relay`` arrives on its own
``quiet``    nothing may be sent for the time of ``--quiet``: after a Stop, with OpenCode stopped, or with wake off

It asks the board with the usual command, opens the database for reading only, and reads the two chats with
the product's own guarded adapter. It never writes into a chat and prints no chat text, no full id and no secret.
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

from agent_board.wake_opencode import HostUnavailable, OpenCode

SCENARIOS = ("wake", "busy", "round", "quiet")


@dataclass
class Setup:
    """What one run needs to know."""

    board: list[str]
    asker: str
    task: str
    target: str
    database: Path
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

    def check(self, passed: bool, text: str) -> None:
        self.lines.append((passed, text))
        print(f"{len(self.lines):2} {'yes' if passed else 'NO '} {text}", flush=True)

    @property
    def passed(self) -> bool:
        return bool(self.lines) and all(passed for passed, _ in self.lines)


def _board(setup: Setup, *arguments: str) -> dict[str, object]:
    ran = subprocess.run(
        [*setup.board, "--as", setup.asker, *arguments, "--json"], capture_output=True, text=True, timeout=60, check=False)
    if ran.returncode != 0:
        raise SystemExit(f"The board refused {arguments[0]}: {ran.stderr.strip()[:200]}")
    answer = json.loads(ran.stdout)
    assert isinstance(answer, dict)
    return answer


def _rows(setup: Setup, statement: str, *values: object) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(f"{setup.database.as_uri()}?mode=ro", uri=True, timeout=10)) as db:
        return db.execute(statement, values).fetchall()


def _binding(setup: Setup) -> tuple[object, ...]:
    row, = _rows(setup, "SELECT thread_uuid,generation,state,session_handle FROM wake_targets WHERE agent=?", setup.target)
    return row


def _sent(setup: Setup, after: int) -> list[tuple[object, ...]]:
    """Return state, time, notice id and number of charges of each submission after an attempt number."""
    return _rows(setup, """SELECT a.state,a.at,a.native_item_id,(SELECT count(*) FROM wake_budget_charges WHERE dispatch_attempt_id=a.id)
                           FROM wake_dispatch_attempts a WHERE a.agent=? AND a.id>? ORDER BY a.id""", setup.target, after)


def _last(setup: Setup, table: str) -> int:
    return int(str(_rows(setup, f"SELECT coalesce(max(id),0) FROM {table}")[0][0]))


def _charges(setup: Setup) -> int:
    return int(str(_rows(setup, "SELECT count(*) FROM wake_budget_charges WHERE agent=?", setup.target)[0][0]))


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


def _until(setup: Setup, ready: Callable[[], bool], seconds: float) -> bool:
    ends = setup.now() + seconds
    while not ready():
        if setup.now() >= ends:
            return False
        setup.sleep(2)
    return True


def _answers(setup: Setup, asked_after: int, asker: str) -> list[tuple[object, ...]]:
    """Return who answered what to the questions that one agent asked the target, and how often each was picked up."""
    return _rows(
        setup, """SELECT a.author,json_extract(a.data,'$.answer'),a.created_at,
                    (SELECT count(*) FROM events p WHERE p.type='pickup' AND p.author=q.target AND p.cause=q.ask_event_id)
                  FROM questions q LEFT JOIN events a ON a.id=q.answer_event_id
                  WHERE q.target=? AND q.asker=? AND q.ask_event_id>? ORDER BY q.ask_event_id""", setup.target, asker, asked_after)


def _is_listening(setup: Setup) -> bool:
    before: object = None
    while True:
        page = _board(setup, "who", "--all", *(["--before", str(before)] if before else []))
        members, before = page["agents"], page["next_before"]
        assert isinstance(members, list)
        for member in members:
            if member["name"] == setup.target:
                return member["waiting_since"] is not None
        if before is None:
            raise SystemExit(f"The board shows no agent {setup.target}.")


def wake(setup: Setup, scenario: str) -> Report:
    """Ask one fresh question and check everything that may and may not follow."""
    report, questions_due = Report(), 2 if scenario == "round" else 1
    before, quiet_before = _binding(setup), _chat(setup, setup.silent)
    chat = _chat(setup, setup.chat)
    report.check(before[0] == setup.chat and before[2] == "verified",
                 f"bound chat …{setup.chat[-4:]}, silent chat …{setup.silent[-4:]}, binding generation {before[1]}")
    look = setup.host.look(setup.chat)
    report.check(look.is_busy == (scenario == "busy") and chat["waiting"] == 0 and not look.was_interrupted,
                 f"before the question the chat is {'busy' if look.is_busy else 'idle'} and its queue is empty")
    report.check(not _is_listening(setup), "no foreground listener of the target is live")

    attempts, events, charges = _last(setup, "wake_dispatch_attempts"), _last(setup, "events"), _charges(setup)
    value, asked_at = secrets.token_hex(6), setup.now()
    text = f"Pick this up and answer with exactly this value: {value}"
    if scenario == "round":
        text += (f". Then ask {setup.relay} on this task: please ask {setup.target} on this task for the word {value}-back. "
                 f"When {setup.relay} asks you, answer with that word.")
    _board(setup, "ask", setup.task, setup.target, text)

    asker = setup.asker.split("@", 1)[0]
    _until(setup, lambda: bool((rows := _answers(setup, events, asker)) and rows[0][0]), setup.patience)
    if scenario == "round":
        _until(setup, lambda: bool((rows := _answers(setup, events, str(setup.relay))) and rows[0][0]), setup.patience)
    questions = _answers(setup, events, asker) + (_answers(setup, events, str(setup.relay)) if scenario == "round" else [])
    print(f"   {len(questions)} questions, seconds until the answer: "
          f"{[round(float(str(row[2])) - asked_at) for row in questions if row[2] is not None]}", flush=True)
    setup.sleep(setup.tail)

    sent = _sent(setup, attempts)
    report.check([row[3] for row in questions] == [1] * questions_due, f"pickups of each question by the target: {[row[3] for row in questions]}")
    expected = [value, f"{value}-back"][:questions_due]
    report.check([row[0] for row in questions] == [setup.target] * questions_due
                 and all(word in str(row[1]) for word, row in zip(expected, questions, strict=False)),
                 "the target answered with the value of the question")
    allowed = (2, 3) if scenario == "round" else (1,)
    report.check({row[0] for row in sent} == {"sent"} and len(sent) in allowed and _charges(setup) - charges == len(sent),
                 f"submissions {[row[0] for row in sent]}, charges {_charges(setup) - charges}, "
                 f"seconds after the question {[round(float(str(row[1])) - asked_at) for row in sent]}")
    texts = [_read(setup, "session.message.get", setup.chat, "--param", f"messageID={row[2]}") for row in sent if row[2]]
    report.check(bool(texts) and len(texts) == len(sent) and all(value not in json.dumps(found) and "[Agent Board]" in json.dumps(found) for found in texts),
                 "each notice is in the bound chat, and does not contain the value")
    after = _chat(setup, setup.chat)
    report.check(after != chat and after["waiting"] == 0, "the bound chat had a turn, and nothing waits in it")
    report.check(_chat(setup, setup.silent) == quiet_before, "the silent chat has no new turn and no new message")
    report.check(_binding(setup) == before, "chat, generation and window of the binding are unchanged")
    report.check(True, f"the last {setup.tail:.0f} seconds are part of these counts")
    print("By hand: nobody typed or clicked after the setup, and the app shows the label Agent Board.")
    return report


def quiet(setup: Setup) -> Report:
    """Ask, and check that nothing enters either chat. The question stays open for the next scenario."""
    report = Report()
    attempts, charges = _last(setup, "wake_dispatch_attempts"), _charges(setup)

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
    _board(setup, "ask", setup.task, setup.target, "Answer with the word later.")
    ends = setup.now() + setup.tail
    while setup.now() < ends:
        setup.sleep(min(15.0, setup.tail))
        if peak is not None:
            peak = max(peak, processes())
    shown = _rows(setup, "SELECT state FROM wake_dispatch WHERE agent=? ORDER BY generation DESC LIMIT 1", setup.target)
    report.check(_sent(setup, attempts) == [] and _charges(setup) == charges,
                 f"no submission and no charge in {setup.tail:.0f} seconds; delivery state {shown[0][0] if shown else None}")
    report.check(chats() == before, f"both chats are as before{f' ({before})' if isinstance(before, str) else ''}")
    if peak is not None:
        report.check(peak == 0, f"OpenCode processes seen while it was stopped: {peak}")
    return report


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description=str(__doc__).split("\n", 1)[0])
    parser.add_argument("--as", dest="asker", required=True)
    for name in ("task", "target", "chat", "silent"):
        parser.add_argument(f"--{name}", required=True)
    for name in ("database", "program"):
        parser.add_argument(f"--{name}", type=Path, required=True)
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
        setup = Setup(
            [given.board], given.asker, given.task, given.target, given.database.resolve(), OpenCode(place, Path(folder)),
            given.chat, given.silent, given.relay, tail=given.quiet if given.scenario == "quiet" else given.tail)
        report = quiet(setup) if given.scenario == "quiet" else wake(setup, given.scenario)
    print("PASS" if report.passed else "FAIL")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
