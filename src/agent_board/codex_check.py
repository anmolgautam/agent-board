"""Ask a Codex program again, while the board runs, when it did not answer in time."""

from collections.abc import Callable
from functools import partial
import logging
from pathlib import Path
from threading import Event

from .wake_codex import VersionStatus, probe_codex_version

FIRST_PAUSE = 30.0
LONGEST_PAUSE = 300.0
_REASONS: dict[VersionStatus, str] = {
    "not_set_up": "codex_not_set_up", "not_allowed": "codex_not_allowed", "unsupported": "codex_too_old",
    "no_answer": "codex_no_answer", "unavailable": "codex_no_version",
}
_QUIET = frozenset({"supported", "not_set_up", "unavailable"})
_LOG = logging.getLogger("agent_board.pickup_runtime")  # One log name for everything the runtime says about itself.

Probe = Callable[[Path, Path], VersionStatus]


def reason_for(status: VersionStatus) -> str | None:
    """Name why Codex cannot be woken after a check, or None when it can."""
    return _REASONS.get(status)


class CodexCheck:
    """Hold the last answer about the Codex program, and when to ask again.

    Only a check that could not finish is made again. A program that was refused or is too old has to be
    changed by the owner first, and stays off until the board starts again.

    One thread offers a check with ``take``; one worker then makes it with ``run``, or the offer is
    given back with ``drop``. So one check runs at a time, and no caller needs a lock for it.
    """

    def __init__(self, path_file: Path, cwd: Path, probe: Probe | None = None) -> None:
        self._stopping = Event()
        self._probe = partial(probe_codex_version, stopped=self._stopping.is_set) if probe is None else probe
        self._path_file = path_file
        self._cwd = cwd
        self._status: VersionStatus | None = None
        self._pause = 0.0
        self._asked_at = 0.0
        self.busy = False

    @property
    def reason(self) -> str | None:
        """Why the last check did not allow a wake. It never holds a path or the program's own words."""
        return _REASONS.get(self._status) if self._status is not None else None

    def take(self, now: float) -> bool:
        """Say whether a check is due, and reserve it for the caller."""
        if self._status != "no_answer" or self.busy or self._stopping.is_set():
            return False
        # A clock that was set back must not put the next check off.
        if 0 < self._asked_at + self._pause - now <= LONGEST_PAUSE:
            return False
        self.busy = True
        self._asked_at = now
        return True

    def drop(self) -> None:
        """Give an offered check back. The next one keeps its time."""
        self.busy = False

    def run(self) -> bool:
        """Make the reserved check, and return whether Codex can be woken now."""
        try:
            return self.look(self._asked_at)
        finally:
            self.busy = False

    def look(self, asked_at: float) -> bool:
        """Ask the program once. An answer that comes after the stop is not used."""
        status = self._probe(self._path_file, self._cwd)
        if self._stopping.is_set():
            return False
        self._asked_at = asked_at
        self._pause = min(LONGEST_PAUSE, self._pause * 2) if self._pause else FIRST_PAUSE
        before, self._status = self._status, status
        # A program that works from the start needs no line; one that came back does.
        if status != before and (before is not None or status != "supported"):
            _LOG.log(logging.INFO if status in _QUIET else logging.WARNING, "wake_runtime_%s", status)
        return status == "supported"

    def stop(self) -> None:
        """End a running check soon and allow no other one."""
        self._stopping.set()
