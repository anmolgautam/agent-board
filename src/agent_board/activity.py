"""What an agent is doing now on a task, derived from claims, suite slots and review pickups.

The board stores no free-text activity: every phrase here comes from data it already holds.
`derive` is pure; `read_activity` gathers the facts for a bounded page of tasks in a few batched reads.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import sqlite3
from typing import Literal

from .health_read import PICKED_UP_AT
from .store import LEASE_SECONDS

Freshness = Literal["active", "waiting", "quiet"]
Source = Literal["slot", "review", "run", "claim"]
Role = Literal["builder", "reviewer"]

#: A claim renewed this recently (the lease start is `lease_until - LEASE_SECONDS`) counts as a running command.
LEASE_RENEWED_WITHIN = 120
SHORT_SHA = 7


@dataclass(frozen=True, slots=True)
class SlotUse:
    """The agent's ticket on a named slot: held, or queued behind the holder."""

    name: str
    held: bool
    since: float | None


@dataclass(frozen=True, slots=True)
class Facts:
    """Everything `derive` needs about one agent on one task."""

    agent: str
    role: Role
    state: str
    lease_until: float | None
    since: float | None
    slot: SlotUse | None
    review_commit: str | None
    review_picked_at: float | None


@dataclass(frozen=True, slots=True)
class Activity:
    """One live phrase. `since` is absent when the agent is quiet."""

    agent: str
    phrase: str
    source: Source
    freshness: Freshness
    since: float | None


def _slot_activity(facts: Facts, slot: SlotUse) -> Activity:
    if not slot.held:
        return Activity(facts.agent, f"waiting for {'suite' if slot.name == 'suite' else slot.name}", "slot", "waiting", slot.since)
    return Activity(facts.agent, "running the suite" if slot.name == "suite" else f"running {slot.name}", "slot", "active", slot.since)


def derive(facts: Facts, now: float) -> Activity | None:
    """Pick the one phrase for this agent on this task, or None when nothing is live."""
    builder_live = facts.role == "builder" and facts.state in ("building", "fixing")
    if facts.role == "builder" and facts.state == "stale":
        return Activity(facts.agent, "quiet", "claim", "quiet", None)
    reviewing = facts.role == "reviewer" and facts.state == "in_review"
    if facts.slot is not None and (builder_live or reviewing):
        return _slot_activity(facts, facts.slot)
    if reviewing:
        if facts.review_commit is None or facts.review_picked_at is None:
            return None
        return Activity(facts.agent, f"reviewing {facts.review_commit[:SHORT_SHA]}", "review", "active", facts.review_picked_at)
    if not builder_live:
        return None
    if facts.lease_until is not None:
        renewed = facts.lease_until - LEASE_SECONDS
        if now - renewed <= LEASE_RENEWED_WITHIN:
            return Activity(facts.agent, "running a command", "run", "active", renewed)
    return Activity(facts.agent, facts.state, "claim", "active", facts.since)


@dataclass(frozen=True, slots=True)
class TaskRow:
    """The columns of a task row that the batched read needs."""

    task_id: int
    state: str
    builder: str | None
    reviewer: str | None


def read_activity(db: sqlite3.Connection, rows: Sequence[TaskRow], now: float) -> dict[int, list[Activity]]:
    """Derive at most one builder and one reviewer activity per task, in two reads for the whole page."""
    live = [row for row in rows if row.state in ("building", "fixing", "stale", "in_review")]
    if not live:
        return {}
    ids = json.dumps([row.task_id for row in live])
    agents = json.dumps(sorted({name for row in live for name in (row.builder, row.reviewer) if name}))
    known = _task_facts(db, ids)
    slots = _slot_use(db, agents)
    result: dict[int, list[Activity]] = {}
    for row in live:
        found: list[Activity] = []
        pairs: tuple[tuple[Role, str | None], ...] = (("builder", row.builder), ("reviewer", row.reviewer))
        for role, agent in pairs:
            if agent is None:
                continue
            fact = known.get(row.task_id, _TaskFacts(None, None, None, None))
            activity = derive(Facts(
                agent=agent, role=role, state=row.state,
                lease_until=fact.lease_until if role == "builder" else None,
                since=fact.claimed_at, slot=slots.get(agent),
                review_commit=fact.review_commit, review_picked_at=fact.picked_at,
            ), now)
            if activity is not None:
                found.append(activity)
        if found:
            result[row.task_id] = found
    return result


@dataclass(frozen=True, slots=True)
class _TaskFacts:
    lease_until: float | None
    review_commit: str | None
    claimed_at: float | None
    picked_at: float | None


def _task_facts(db: sqlite3.Connection, ids: str) -> Mapping[int, _TaskFacts]:
    """One indexed lookup per task: lease end, review commit, newest claim time, and when the reviewer picked up the open request."""
    rows = db.execute(f"""
        SELECT t.id, c.lease_until, t.review_commit,
               (SELECT MAX(e.created_at) FROM events e WHERE e.thread_id = t.id AND e.type = 'claim') AS claimed_at,
               {PICKED_UP_AT.format(request="t.review_request_id", agent="t.reviewer")} AS picked_at
        FROM tasks t LEFT JOIN claims c ON c.task_id = t.id AND c.superseded = 0
        WHERE t.id IN (SELECT value FROM json_each(?))
    """, (ids,))  # noqa: S608 - Fixed column names in a fixed fragment.
    return {row[0]: _TaskFacts(row[1], row[2], row[3], row[4]) for row in rows}


_LAST_SLOT_EVENT = """SELECT type, created_at FROM events
    WHERE type IN ('slot.take','slot.release','slot.expire')
    AND json_extract(data,'$.slot')=? AND json_extract(data,'$.holder')=?
    ORDER BY id DESC LIMIT 1"""


def _slot_use(db: sqlite3.Connection, agents: str) -> Mapping[str, SlotUse]:
    """Each named agent's slot ticket, preferring a held one. A queued ticket has no start time.

    A held ticket's start is its holder's newest slot event when that is the take; the query matches the
    `slot_holder_history` index, and a slot has one holder, so it runs once per held ticket on the page.
    """
    rows = db.execute(
        "SELECT agent, name, held FROM slot_tickets WHERE agent IN (SELECT value FROM json_each(?)) ORDER BY held, id",
        (agents,),
    ).fetchall()
    use: dict[str, SlotUse] = {}
    for row in rows:
        since = None
        if row["held"]:
            last = db.execute(_LAST_SLOT_EVENT, (row["name"], row["agent"])).fetchone()
            since = last["created_at"] if last is not None and last["type"] == "slot.take" else None
        use[row["agent"]] = SlotUse(row["name"], bool(row["held"]), since)
    return use
