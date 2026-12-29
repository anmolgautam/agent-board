"""The wire shapes of what does not work and what to do about it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .. import next_steps


class Fix(BaseModel):
    """One step for the owner, in plain text. Without `text`, `say` is all there is."""

    say: str = Field(max_length=400, description="The words before the box, or the only words when `text` is null.")
    text: str | None = Field(max_length=400, description="What to paste into a chat or to run in a terminal.")
    kind: Literal["paste", "run"] | None = Field(description="Null exactly when `text` is null.")
    then: str | None = Field(max_length=400, description="The words after the box.")


def fix_fields(fix: next_steps.Fix) -> Fix:
    """Project one step onto the wire shape."""
    return Fix(say=fix.say, text=fix.text, kind=fix.kind, then=fix.then)


class WorkSubject(BaseModel):
    """The task, document or room that the waiting work belongs to."""

    kind: Literal["task", "doc", "room"]
    id: str
    title: str


class UnreachableAgent(BaseModel):
    """An agent that owes work and shows no sign of life. It stands here once for each project, with its oldest work."""

    agent: str
    app: str
    board: str
    state: Literal["not_reachable", "no_answer", "not_listening", "chat_ended"] = Field(description=(
        "`not_listening`: this version cannot wake this app. `no_answer`: its wake works and nothing came back. "
        "`chat_ended`: its app says that the chat no longer exists. `not_reachable`: everything else."
    ))
    work: Literal["review", "doc_review", "assignment", "fix", "claim", "answer", "question"]
    subject: WorkSubject
    since: datetime = Field(description="When the work was sent.")
    picked_up_at: datetime | None = Field(description="When this agent picked it up. Null: not picked up.")
    last_seen_at: datetime | None
    helper_of: str | None = Field(description="The agent that runs this helper.")
    more: int = Field(description="Its other open work in this project.")
    fix: Fix


class UnreachableList(BaseModel):
    """The agents nobody can reach, the longest wait first. The count goes beyond the items."""

    count: int
    items: list[UnreachableAgent]


class EndingWake(BaseModel):
    """A wake that is over, or that ends within a day."""

    agent: str
    app: str
    board: str
    ends_at: datetime
    over: bool
    fix: Fix


class EndingWakeList(BaseModel):
    """The wakes that are over, then those that end soon. `over` tells how many of the count are over."""

    count: int
    over: int
    items: list[EndingWake]
