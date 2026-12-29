"""Records returned by the board store."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
import hashlib
from hmac import compare_digest
from dataclasses import dataclass, field
import json
import re
import sqlite3
from typing import Literal

from .store_identity import Session
from .errors import Busy, IdentityConflict, InvalidInput, NoSession, NotFound, SessionReplaced, TooLarge
from .store_common import MAX_PAGE_SIZE, _id_number, _optional_event_id, thread_subject

CloseBasis = Literal["merge_verified", "lead_recorded", "owner_signoff", "closed_unmerged"]

type EventValue = str | list[str] | float | None


@dataclass(frozen=True, slots=True)
class Claim:
    """A builder's claim and its deadline, absent while paused."""

    id: str
    task_id: str
    agent: str
    worktree: str
    lease_until: float | None


@dataclass(frozen=True, slots=True)
class Event:
    """An immutable event with its original recipients and an empty state for channel events."""

    id: str
    task_id: str | None
    type: str
    author: str | None
    state: str
    created_at: float
    cause: str | None
    data: dict[str, EventValue]
    recipients: tuple[str, ...]
    subject: str


@dataclass(frozen=True, slots=True)
class Decision:
    """An open owner decision from the task thread."""

    id: str
    event_id: str
    question: str
    recommendation: str
    options: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Question:
    """An agent question and its original ask event."""

    id: str
    event_id: str
    asker: str
    target: str
    question: str


@dataclass(frozen=True, slots=True)
class AnsweredQuestion(Question):
    """A task question paired with its recorded answer."""

    answer_event_id: str
    answerer: str
    answer: str


@dataclass(frozen=True, slots=True)
class MoveInfo:
    """The latest move identifier and its recorded assignments and continuation."""

    id: str
    data: dict[str, EventValue]


@dataclass(frozen=True, slots=True)
class MoveSnapshot:
    """The assignment a lead observed before requesting a move."""

    state: str
    claim_id: str | None
    team: str | None
    last_move_id: str | None


@dataclass(frozen=True, slots=True)
class Handoff:
    """Current task state and the information needed by the next agent."""

    task_id: str
    channel: str
    state: str
    builder: str | None
    reviewer: str | None
    worktree: str | None
    coordinator: str | None
    next_to_act: str | None
    review_commit: str | None
    merged_commit: str | None
    review_request_id: str | None
    current_verdict: Event | None
    open_findings: tuple[Event, ...]
    open_decisions: tuple[Decision, ...]
    open_questions: tuple[Question, ...]
    owned_files: tuple[str, ...]
    unread_count: int
    claim_id: str | None = None
    team: str | None = None
    group: str | None = None
    git_dir: str | None = None
    repo: str | None = None
    branch: str | None = None
    release_base: str | None = None
    release_event: str | None = None
    claim_cause: str | None = None
    claim_base: str | None = None
    previous_claim: str | None = None
    claim_generated: bool = False
    reclaimed_from: str | None = None
    findings_rounds: int = 0
    last_move: MoveInfo | None = None
    grants: tuple[str, ...] = ()
    close_basis: CloseBasis | None = None
    signoff_recorded_by: str | None = None
    answered_questions: tuple[AnsweredQuestion, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskSummary:
    """A task's current state and display fields for a channel listing."""

    id: str
    title: str
    state: str
    builder: str | None
    reviewer: str | None
    team: str | None = field(default=None, kw_only=True)
    group: str | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class TaskOverview(TaskSummary):
    """A task summary with counts of outstanding questions and decisions."""

    open_questions: int
    open_decisions: int
    findings_rounds: int = 0


# The v3 store interface keeps its public event names until the lifecycle API changes.
_STORED_TYPES = {"state.stale": "claim.stale", "takeover": "claim.taken_over"}
_PUBLIC_TYPES = {stored: public for public, stored in _STORED_TYPES.items()}


def stored_event_type(public: str) -> str:
    """Return the durable v4 type used in both the log and replay keys."""
    return _STORED_TYPES.get(public, public)


def same_commit(recorded: EventValue, commit: str) -> bool:
    """Compare a stored commit with its normalized request spelling."""
    return isinstance(recorded, str) and recorded.lower() == commit


def read_events(db: sqlite3.Connection, numbers: Sequence[int]) -> list[Event]:
    """Hydrate a bounded set of events in the caller's requested order."""
    if not numbers:
        return []
    requested = json.dumps(numbers)
    rows = {row["id"]: row for row in db.execute(
        """SELECT e.*, t.kind FROM events e JOIN threads t ON t.id=e.thread_id
           WHERE e.id IN (SELECT value FROM json_each(?))""", (requested,),
    )}
    recipients: dict[int, list[str]] = {}
    for item in db.execute(
        """SELECT event_id, agent FROM inbox WHERE handover = 0
           AND event_id IN (SELECT value FROM json_each(?)) ORDER BY event_id, agent""", (requested,),
    ):
        recipients.setdefault(item["event_id"], []).append(item["agent"])
    events = []
    for number in numbers:
        row = rows.get(number)
        if row is None:
            raise NotFound("Unknown event", why="unknown_event")
        events.append(Event(
            f"e-{number}", f"T{row['thread_id']}" if row["kind"] == "task" else None,
            _PUBLIC_TYPES.get(row["type"], row["type"]), row["author"], row["state"], row["created_at"],
            _optional_event_id(row["cause"]), json.loads(row["data"]), tuple(recipients.get(number, ())),
            thread_subject(row["kind"], row["thread_id"]),
        ))
    return events


@dataclass(frozen=True, slots=True)
class Provenance:
    """How an event reached the board: ``cli``, ``mcp``, ``system`` or ``unknown`` (written before v14)."""

    via: str
    connection: str | None


VIA = frozenset({"cli", "mcp", "system", "unknown"})
_CONNECTION_ID = re.compile(r"c-[0-9a-f]{12}")
_PROVENANCE: ContextVar[Provenance | None] = ContextVar("event_provenance", default=None)


def bind_provenance(value: Provenance) -> Token[Provenance | None]:
    """Set the transport for events written by this request; reset the token in ``finally``."""
    if value.via not in VIA or (value.connection is not None and (
            value.via != "mcp" or _CONNECTION_ID.fullmatch(value.connection) is None)):
        raise InvalidInput()
    return _PROVENANCE.set(value)


def reset_provenance(token: Token[Provenance | None]) -> None:
    """Restore the transport that was current before ``bind_provenance``."""
    _PROVENANCE.reset(token)


def current_provenance(author: str | None) -> Provenance:
    """Return what to record for a new event: authorless events are system, else the request's transport."""
    if author is None:
        return Provenance("system", None)
    return _PROVENANCE.get() or Provenance("unknown", None)


def read_provenance(db: sqlite3.Connection, numbers: Sequence[int]) -> dict[str, Provenance]:
    """Return the recorded transport of a bounded set of events, keyed by public event id."""
    if len(numbers) > MAX_PAGE_SIZE:
        raise TooLarge("Too many items", limit=MAX_PAGE_SIZE)
    rows = db.execute(
        "SELECT id, via, connection FROM events WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (json.dumps(list(numbers)),),
    )
    return {f"e-{row[0]}": Provenance(row[1], row[2]) for row in rows}


@dataclass(slots=True)
class OpKey:
    """An operation key armed for one request: the stable actor name, the operation and a digest of its arguments.

    ``actor`` is the agent name (never the handle); a first join has none and uses ``""``.
    ``proof`` lets a join or resume replay check the caller holds the original credential.
    The Store fills ``result`` while the operation's transaction is open.
    """

    actor: str
    op: str
    key: str
    digest: str
    proof: Session | None = None
    render: Callable[[Event], dict[str, object]] | None = None
    # Asked again before a replay names the session that a resume made: what allowed it may have changed.
    allowed: Callable[[sqlite3.Connection], None] | None = None
    checked: bool = False
    result: dict[str, object] | None = None
    event_id: int | None = None


# Operation keys replay for a day; under pressure new keys are refused, never evicted early.
OP_KEY_SECONDS = 24 * 3600
MAX_OP_KEYS = 10_000
_OP_KEY_PRUNE_BATCH = 256
_SECRET = re.compile(r"[0-9a-f]{64}")
_OP_KEY: ContextVar[OpKey | None] = ContextVar("op_key", default=None)


class Replayed(Exception):
    """The armed operation key already produced this result; nothing was written."""

    def __init__(self, result: dict[str, object]) -> None:
        super().__init__("replayed")
        self.result = result


@contextmanager
def arm_op_key(op_key: OpKey | None) -> Iterator[None]:
    """Arm an operation key for the next Store write transaction on this thread."""
    if op_key is None:
        yield
        return
    token = _OP_KEY.set(op_key)
    try:
        yield
    finally:
        _OP_KEY.reset(token)


def op_key_begin(db: sqlite3.Connection, now: float, authenticate: Callable[[Session], object]) -> OpKey | None:
    """At the start of the armed write: replay or refuse a used key, else claim it for this transaction."""
    op = _OP_KEY.get()
    if op is None or op.checked:
        return None
    op.checked = True
    db.execute(
        "DELETE FROM op_keys WHERE rowid IN (SELECT rowid FROM op_keys WHERE created_at <= ? ORDER BY created_at LIMIT ?)",
        (now - OP_KEY_SECONDS, _OP_KEY_PRUNE_BATCH),
    )
    scope = (op.actor, op.op, op.key)
    row = db.execute("SELECT digest, result_json, created_at FROM op_keys WHERE actor=? AND op=? AND key=?", scope).fetchone()
    if row is not None and row["created_at"] <= now - OP_KEY_SECONDS:
        db.execute("DELETE FROM op_keys WHERE actor=? AND op=? AND key=?", scope)
        row = None
    if row is None:
        if db.execute("SELECT count(*) FROM op_keys").fetchone()[0] >= MAX_OP_KEYS:
            raise Busy(reason="limit_reached")
        return op
    if not compare_digest(row["digest"], op.digest):
        raise InvalidInput(reason="op_key_reused")
    result = json.loads(row["result_json"])
    if op.op in {"post", "ask"}:
        raise Replayed(result)
    # A join or resume replay names an agent. Only the original caller's credential may see it.
    if op.op == "join" and op.proof is not None:
        authenticate(op.proof)
    if op.op == "resume":
        proof = op.proof
        if proof is None or not _SECRET.fullmatch(proof.secret) or result.get("name") != proof.name or not db.execute(
            "SELECT 1 FROM sessions WHERE name=? AND handle=? AND secret_hash=?",
            (proof.name, proof.handle, hashlib.sha256(bytes.fromhex(proof.secret)).hexdigest()),
        ).fetchone():
            raise NoSession()
        if op.allowed is not None:
            op.allowed(db)
        raise SessionReplaced(reason="rotated", name=result["name"], handle=result["handle"])
    raise IdentityConflict(reason="join_reply_lost", name=result["name"])


def note_event(actor: str, event: Event) -> None:
    """Record the result event of an armed post or ask while its transaction is open."""
    op = _OP_KEY.get()
    if op is not None and op.checked and op.result is None and op.render is not None and op.actor == actor:
        op.result, op.event_id = op.render(event), _id_number(event.id, "e-")


def note_session(session: Session) -> None:
    """Record an armed join or resume result: never the secret; a rotation also keeps the new lookup key."""
    op = _OP_KEY.get()
    if op is not None and op.checked and op.result is None and op.op in {"join", "resume"}:
        op.result = {"name": session.name, "handle": session.handle} if op.op == "resume" else {"name": session.name}


def op_key_commit(db: sqlite3.Connection, op: OpKey, now: float) -> None:
    """Store the key with its result in the operation's own transaction, if the operation produced one."""
    if op.result is not None:
        db.execute(
            "INSERT INTO op_keys(actor, op, key, digest, event_id, result_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (op.actor, op.op, op.key, op.digest, op.event_id, json.dumps(op.result, separators=(",", ":")), now),
        )


@dataclass(frozen=True)
class Startup:
    """Public channel binding and the caller's newly issued window, when applicable."""

    name: str
    channel: str
    branch: str
    room_id: str
    lead: str
    session: Session | None = field(repr=False)


@dataclass(frozen=True)
class PickupRow:
    """One open request obligation with its current channel-scoped target."""

    request: str
    kind: str
    subject: str
    target: str | None
    stage: int
    armed_at: float
    paused: bool
    slot: int
