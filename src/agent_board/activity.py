"""What an agent is doing now on a task, derived from claims, suite slots and review pickups.

The board stores no free-text activity: every phrase here comes from data it already holds.
`derive` is pure; `read_activity` gathers the facts for a bounded page of tasks in a few batched reads.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import sqlite3
from typing import Literal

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
    """One indexed lookup per task: lease end, review commit, newest claim time, newest review pickup time."""
    rows = db.execute("""
        SELECT t.id, c.lease_until, t.review_commit,
               (SELECT MAX(e.created_at) FROM events e WHERE e.thread_id = t.id AND e.type = 'claim') AS claimed_at,
               (SELECT p.closed_at FROM pickups p WHERE p.thread_id = t.id AND p.kind = 'review' AND p.slot = 0
                  AND p.closed_reason = 'picked' AND p.id = (
                    SELECT MAX(q.id) FROM pickups q WHERE q.thread_id = t.id AND q.kind = 'review' AND q.slot = 0
                  )) AS picked_at
        FROM tasks t LEFT JOIN claims c ON c.task_id = t.id AND c.superseded = 0
        WHERE t.id IN (SELECT value FROM json_each(?))
    """, (ids,))
    return {row[0]: _TaskFacts(row[1], row[2], row[3], row[4]) for row in rows}


def _slot_use(db: sqlite3.Connection, agents: str) -> Mapping[str, SlotUse]:
    """Each named agent's slot ticket, preferring a held one. A queued ticket has no start time."""
    rows = db.execute("""
        SELECT s.agent, s.name, s.held, (
            SELECT MAX(e.created_at) FROM events e
            WHERE e.type = 'slot.take' AND json_extract(e.data, '$.slot') = s.name
              AND json_extract(e.data, '$.holder') = s.agent
        ) AS taken
        FROM slot_tickets s WHERE s.agent IN (SELECT value FROM json_each(?)) ORDER BY s.held, s.id
    """, (agents,))
    use: dict[str, SlotUse] = {}
    for row in rows:
        use[row["agent"]] = SlotUse(row["name"], bool(row["held"]), row["taken"] if row["held"] else None)
    return use
