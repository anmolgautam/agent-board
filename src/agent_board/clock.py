"""Injectable wall clocks; store timestamps are UTC Unix seconds."""

import time
from typing import Protocol


class Clock(Protocol):
    """Source of UTC Unix seconds."""

    def now(self) -> float:
        """Return the current timestamp."""
        ...


class RealClock:
    """Use the system wall clock."""

    def now(self) -> float:
        """Return the current timestamp."""
        return time.time()


class FakeClock:
    """A deterministic clock explicitly advanced by tests."""

    def __init__(self, timestamp: float = 0.0) -> None:
        self.timestamp = timestamp

    def now(self) -> float:
        """Return the controlled timestamp."""
        return self.timestamp

    def advance(self, seconds: float) -> None:
        """Move the controlled timestamp forward."""
        if seconds < 0:
            raise ValueError("Clock cannot move backwards")
        self.timestamp += seconds
