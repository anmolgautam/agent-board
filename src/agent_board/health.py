"""What does not work and what waits for the owner, decided in one place for the page and for `board status`.

A problem is an agent without a sign of life while work waits for it, or a wake that has run out. An agent that lives
is never a problem, however long its work takes. What the board cannot know now is `capped` or None, never "well".
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import inf
import sqlite3
from typing import Literal

from . import next_steps
from .board_policy import BoardPolicyContext, resolve_board_policy
from .health_read import (
    DETACHED, Duty, OwnerTasks, Project, ThreadKind, WakeRuntime, WakeView, Work, read_duties, read_memberships, read_owner_tasks,
    read_people, read_projects, read_wakes, wake_view,
)
from .next_steps import Chat, Fix, app_label
from .presence import idle_without_wait
from .store_common import thread_subject
from .store_presence import PresenceActivity, _status
from .store_threads import BoardScope
from .store_wake_hold import ASKS
from .wake_methods import KINDS as WAKE_KINDS

# A listener is back in a wait within half a minute of a restart. Before that, nobody can be called silent.
RESTART_SECONDS = 60
_DAY = 86_400
_NOBODY_SEEN = PresenceActivity({}, {}, {}, 0.0)

Reach = Literal["not_reachable", "no_answer", "not_listening", "chat_ended"]


@dataclass(frozen=True, slots=True)
class Unreachable:
    """An agent that owes work in one project and shows no sign of life, with the oldest work that waited too long."""

    agent: str
    app: str
    project: str
    state: Reach
    work: Work
    thread_kind: ThreadKind
    thread_id: int
    since: float
    picked_up_at: float | None
    last_seen_at: float | None
    helper_of: str | None
    more: int
    fix: Fix

    @property
    def subject(self) -> str:
        """The public id of the task, document or room."""
        return thread_subject(self.thread_kind, self.thread_id)


@dataclass(frozen=True, slots=True)
class EndingWake:
    """A wake that ran out in the last week, or that runs out within a day."""

    agent: str
    app: str
    project: str
    ends_at: float
    over: bool
    fix: Fix


@dataclass(frozen=True, slots=True)
class WakeRequest:
    """A wake request that the owner's approval can still finish."""

    agent: str
    asked_at: float
    fix: Fix


@dataclass(frozen=True, slots=True)
class Health:
    """What one project, or all visible ones together, need from the owner now."""

    tasks: OwnerTasks = field(default_factory=OwnerTasks)
    requests: tuple[WakeRequest, ...] = ()
    unreachable: tuple[Unreachable, ...] = ()
    wakes: tuple[EndingWake, ...] = ()
    # Part of the facts is not known now, so every count is "at least this many".
    capped: bool = False
    # Every agent's work was read, and only these agents may still be listening.
    complete: bool = True
    unsure: frozenset[str] = frozenset()

    @property
    def over(self) -> int:
        """How many wakes have run out."""
        return sum(wake.over for wake in self.wakes)

    @property
    def problems(self) -> int:
        """What does not work. A wake that still runs, a merge or a question is not among them."""
        return len(self.unreachable) + self.over

    @property
    def needs_you(self) -> int:
        """Everything that waits for the owner."""
        return self.tasks.decisions + self.tasks.merges + len(self.requests) + len(self.unreachable) + len(self.wakes)

    def item(self, agent: str) -> Unreachable | None:
        """Return the agent's entry among the unreachable."""
        return next((item for item in self.unreachable if item.agent == agent), None)

    def needs(self, agent: str) -> bool | None:
        """Whether this agent stands among the unreachable, or None when the board cannot say now."""
        if self.item(agent) is not None:
            return True
        return False if self.complete and agent not in self.unsure else None


@dataclass(frozen=True, slots=True)
class _Person:
    """One agent in one project, with its last sign of life and its wake."""

    chat: Chat
    kind: str
    parent: str | None
    live: bool
    seen: float | None
    silence: float
    wake: WakeView | None

    @property
    def startable(self) -> bool:
        """Whether the board can start this agent in this project now."""
        return self.wake is not None and self.wake.works

    @property
    def cause(self) -> str | None:
        """What keeps the board from starting this agent now, when there is more to say than that its wake is off."""
        return None if self.wake is None else self.wake.cause


class _People:
    """The agents of one answer, judged once each."""

    def __init__(
        self, rows: Mapping[tuple[str, str], sqlite3.Row], now: float, activity: PresenceActivity, wake: WakeRuntime,
    ) -> None:
        self._rows, self._now, self._activity, self._wake = rows, now, activity, wake
        self._known: dict[tuple[str, str], _Person] = {}
        self._quiet_after = resolve_board_policy(BoardPolicyContext()).quiet_after_seconds

    def find(self, project: str, name: str | None) -> _Person | None:
        key = (project, name or "")
        row = self._rows.get(key)
        if row is None:
            return None
        if key not in self._known:
            self._known[key] = self._judge(row)
        return self._known[key]

    def _judge(self, row: sqlite3.Row) -> _Person:
        name, handle, now, activity = row["agent"], row["handle"], self._now, self._activity
        _, _, _, seen, _ = _status(name, handle, None, row["last_seen"], now, self._quiet_after, activity)
        silence = inf if handle is None else 0.0
        if handle is not None:
            # None means that the chat listens now. A wait that ended is a sign of life too.
            idle = idle_without_wait(
                live_handle=handle, monotonic_now=activity.monotonic_now, wall_now=now, floor=-inf,
                ticket=activity.waits.get(name), last_wait=activity.recent.get(name), listened=activity.listened.get(name),
            )
            if idle is not None:
                silence = min(idle, inf if seen is None else max(0.0, now - seen))
        view = wake_view(row, self._wake, now, (row["channel"],))
        if view is not None and view.ran_at is not None:
            silence = min(silence, max(0.0, now - view.ran_at))
        return _Person(
            Chat(name, app_label(row["kind"], row["tool_name"])), row["kind"], row["joined_by"], handle is not None, seen, silence,
            view,
        )

    def top_parent(self, project: str, person: _Person) -> _Person | None:
        """Return the agent that runs this helper. It is the outermost one, because it gets the helper's messages."""
        top, seen = None, {person.chat.agent}
        while person.parent is not None and person.parent not in seen:
            above = self.find(project, person.parent)
            if above is None:
                break
            seen.add(above.chat.agent)
            top = person = above
        return top


def read_health(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, now: float,
    activity: PresenceActivity | None = None, wake: WakeRuntime = DETACHED,
) -> dict[str, Health]:
    """Judge every visible project, or the one asked for, in the caller's read snapshot."""
    projects = read_projects(db, scope, board)
    if not projects:
        return {}
    duties, duties_read = read_duties(db, scope, board, now)
    wakes, wakes_read = read_wakes(db, scope, board, now, wake.codex_available)
    tasks = read_owner_tasks(db, scope, board)
    owed: dict[str, dict[str, list[Duty]]] = {}
    for duty in duties:
        owed.setdefault(duty.project, {}).setdefault(duty.agent, []).append(duty)
    wanted = {(duty.project, duty.agent) for duty in duties}
    wanted |= {(project.name, project.lead) for project in projects if project.lead is not None and project.name in owed}
    seen = activity or _NOBODY_SEEN
    people = _People(read_people(db, wanted), now, seen, wake)
    starting = seen.started_at is not None and now - seen.started_at < RESTART_SECONDS
    bindings: dict[str, list[sqlite3.Row]] = {}
    for row in wakes:
        bindings.setdefault(row["channel"], []).append(row)
    result = {}
    for project in projects:
        name = project.name
        found, unsure = _unreachable(project, owed.get(name, {}), people, now, starting)
        lost = {item.agent for item in found}
        requests, ending = _wakes(name, (row for row in bindings.get(name, []) if row["agent"] not in lost), wake, now)
        complete = duties_read(name)
        result[name] = Health(
            tasks.get(name, OwnerTasks()), requests, found, ending, capped=bool(unsure) or not complete or not wakes_read(name),
            complete=complete, unsure=unsure,
        )
    return result


def next_step(agent: str, kind: str, tool: str | None, wake: WakeView | None) -> Fix | None:
    """Say how an agent without waiting work, that does not listen now, can receive work. None: the board can start it."""
    return next_steps.reachable_again(Chat(agent, app_label(kind, tool)), kind, wake or WakeView("off"))


def helper_steps(
    db: sqlite3.Connection, scope: BoardScope, board: str | None, helpers: Sequence[str], now: float,
    activity: PresenceActivity | None = None, wake: WakeRuntime = DETACHED,
) -> dict[str, Fix]:
    """Name the helpers whose parent cannot receive their work in any of these projects, and what to do."""
    pairs = read_memberships(db, scope, board, helpers) if helpers else []
    people = _People(read_people(db, pairs), now, activity or _NOBODY_SEEN, wake)
    steps: dict[str, Fix] = {}
    reached = set()
    for project, helper in pairs:
        person = people.find(project, helper)
        parent = None if person is None else people.top_parent(project, person)
        if parent is not None and _reached(parent):
            reached.add(helper)
        elif parent is not None:
            steps.setdefault(helper, next_steps.reach_parent(parent.chat, parent.cause))
    return {helper: step for helper, step in steps.items() if helper not in reached}


def together(parts: Iterable[Health]) -> Health:
    """Add projects up. A wake request or a wake that stands in several of them counts once."""
    healths = list(parts)
    unreachable = sorted((item for part in healths for item in part.unreachable), key=_age)
    approving = {item.agent for item in unreachable if item.fix.kind == "run"}
    requests = {item.agent: item for part in healths for item in part.requests if item.agent not in approving}
    wakes = {item.agent: item for part in healths for item in part.wakes}
    return Health(
        OwnerTasks(sum(part.tasks.decisions for part in healths), sum(part.tasks.merges for part in healths)),
        tuple(sorted(requests.values(), key=lambda item: (-item.asked_at, item.agent))), tuple(unreachable),
        tuple(sorted(wakes.values(), key=_end)), any(part.capped for part in healths), all(part.complete for part in healths),
        frozenset().union(*(part.unsure for part in healths)),
    )


def _age(item: Unreachable) -> tuple[float, str, str]:
    return item.since, item.project, item.agent


def _end(item: EndingWake) -> tuple[bool, float, str]:
    return not item.over, item.ends_at, item.agent


def _late(duty: Duty, silence: float, now: float) -> bool:
    """Whether this work has waited too long for an agent that has been silent for so long."""
    policy = resolve_board_policy(BoardPolicyContext())
    if duty.picked_up_at is None:
        return min(silence, now - duty.sent_at) >= policy.not_listening_after_seconds
    return min(silence, now - duty.picked_up_at) >= policy.escalation_seconds[1]


def _held_up(duty: Duty, chat: _Person) -> bool:
    """Whether new work waits only because a person has to act in this chat now. Then its silence says nothing."""
    return duty.picked_up_at is None and chat.cause == ASKS


def _unreachable(
    project: Project, owed: Mapping[str, Sequence[Duty]], people: _People, now: float, starting: bool,
) -> tuple[tuple[Unreachable, ...], frozenset[str]]:
    """List the agents without a sign of life, and those that may still be listening because the server just started."""
    found, unsure = [], set()
    for agent, duties in owed.items():
        person = people.find(project.name, agent)
        if person is None:
            continue
        parent = people.top_parent(project.name, person)
        late = [
            duty for duty in duties
            if _held_up(duty, parent or person)
            or (_late(duty, person.silence, now) and (parent is None or _late(duty, parent.silence, now)))
        ]
        if not late:
            continue
        if starting and (person.live or (parent is not None and parent.live)):
            unsure.add(agent)
            continue
        found.append(_item(project, person, parent, min(late, key=lambda duty: duty.sent_at), len(duties) - 1, people))
    return tuple(sorted(found, key=_age)), frozenset(unsure)


def _item(project: Project, person: _Person, parent: _Person | None, duty: Duty, more: int, people: _People) -> Unreachable:
    gone = person.wake is not None and person.wake.chat_gone
    state: Reach = "not_reachable"
    if gone:
        state = "chat_ended"
    elif person.kind not in WAKE_KINDS:
        state = "not_listening"
    elif person.startable:
        state = "no_answer"
    asked = parent or person
    case = next_steps.Case(
        person.chat, project.name, duty.work, thread_subject(duty.thread_kind, duty.thread_id), asked.kind in WAKE_KINDS,
        person.wake is not None and person.wake.state == "pending", gone, asked.silence >= _DAY,
        parent.chat if parent is not None else None, _lead(project, people), asked.cause,
    )
    return Unreachable(
        person.chat.agent, person.chat.app, project.name, state, duty.work, duty.thread_kind, duty.thread_id, duty.sent_at,
        duty.picked_up_at, person.seen, parent.chat.agent if parent is not None else None, more, next_steps.reach(case),
    )


def _reached(person: _Person) -> bool:
    """Whether this agent shows life, or the board can start it."""
    return person.startable or person.silence < resolve_board_policy(BoardPolicyContext()).not_listening_after_seconds


def _lead(project: Project, people: _People) -> next_steps.Lead:
    lead = people.find(project.name, project.lead)
    if lead is None:
        return next_steps.Lead(None)
    return next_steps.Lead(
        lead.chat, reached=_reached(lead), chat_gone=lead.wake is not None and lead.wake.chat_gone,
        replaceable=not project.control, cause=lead.cause,
    )


def _wakes(
    project: str, rows: Iterable[sqlite3.Row], wake: WakeRuntime, now: float,
) -> tuple[tuple[WakeRequest, ...], tuple[EndingWake, ...]]:
    requests, ending = [], []
    for row in rows:
        chat = Chat(row["agent"], app_label(row["kind"], row["tool_name"]))
        view = wake_view(row, wake, now, (project,))
        if row["wake_state"] == "verified":
            ends = row["wake_expires_at"]
            over = ends <= now
            fix = next_steps.ended_wake(chat, row["kind"]) if over else next_steps.ending_wake(chat, None if view is None else view.cause)
            ending.append(EndingWake(chat.agent, chat.app, project, ends, over, fix))
        elif view is not None and view.state == "pending":
            requests.append(WakeRequest(chat.agent, row["set_at"], next_steps.approve(chat.agent)))
    return tuple(requests), tuple(sorted(ending, key=_end))
