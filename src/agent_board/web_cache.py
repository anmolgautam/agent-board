"""Bounded task-list and activity-feed cache for the owner page.

Reads only. Each channel snapshot and each channel selection expires on the injected clock.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from itertools import islice
from threading import Lock
from time import monotonic

from .errors import NotFound
from .states import is_closed
from .store import MAX_PAGE_SIZE, Event, Handoff, Store, TaskSummary
from .store_presence import WhoPage
from .store_sidebar import cancel_reasons

_OWNER = "owner"
_TASK_LIST_TTL = 15
_PRESENCE_TTL = 15
_PRESENCE_MEMBERS = 30
_FEED_TTL = 5
_FEED_TASKS = 8
_FEED_EVENTS_PER_TASK = 8
_FEED_LIMIT = 30


def _number(identifier: str) -> int:
    digits = identifier.rsplit("-", maxsplit=1)[-1].lstrip("T")
    return int(digits) if digits.isdigit() else 0


OwnerPresenceReader = Callable[[Sequence[str]], Mapping[str, WhoPage]]


class TaskLists:
    """Share bounded task, presence and activity snapshots for the owner page."""

    def __init__(
        self, store: Store, *, now: Callable[[], float] = monotonic, presence: OwnerPresenceReader | None = None,
    ) -> None:
        self._store = store
        self._now = now
        self._lock = Lock()
        self._feed_lock = Lock()
        self._presence_lock = Lock()
        self._presence = presence
        self._presence_pages: dict[str, tuple[float, WhoPage | None]] = {}
        self._snapshots: dict[str, tuple[float, tuple[TaskSummary, ...]]] = {}
        self._feeds: dict[tuple[str, ...], tuple[float, tuple[Event, ...]]] = {}

    def by_channel(self) -> dict[str, tuple[TaskSummary, ...]]:
        """Return the owner's listed channels with a cached task page for each."""
        with self._lock:
            now = self._now()
            channels = self._store.list_channels(_OWNER)
            stale = [channel for channel in channels
                     if channel not in self._snapshots or self._snapshots[channel][0] <= now]
            if stale:
                for channel, tasks in self._store.sidebar_tasks(stale).items():
                    self._snapshots[channel] = (now + _TASK_LIST_TTL, tuple(tasks))
            self._snapshots = {channel: self._snapshots[channel] for channel in channels}
            return {channel: tasks for channel, (_, tasks) in self._snapshots.items()}

    def cancel_reasons(
        self, listed: Mapping[str, tuple[TaskSummary, ...]], *, current: Handoff | None = None,
    ) -> dict[str, str]:
        """Project cancellation reasons for the current owner-page selection."""
        tasks = [task.id for channel in listed.values() for task in channel if task.state == "cancelled"]
        if current is not None and current.state == "cancelled":
            tasks.append(current.task_id)
        return cancel_reasons(self._store, tasks)

    def presence_by_channel(self, listed: Mapping[str, tuple[TaskSummary, ...]]) -> dict[str, WhoPage]:
        """Batch expired owner presence reads for the current authorized channel listing."""
        if self._presence is None:
            return {}
        channels = tuple(islice(listed, MAX_PAGE_SIZE))
        with self._presence_lock:
            now = self._now()
            stale = tuple(channel for channel in channels
                          if channel not in self._presence_pages or self._presence_pages[channel][0] <= now)
            if stale:
                pages = self._presence(stale)
                for channel in stale:
                    page = pages.get(channel)
                    if page is not None and page.channel != channel:
                        page = None
                    if page is not None and len(page.agents) > _PRESENCE_MEMBERS:
                        agents = page.agents[-_PRESENCE_MEMBERS:]
                        page = replace(page, agents=agents, next_before=agents[0].name)
                    self._presence_pages[channel] = (now + _PRESENCE_TTL, page)
            self._presence_pages = {channel: self._presence_pages[channel] for channel in channels}
            return {channel: page for channel, (_, page) in self._presence_pages.items() if page is not None}

    def feed(
        self, channels: Sequence[str], listed: dict[str, tuple[TaskSummary, ...]] | None = None,
    ) -> tuple[Event, ...]:
        """Return the newest events of the newest open tasks on ``channels``, oldest first.

        Per selection (all channels, or one channel): at most eight thread reads of eight events
        each, merged and cut to thirty, shared by every request for five seconds. Distinct
        selections are cached apart, so the bound is eight reads per selection per five seconds.
        ``listed`` is the request's channel snapshot; without it the channels are listed again.
        A single channel-wide read would replace this (contract gap).
        """
        listed = self.by_channel() if listed is None else listed
        key = tuple(channel for channel in channels if channel in listed)
        with self._feed_lock:
            now = self._now()
            cached = self._feeds.get(key)
            if cached is not None and cached[0] > now:
                return cached[1]
            tasks = sorted(
                (task for channel in key for task in listed[channel] if not is_closed(task.state)),
                key=lambda task: _number(task.id), reverse=True,
            )[:_FEED_TASKS]
            events: list[Event] = []
            for task in tasks:
                try:
                    events.extend(self._store.read_thread(
                        _OWNER, task.id, snapshot=True, limit=_FEED_EVENTS_PER_TASK,
                    ))
                except NotFound:
                    continue  # Gone since the cached list was read; the next list drops it.
            events.sort(key=lambda event: _number(event.id))
            result = tuple(events[-_FEED_LIMIT:])
            self._feeds = {name: entry for name, entry in self._feeds.items() if entry[0] > now}
            self._feeds[key] = (now + _FEED_TTL, result)
            return result
