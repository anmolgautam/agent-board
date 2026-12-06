"""Reviewer pools and the lead's record of an accepted delta review."""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from . import store_eligibility as eligibility
from .errors import InvalidInput, InvalidTransition, NotAllowed, NotInTeam, TooLarge
from .states import is_closed
from .store_common import _check_sequence
from .store_identity import canonical_name
from .store_records import Event, EventValue
from .store_roles import membership

if TYPE_CHECKING:
    from .store import Store


def _members(names: Sequence[str]) -> list[str]:
    if len(names) > eligibility.MAX_REVIEWER_POOL:
        raise TooLarge("Reviewer pool is too large", limit=eligibility.MAX_REVIEWER_POOL)
    _check_sequence(names)
    members = [canonical_name(name) for name in names]
    if not members or len(set(members)) != len(members):
        raise InvalidInput("Name one or more distinct reviewers")
    return members


def set_pool(store: "Store", actor: str, task_id: str, names: Sequence[str]) -> Event:
    """Name the agents who may review the task; the first becomes its assigned reviewer."""
    members = _members(names)
    with store._thread_write(actor, task_id) as (task, now):
        eligibility.review_authority(store._db, actor, task)
        if is_closed(task["state"]):
            raise InvalidTransition(state=task["state"], action="review.pool")
        for name in members:
            if membership(store._db, task["channel"], store._agent(name).name) is None:
                raise NotInTeam()
        primary = members[0]
        refusal = eligibility.reviewer_refusal(store._db, primary, task) if task["builder"] is not None else None
        if refusal is not None:
            raise NotAllowed("The first reviewer cannot review this builder's work", reason=refusal)
        store._db.execute("UPDATE tasks SET reviewer=? WHERE id=?", (primary, task["id"]))
        if task["review_request_id"] is not None and (
            task["state"] == "in_review" or (task["state"] == "blocked_owner" and task["resume_state"] == "in_review")
        ):
            store._db.executemany(
                "INSERT INTO inbox(agent,event_id,handover) VALUES(?,?,1) ON CONFLICT(agent,event_id) DO NOTHING",
                ((name, task["review_request_id"]) for name in members if name != task["builder"]),
            )
        updated = store._task(task["id"])
        payload: dict[str, EventValue] = {"reviewer": primary, "members": list(members)}
        targets = store._recipients(updated, "review.pool") | set(members)
        return store._append(updated, "review.pool", actor, now, payload,
                             targets=sorted(name for name in targets if name is not None))
