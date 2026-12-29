"""Presence read assembly for authenticated server callers."""

from collections.abc import Sequence
from dataclasses import asdict
import json
import re
from typing import TYPE_CHECKING

from .board_policy import BoardPolicyContext, resolve_board_policy
from .errors import BoardError, InvalidInput
from .health_read import WakeRuntime
from .presence import WaitTicket
from .store_identity import Session
from .store_presence import PresenceActivity, WhoPage, _status

if TYPE_CHECKING:
    from .server import BoardService
    from .store import Store

_POST = re.compile(r"/tasks/[^/]+/post")
_HEARD = frozenset({"active", "waiting"})


def snapshot_activity(board: "BoardService") -> PresenceActivity:
    """Copy the in-memory presence overlays without observing a caller."""
    with board._seen_lock:
        seen = {name: entry.observation for name, entry in board._seen.items()}
    with board._changed:
        waits = {name: WaitTicket(ticket.handle, ticket.blocked_since) for name, ticket in board._waits.items()}
        recent = board._last_wait.copy()
        listened = board._listened.copy()
        now = board._episode_clock()
    return PresenceActivity(seen, waits, recent, now, board._started_at, listened)


def wake_runtime(board: "BoardService") -> WakeRuntime:
    """Say which agents this server can wake now, and which wakes are held back."""
    runtime = board.pickup_runtime
    return WakeRuntime(
        runtime.wake_available, getattr(runtime, "channel_connected", None), runtime.hold_reason, runtime.limit_hold, runtime.codex_reason,
        runtime.last_ran,
    )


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


def decorate_post(board: "BoardService", path: str, result: dict[str, object]) -> dict[str, object]:
    """Add ``not_listening`` to a post's reply. Call it after the write, outside the board's locks."""
    data = result.get("data")
    mentions = data.get("mentions") if _POST.fullmatch(path) and isinstance(data, dict) else None
    # The owner is a person: no listener to report, and board ask does not reach them.
    agents = [name for name in mentions if name != "owner"] if isinstance(mentions, list) else []
    if agents:
        try:
            if names := not_listening(board.store, agents, snapshot_activity(board)):
                return {**result, "not_listening": names}
        except BoardError:
            pass  # The post is recorded. A failed notice must not turn its reply into a refusal.
    return result


def not_listening(store: "Store", names: Sequence[str], activity: PresenceActivity) -> list[str]:
    """Return the named agents that board who would call neither waiting nor active."""
    quiet_after = resolve_board_policy(BoardPolicyContext()).quiet_after_seconds
    with store._read() as now:
        rows = {row["name"]: row for row in store._db.execute(
            """SELECT name, handle, last_seen FROM sessions
               WHERE ended_at IS NULL AND name IN (SELECT value FROM json_each(?))""", (json.dumps(names),),
        )}
    found = []
    for name in names:
        row = rows.get(name)
        if row is None or _status(name, row["handle"], None, row["last_seen"], now, quiet_after, activity)[1] not in _HEARD:
            found.append(name)
    return found
