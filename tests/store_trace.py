"""Record what the store does to its database, in order, for a set of scripted scenarios.

Each scenario runs on a fresh board in a temporary folder with a fixed clock, fixed secrets and fixed
commit dates. A trace holds every SQL statement SQLite ran with its bound values, ``BEGIN``, ``COMMIT``
and ``ROLLBACK`` included, together with each store lock, clock read, hook and wake signal. The rows
left in the database file follow in a second list.

Compare the working tree with the recorded traces, or record them again::

    python tests/store_trace.py check
    python tests/store_trace.py record

Record only from a commit whose behaviour is the wanted one. A trace is never edited by hand.
"""

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass, field
from functools import cache, partial
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import FrameType, TracebackType
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "src")]

import agent_board
from _wake_recovery import RecoveryBoard
from agent_board.auth import RequestAuth
from agent_board.clock import FakeClock
from agent_board.errors import (
    AlreadyClaimed, AlreadyExists, BoardError, ClaimChanged, ClaimLost, InvalidInput, NoSession, NotAllowed, NotFound, SessionReplaced,
)
from agent_board.server import _AsgiServer
from agent_board.store import Claim, Store
from agent_board.store_grants import agent_side
from agent_board.store_identity import Session
from agent_board.store_records import Event, OpKey, Replayed, arm_op_key
from agent_board.store_repo import Repository, head
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git, init_git

CHANNEL = "#trace"
COMMIT = "abcdef0" + "0" * 33
TRACES = Path(__file__).resolve().parent / "fixtures" / "store_traces"
_PACKAGE = str(Path(agent_board.__file__).resolve().parent) + os.sep
_GIT_DATE = "2026-01-01T00:00:00+0000"
# A row lookup shared by many callers. The caller is the interesting place.
_LOOKUPS = {"_agent"}
# A set of names bound as one JSON list. Its order follows Python's string hashing, which changes per process.
_NAME_LIST = re.compile(r"(?<=json_each\(')\[[^'\[\]{}]*\"[^'\[\]{}]*\](?='\))")


def _in_name_order(match: re.Match[str]) -> str:
    return json.dumps(sorted(json.loads(match[0]), key=json.dumps))


class _Lock:
    """The store's lock, noting each time it is taken and given back."""

    def __init__(self, inner: AbstractContextManager[bool], note: Callable[[str], None]) -> None:
        self._inner, self._note = inner, note

    def __enter__(self) -> bool:
        taken = self._inner.__enter__()
        self._note("lock")
        return taken

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self._note("unlock")
        self._inner.__exit__(kind, error, trace)


@dataclass
class _Clock:
    """A store clock that notes each read."""

    inner: FakeClock
    note: Callable[[str], None]

    def now(self) -> float:
        self.note("clock")
        return self.inner.now()


def _owner_of(filename: str, name: str) -> str:
    return f"{filename.removeprefix(_PACKAGE).replace(os.sep, '/')}:{name}"


def _caller() -> str:
    """Name the package function that ran the current statement."""
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        code = frame.f_code
        if code.co_filename.startswith(_PACKAGE) and code.co_name not in _LOOKUPS:
            return _owner_of(code.co_filename, code.co_name)
        frame = frame.f_back
    return "script"


@dataclass
class Trace:
    """The ordered record of one scenario."""

    root: Path
    lines: list[str] = field(default_factory=list)
    outside: set[str] = field(default_factory=set)
    _hidden: list[tuple[str, str]] = field(default_factory=list)

    def note(self, line: str) -> None:
        self.lines.append(line)

    def watch(self, store: Store) -> None:
        """Trace every later statement, lock, clock read and claim-end hook of this store."""
        store._lock = _Lock(store._lock, self.note)  # type: ignore[assignment]
        store._clock = _Clock(store._clock, self.note)  # type: ignore[arg-type]
        store._on_claim_end = lambda claim: self.note(f"hook claim_end {claim.id}")
        store._db.set_trace_callback(lambda sql: self._statement(store._db, sql))

    def _statement(self, db: sqlite3.Connection, sql: str) -> None:
        if sql.startswith("-- "):
            return  # SQLite's own note of a trigger step. The rows show what triggers did.
        self.note("sql " + json.dumps(_NAME_LIST.sub(_in_name_order, sql)))
        if not db.in_transaction and not sql.startswith("BEGIN"):
            self.outside.add(_caller())

    def hide(self, value: str, label: str) -> None:
        """Print a value SQLite chose at random as a fixed label."""
        self._hidden.append((value, label))

    def step(self, name: str, action: Callable[[], object], *, refused: type[Exception] | None = None) -> object:
        """Run one action and note its reply, or the refusal the script expects."""
        self.note(f"== {name}")
        try:
            result = action()
        except (BoardError, Replayed) as error:
            if type(error) is not refused:
                raise
            details = {key: value for key, value in vars(error).items() if not key.startswith("_")}
            self.note(f"refused {type(error).__name__} {json.dumps(details, sort_keys=True, default=repr)}")
            return None
        if refused is not None:
            raise AssertionError(f"{name} was not refused")
        self.note(f"reply {result!r}")
        return result

    def rows(self, database: Path) -> list[str]:
        """List every row of the closed database file."""
        lines = []
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            for table in tables:
                found = db.execute(f'SELECT * FROM "{table}"').fetchall()
                if table == "channels":
                    names = [row[1] for row in db.execute("PRAGMA table_info(channels)")]
                    for row in found:
                        repo_id = dict(zip(names, row, strict=True))["repo_id"]
                        if repo_id is not None:
                            self.hide(repo_id, f"<repo-id {row[names.index('channel')]}>")
                lines.append(f"== {table} {len(found)}")
                lines += sorted(json.dumps(row) for row in found)
        return lines

    def text(self, lines: Sequence[str]) -> str:
        """Join lines, with the temporary folder and random values replaced by labels."""
        body = "\n".join(lines) + "\n"
        for value, label in [(str(self.root), "<root>"), *self._hidden]:
            body = body.replace(value, label)
        return body


@dataclass(frozen=True)
class Recorded:
    """What one scenario did, what it left behind and which functions ran SQL outside a transaction."""

    statements: str
    rows: str
    outside: frozenset[str]


@contextmanager
def _fixed() -> Iterator[None]:
    """Fix every secret, commit id and Git default that would otherwise change between runs."""
    count = 0

    def token(size: int = 32) -> str:
        nonlocal count
        count += 1
        return hashlib.sha512(b"trace %d" % count).hexdigest()[:size * 2]

    environment = {
        "GIT_AUTHOR_DATE": _GIT_DATE, "GIT_COMMITTER_DATE": _GIT_DATE,
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "init.defaultBranch", "GIT_CONFIG_VALUE_0": "main",
    }
    with patch("secrets.token_hex", token), patch("secrets.token_urlsafe", token), patch.dict(os.environ, environment):
        yield


@contextmanager
def _board(trace: Trace) -> Iterator[Store]:
    with closing(Store(trace.root / "board.sqlite", clock=FakeClock(100))) as store:
        trace.watch(store)
        try:
            yield store
        finally:
            store._db.set_trace_callback(None)


def _clock(store: Store) -> FakeClock:
    clock = store._clock.inner  # type: ignore[attr-defined]
    assert isinstance(clock, FakeClock)
    return clock


def _join_all(trace: Trace, store: Store, repository: Repository | None = None) -> dict[str, Session]:
    sessions = {}
    trace.step("bootstrap", lambda: store.bootstrap_owner("claude", channels=[CHANNEL]))
    for name, kind in [(COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude"), (REPLACEMENT, "codex"), (OBSERVER, "claude")]:
        team = None if name == COORDINATOR else "claude"
        session = trace.step(f"join {name}", partial(
            store.join, name, kind, channels=[CHANNEL], team=team, repository=repository))
        assert isinstance(session, Session)
        sessions[name] = session
    trace.step("lead", lambda: store.coordinator_take(COORDINATOR, CHANNEL))
    return sessions


def _task(trace: Trace, store: Store, brief: str, path: str) -> str:
    event = trace.step("create", lambda: store.create_task(
        COORDINATOR, CHANNEL, brief, builder=BUILDER, reviewer=REVIEWER, owned_files=[path]))
    assert isinstance(event, Event) and event.task_id is not None
    return event.task_id


def _claim(trace: Trace, store: Store, task: str, worktree: Path) -> Claim:
    claim = trace.step("claim", lambda: store.claim(BUILDER, task, worktree=worktree))
    assert isinstance(claim, Claim)
    return claim


def _write(trace: Trace) -> None:
    checkout = trace.root / "checkout"
    init_git(checkout)
    with _board(trace) as store:
        sessions = _join_all(trace, store)
        task = _task(trace, store, "Clear old tool results", "context/clear.py")
        claim = _claim(trace, store, task, checkout)
        asked = trace.step("ask", lambda: store.ask(BUILDER, task, COORDINATOR, "Per tool or overall?"))
        assert isinstance(asked, Event)
        trace.step("answer", lambda: store.answer(COORDINATOR, str(asked.data["question_id"]), "Overall"))
        trace.step("post", lambda: store.post(BUILDER, task, f"@{REVIEWER} ready soon", claim_id=claim.id))
        request = trace.step("review request", lambda: store.review_request(BUILDER, task, claim.id, COMMIT))
        assert isinstance(request, Event)
        verdict = trace.step("verdict", lambda: store.verdict(REVIEWER, task, COMMIT, "pass", "Looks right", cause=request.id))
        assert isinstance(verdict, Event)
        trace.step("close", lambda: store.mark_done(COORDINATOR, task, merged=COMMIT, cause=verdict.id))
        second = _task(trace, store, "Second change", "context/second.py")
        _claim(trace, store, second, checkout)
        trace.step("close without merge", lambda: store.close_unmerged(COORDINATOR, second, "Not needed"))
        window = sessions[BUILDER]
        _clock(store).advance(5)
        trace.step("touch_seen", lambda: store.touch_seen(window.name, window.handle, 105.0))
        trace.step("ack", lambda: store.ack_all(BUILDER))
        trace.step("failing write", lambda: store.bootstrap_owner("claude"), refused=AlreadyExists)

        def keyed(text: str) -> Event:
            key = OpKey(BUILDER, "post", "retry-1", hashlib.sha256(text.encode()).hexdigest(), render=lambda event: {"id": event.id})
            with arm_op_key(key):
                return store.post(BUILDER, task, text)

        trace.step("keyed post", lambda: keyed("Once"))
        trace.step("repeated request key", lambda: keyed("Once"), refused=Replayed)
        trace.step("request key with other content", lambda: keyed("Twice"), refused=InvalidInput)


def _thread_write(trace: Trace) -> None:
    checkout = trace.root / "checkout"
    init_git(checkout)
    with _board(trace) as store:
        _join_all(trace, store)
        task = _task(trace, store, "Clear old tool results", "context/clear.py")
        claim = _claim(trace, store, task, checkout)
        _clock(store).advance(601)
        trace.step("refused after expiry", lambda: store.review_request(BUILDER, task, claim.id, COMMIT), refused=ClaimLost)
        trace.step("refused again", lambda: store.review_request(BUILDER, task, claim.id, COMMIT), refused=ClaimLost)
        trace.step("post after expiry", lambda: store.post(BUILDER, task, "The claim ran out"))


def _read(trace: Trace) -> None:
    checkout = trace.root / "checkout"
    init_committed_git(checkout)
    repository = Repository.inspect(checkout)
    with _board(trace) as store:
        trace.step("control_lead before up", store.control_lead)
        trace.step("up", lambda: store.up("first-lead", "claude", CHANNEL, repository, branch="work"))
        for name in (BUILDER, REVIEWER):
            trace.step(f"join {name}", partial(store.join, name, "claude", channels=[CHANNEL]))
        trace.step("create", lambda: store.create_task("first-lead", CHANNEL, "Read me", builder=BUILDER))
        trace.step("control_lead", store.control_lead)
        trace.step("who", lambda: store.who(BUILDER, CHANNEL))
        trace.step("inbox_page", lambda: store.inbox_page(BUILDER, limit=1))
        trace.step("tasks", lambda: store.list_tasks(BUILDER, CHANNEL, snapshot=True))
        trace.step("refused read", lambda: store.show_event(BUILDER, "e-999"), refused=NotFound)


def _claims(trace: Trace) -> None:
    checkout = trace.root / "checkout"
    init_committed_git(checkout)
    replacement = add_worktree(checkout, trace.root / "replacement")
    third = add_worktree(checkout, trace.root / "third")
    repository = Repository.inspect(checkout)
    with _board(trace) as store:
        sessions = _join_all(trace, store, repository)
        clock = _clock(store)
        task = _task(trace, store, "Clear old tool results", "context/clear.py")
        first = _claim(trace, store, task, checkout)
        trace.step("claim held task", lambda: store.claim(REPLACEMENT, task, worktree=replacement), refused=AlreadyClaimed)
        clock.advance(60)
        trace.step("renew", lambda: store.renew(BUILDER, task, first.id))
        trace.step("claim check", lambda: store.claim_check(BUILDER, task, first.id))
        trace.step("claim status", lambda: store.claim_status(BUILDER, task, first.id))
        trace.step("nothing due", store.expire_due)
        clock.advance(601)
        trace.step("status when due", lambda: store.claim_status(BUILDER, task, first.id), refused=ClaimLost)
        trace.step("expire_due", store.expire_due)
        trace.step("renew when stale", lambda: store.renew(BUILDER, task, first.id), refused=ClaimLost)
        trace.step("takeover from the wrong claim", lambda: store.takeover(REPLACEMENT, task, replacement, from_claim="c-99"), refused=ClaimChanged)
        trace.step("takeover", lambda: store.takeover(
            REPLACEMENT, task, replacement, from_claim=first.id, base=head(checkout)))
        trace.step("replaced claim", lambda: store.claim_check(BUILDER, task, first.id), refused=ClaimLost)

        second = _task(trace, store, "Second change", "context/second.py")
        lost = _claim(trace, store, second, third)
        trace.step("reclaim a live claim", lambda: store.task_reclaim(
            BUILDER, second, third, from_claim=lost.id, proof=sessions[BUILDER]), refused=ClaimChanged)
        clock.advance(601)
        trace.step("reclaim", lambda: store.task_reclaim(BUILDER, second, third, from_claim=lost.id, proof=sessions[BUILDER]))
        trace.step("old window", lambda: store.authenticate(sessions[BUILDER]), refused=SessionReplaced)


def _wake(trace: Trace) -> None:
    board = RecoveryBoard(trace.root / "board.sqlite", "claude_channel")
    store = board.store
    with closing(store):
        trace.watch(store)
        connect = store.configure_wake_dispatch
        with patch.object(store, "configure_wake_dispatch", lambda duties, _signal: connect(duties, lambda: trace.note("signal wake"))):
            trace.step("connect projection", lambda: setattr(board, "doorbells", board.wire(store)))
        trace.step("bind", lambda: board.bind(2))
        asked = trace.step("ask", lambda: board.questions(1))
        assert isinstance(asked, list)
        trace.step("too early", board.tick)
        trace.step("dispatch", lambda: board.tick(2))
        assert len(board.notices) == 1
        trace.step("receipt", board.page)
        assert board.receipt_mark() == int(asked[0].id[2:])
        trace.step("answer", lambda: board.resolve(asked[0]))
        trace.step("after the answer", lambda: board.tick(60))
        board.clock.advance(8 * 24 * 60 * 60)
        window = board.window
        trace.step("binding expires", lambda: store.touch_seen(window.name, window.handle, board.clock.now()))
        store._db.set_trace_callback(None)


def _unconverted(trace: Trace) -> None:
    with _board(trace) as store:
        sessions = _join_all(trace, store)
        window = sessions[BUILDER]
        stranger = Session(BUILDER, window.handle, "0" * 64)
        task = _task(trace, store, "Clear old tool results", "context/clear.py")
        trace.step("list_channels", lambda: store.list_channels(BUILDER))
        trace.step("list_channels as owner", lambda: store.list_channels("owner"))
        trace.step("inbox", lambda: store.inbox(BUILDER))
        trace.step("authenticate", lambda: store.authenticate(window))
        trace.step("authenticate a stranger", lambda: store.authenticate(stranger), refused=NoSession)

        def inside() -> str:
            with store._write():
                return store.authenticate(window).name

        def held() -> str:
            with store.authenticated(window) as agent:
                return agent.name

        trace.step("authenticate inside a write", inside)
        trace.step("authenticated", held)
        trace.step("seen_snapshot", lambda: store.seen_snapshot(window.name, window.handle))
        trace.step("agent_side", lambda: agent_side(store, BUILDER))
        replacement = "replacement-owner-token"
        trace.step("owner_for_token refused", lambda: store.owner_for_token(replacement), refused=NotAllowed)
        # The first token is the first fixed secret.
        first = hashlib.sha512(b"trace 1").hexdigest()[:64]
        trace.step("rotate owner", lambda: store.rotate_owner(first, replacement))
        trace.step("owner_for_token after rotation", lambda: store.owner_for_token(replacement))
        with _AsgiServer("127.0.0.1", 0, store, RequestAuth(store, replacement), clock=_clock(store)) as service:
            for mode, once in [(None, False), ("all", True), ("directed", True), ("directed", True)]:
                trace.step(f"wait {mode}", partial(
                    service.wait, window, 0, mode=mode, show_once=once, write_page=lambda _: True))
            trace.step("post", lambda: store.post(COORDINATOR, task, f"@{BUILDER} please start"))
            trace.step("wait after a post", lambda: service.wait(
                window, 0, mode="directed", show_once=True, write_page=lambda _: True))


SCENARIOS: dict[str, Callable[[Trace], None]] = {
    "write": _write, "thread_write": _thread_write, "read": _read,
    "claims": _claims, "wake": _wake, "unconverted": _unconverted,
}


@cache
def run(name: str) -> Recorded:
    """Run one scenario on a fresh board and return its trace. Each runs once per process."""
    with TemporaryDirectory(dir="/tmp", prefix="store-trace-") as folder, _fixed():
        trace = Trace(Path(folder).resolve())
        SCENARIOS[name](trace)
        rows = trace.rows(trace.root / "board.sqlite")
        return Recorded(trace.text(trace.lines), trace.text(rows), frozenset(trace.outside))


def recorded(name: str) -> tuple[str, str]:
    """Read the committed statements and rows of one scenario."""
    return (TRACES / f"{name}.trace").read_text(), (TRACES / f"{name}.rows").read_text()


def main(arguments: Sequence[str]) -> int:
    """Check every scenario against its recorded trace, or record them all."""
    if list(arguments) not in (["check"], ["record"]):
        print("usage: store_trace.py check|record", file=sys.stderr)
        return 2
    failed = 0
    for name in SCENARIOS:
        found = run(name)
        if arguments[0] == "record":
            TRACES.mkdir(parents=True, exist_ok=True)
            (TRACES / f"{name}.trace").write_text(found.statements)
            (TRACES / f"{name}.rows").write_text(found.rows)
        same = recorded(name) == (found.statements, found.rows)
        failed += not same
        print(f"{name}: {'same' if same else 'DIFFERENT'}, {found.statements.count(chr(10))} lines, outside: {sorted(found.outside)}")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
