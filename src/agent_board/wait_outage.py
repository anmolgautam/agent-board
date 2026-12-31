"""What one running `listen` or `wait` keeps while the board is away, so it can go on afterwards."""

import random

from .errors import BoardError, Busy
from .client import InvalidResponse, Unreachable
from .paths import Paths

_FIRST_PAUSE_SECONDS = 0.25
_LONGEST_PAUSE_SECONDS = 5.0
AWAY_LINE = "waiting for the board: it does not answer now. This command keeps trying until its time limit."
AWAY_TIMEOUT_LINE = "timeout. The board is still away. Run the same command again to keep waiting."


def _names(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidResponse()
    return value


class Outage:
    """Track the pauses of one outage and what the stopped service had already shown this window."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._answered = False
        self._told = False
        self._pause = _FIRST_PAUSE_SECONDS
        self._shown: list[str] = []
        self._builders: set[str] = set()

    def can_wait(self, error: BoardError) -> bool:
        """Say whether to try again: only for a board that answered this command or once ran in this folder."""
        return isinstance(error, (Unreachable, Busy)) and (self._answered or self._paths.served_before())

    def first_notice(self) -> bool:
        """Return true once per outage, for its single line."""
        told, self._told = self._told, True
        return not told

    def next_pause(self, remaining: float) -> float:
        """Return a growing pause with jitter, so returning listeners do not all arrive at once."""
        pause = random.uniform(self._pause / 2, self._pause)  # noqa: S311 -- retry jitter
        self._pause = min(_LONGEST_PAUSE_SECONDS, self._pause * 2)
        return min(pause, max(0.0, remaining))

    def report(self) -> dict[str, object]:
        """Return the fields that tell a new service what the last one had shown."""
        return {"seen": self._shown} if self._shown else {}

    def closing(self, reply: dict[str, object]) -> bool:
        """Read a reply. True means the service is stopping and handed over what it had shown."""
        self._answered = True
        if reply.pop("closing", None) is not True:
            self._shown, self._told, self._pause = [], False, _FIRST_PAUSE_SECONDS
            if reply.get("timeout") is True:
                self._builders.clear()  # A later notice is a new one.
            return False
        # A service that stops again before it took the report returns nothing newer: keep the old list.
        self._shown = _names(reply.pop("shown", self._shown))
        self._builders.update(_names(reply.pop("shown_builders", [])))
        return True

    def only_old_notices(self, reply: dict[str, object]) -> bool:
        """Drop builder notices the stopped service had shown. True means nothing else is on the page."""
        roster = reply.get("roster")
        if not self._builders or not isinstance(roster, dict):
            return False
        names = _names(roster.get("builders"))
        fresh = [name for name in names if name not in self._builders]
        if len(fresh) == len(names):
            return False
        self._builders.difference_update(names)
        if fresh:
            roster["builders"] = fresh
            return False
        del reply["roster"]
        return not reply.get("entries")
