"""Answer `board status`: the facts of the page for one caller, without the title of any task."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from .errors import InvalidInput
from .health import EndingWake, Health, Unreachable, read_health, together
from .health_read import count_agents
from .next_steps import Fix
from .server_presence import snapshot_activity, wake_runtime
from .store_threads import AllBoards, BoardScope, Boards

if TYPE_CHECKING:
    from .store_identity import Session
    from .server import BoardService
    from .store import Agent

ITEM_LIMIT = 10
PROJECT_LIMIT = 100


def for_owner(board: "BoardService", _host: "Agent", values: dict[str, object]) -> dict[str, object]:
    """Report on every project to the owner's terminal."""
    if values:
        raise InvalidInput()
    return _report(board, AllBoards(), "all")


def for_agent(board: "BoardService", proof: "Session", query: Mapping[str, str]) -> dict[str, object]:
    """Report on the agent's own projects. No other project is named or counted."""
    if query:
        raise InvalidInput()
    with board.store.authenticated(proof) as agent:
        observation = board.capture_seen(agent.name, proof.handle)
    board.record_seen(observation)
    with board.store.authenticated(proof) as agent:
        # No write can come between the projects and the facts, so an agent that just left a project hears nothing of it.
        return _report(board, Boards(frozenset(agent.channels)), "own")


def _report(board: "BoardService", scope: BoardScope, name: str) -> dict[str, object]:
    activity, wake = snapshot_activity(board), wake_runtime(board)
    with board.store._read() as now:
        projects = read_health(board.store._db, scope, None, now, activity, wake)
        agents = count_agents(board.store._db, scope)
    total = together(projects.values())
    # A long list keeps the projects that need something, and those that nobody can speak for now.
    kept = sorted(projects, key=lambda project: (_quiet(projects[project]), project))[:PROJECT_LIMIT]
    waiting = [project for project in projects if _for_you(projects[project])]
    return {
        "version": board.version, "scope": name,
        "problems": {"count": total.problems, "capped": total.capped},
        "needs_you": {"count": total.needs_you, "capped": total.capped},
        "projects": [
            {"id": project, "needs_you": {"count": projects[project].needs_you, "capped": projects[project].capped}}
            for project in sorted(kept)
        ],
        "projects_more": len(projects) - len(kept),
        "agents": agents,
        "unreachable": {"count": len(total.unreachable), "items": [_agent(item) for item in total.unreachable[:ITEM_LIMIT]]},
        "wakes": {"count": len(total.wakes), "over": total.over, "items": [_wake(item) for item in total.wakes[:ITEM_LIMIT]]},
        "for_you": [{"board": project, **_for_you(projects[project])} for project in waiting[:ITEM_LIMIT]],
        "for_you_more": max(0, len(waiting) - ITEM_LIMIT),
    }


def _quiet(health: Health) -> bool:
    return health.needs_you == 0 and not health.capped


def _for_you(health: Health) -> dict[str, int]:
    """Count what waits for the owner without being a problem, or nothing."""
    counts = {"merges": health.tasks.merges, "decisions": health.tasks.decisions, "wake_requests": len(health.requests)}
    return counts if any(counts.values()) else {}


def _agent(item: Unreachable) -> dict[str, object]:
    return {
        "agent": item.agent, "app": item.app, "board": item.project, "state": item.state, "work": item.work,
        "subject": {"kind": item.thread_kind, "id": item.subject}, "since": _time(item.since),
        "picked_up_at": _time(item.picked_up_at), "last_seen_at": _time(item.last_seen_at), "helper_of": item.helper_of,
        "more": item.more, "fix": _fix(item.fix),
    }


def _wake(item: EndingWake) -> dict[str, object]:
    return {
        "agent": item.agent, "app": item.app, "board": item.project, "ends_at": _time(item.ends_at), "over": item.over,
        "fix": _fix(item.fix),
    }


def _fix(fix: Fix) -> dict[str, object]:
    return {"say": fix.say, "text": fix.text, "kind": fix.kind, "then": fix.then}


def _time(value: float | None) -> str | None:
    return None if value is None else datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


