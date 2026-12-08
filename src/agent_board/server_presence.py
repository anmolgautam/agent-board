"""Presence read assembly for authenticated server callers."""

from collections.abc import Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING

from .errors import InvalidInput
from .presence import WaitTicket
from .store_identity import Session
from .store_presence import PresenceActivity, WhoPage

if TYPE_CHECKING:
    from .server import BoardService


def snapshot_activity(board: "BoardService") -> PresenceActivity:
    """Copy the in-memory presence overlays without observing a caller."""
    with board._seen_lock:
        seen = {name: entry.observation for name, entry in board._seen.items()}
        since = {name: (entry.observation.handle, entry.since) for name, entry in board._seen.items()}
    with board._changed:
        waits = {name: WaitTicket(ticket.handle, ticket.blocked_since) for name, ticket in board._waits.items()}
        recent = board._last_wait.copy()
        listened = board._listened.copy()
        now = board._episode_clock()
    return PresenceActivity(seen, waits, recent, now, board._started_at, listened, since)


def who(board: "BoardService", proof: Session, query: dict[str, str]) -> dict[str, object]:
    """Read an agent's authorized presence page with a memory-only observation."""
    if query.keys() - {"channel", "before", "all"} or "" in query.values() or query.get("all", "1") != "1":
        raise InvalidInput()
    with board.store.authenticated(proof) as agent:
        observation = board.capture_seen(agent.name, proof.handle)
    board.record_seen(observation)
    activity = snapshot_activity(board)
    with board.store.authenticated(proof) as agent:
        channel = query.get("channel")
        if channel is None:
            if len(agent.channels) != 1:
                raise InvalidInput("Choose the channel with --channel")
            channel = agent.channels[0]
        page = board.store.who(agent.name, channel, before=query.get("before"), activity=activity,
                                 include_archived="all" in query)
    return {**asdict(page), "server_started_at": board._started_at}


def who_owner(board: "BoardService", channels: Sequence[str]) -> dict[str, WhoPage]:
    """Read an authorized owner batch without recording a request edge."""
    return board.store.who_owner(channels, activity=snapshot_activity(board))
