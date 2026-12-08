"""Pure presence status and wait-episode records."""

from dataclasses import dataclass
from typing import Literal

PresenceStatus = Literal["ended", "waiting", "not seen", "active", "quiet"]
_WAIT_GAP_SECONDS = 10
NOT_LISTENING_AFTER_SECONDS = 600


@dataclass(slots=True, eq=False)
class WaitTicket:
    """A wait owned by one window, marked with wall time only when it blocks."""

    handle: str
    blocked_since: float | None = None


@dataclass(frozen=True, slots=True)
class WaitEpisode:
    """The wall-clock start and monotonic end of a window's last blocking wait."""

    handle: str
    ended_mono: float
    since: float


def waiting_since(
    *,
    live_handle: str | None,
    monotonic_now: float,
    ticket: WaitTicket | None = None,
    last_wait: WaitEpisode | None = None,
) -> float | None:
    """Return the active or recent blocking episode's first wall-clock time."""
    if live_handle is None:
        return None
    if ticket is not None and ticket.handle == live_handle and ticket.blocked_since is not None:
        return ticket.blocked_since
    if last_wait is not None and last_wait.handle == live_handle:
        if 0 <= monotonic_now - last_wait.ended_mono <= _WAIT_GAP_SECONDS:
            return last_wait.since
    return None


def idle_without_wait(
    *,
    live_handle: str | None,
    monotonic_now: float,
    wall_now: float,
    floor: float | None,
    ticket: WaitTicket | None = None,
    last_wait: WaitEpisode | None = None,
    listened: WaitEpisode | None = None,
) -> float | None:
    """Return seconds the live window has had no open wait, or None when it is in one.

    A ticket of the live window counts as an open wait even before it blocks.
    The latest end of a blocking episode or of an accepted wait (even one that
    returned at once) of this window starts the idle time. Without either, it
    runs from the window's issue time, or from server start for its first window.
    An unknown floor leaves idle time unknown.
    After a server restart, waits from before it are unknown, so only agents not
    back in a wait are flagged.
    """
    if live_handle is None:
        return None
    if ticket is not None and ticket.handle == live_handle:
        return None
    ends = [
        episode.ended_mono for episode in (last_wait, listened)
        if episode is not None and episode.handle == live_handle
    ]
    if ends:
        return max(0.0, monotonic_now - max(ends))
    if floor is None:
        return None
    return max(0.0, wall_now - floor)


def status(
    *,
    live_handle: str | None,
    last_seen: float | None,
    now: float,
    monotonic_now: float,
    quiet_after_seconds: float,
    ticket: WaitTicket | None = None,
    last_wait: WaitEpisode | None = None,
) -> PresenceStatus:
    """Classify the current live window using its seen time and blocking waits."""
    if live_handle is None:
        return "ended"
    if waiting_since(
        live_handle=live_handle, monotonic_now=monotonic_now, ticket=ticket, last_wait=last_wait,
    ) is not None:
        return "waiting"
    if last_seen is None:
        return "not seen"
    if now - last_seen <= quiet_after_seconds:
        return "active"
    return "quiet"


@dataclass(frozen=True, slots=True)
class SeenObservation:
    """A credential-free observation captured while authentication is ordered."""

    name: str
    handle: str
    seen: float
    persisted: float | None
    order: int
