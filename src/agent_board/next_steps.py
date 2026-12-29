"""What a person can do next, in words. No other module holds one of these sentences.

The page, the Agents page and `board status` show them as they are, so each one names a step that a person can take.
"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class Fix:
    """One step for a person: what to say first, the text to paste or to run, and what to do after it."""

    say: str
    text: str | None = None
    kind: Literal["paste", "run"] | None = None
    then: str | None = None


def approve(agent: str) -> Fix:
    """Approve an open wake request. Only the owner's own terminal can do that."""
    return Fix("Approve its wake request. Run this in your own terminal:", f"board wake approve {agent}", "run")
