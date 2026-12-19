"""Records returned by the board store."""

from collections.abc import Callable, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
import json
import re
import sqlite3
from typing import Literal

from .store_identity import Session
from .errors import InvalidInput, NotFound, TooLarge
from .store_common import MAX_PAGE_SIZE, _optional_event_id, thread_subject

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
    checked: bool = False
    result: dict[str, object] | None = None
    event_id: int | None = None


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
