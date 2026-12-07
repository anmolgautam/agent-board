"""Add a literal owned path under the task's current editing claim."""

import json
from typing import TYPE_CHECKING

from . import store_eligibility
from .errors import ClaimLost, InvalidTransition, TooLarge
from .states import lease_runs
from .store_records import Event, EventValue

if TYPE_CHECKING:
    from .store import Store


_MAX_OWNED_PATHS = 50


def own(store: "Store", actor: str, task_id: str, claim_id: str, path: str, *, cause: str) -> Event:
    """Grant one free path and record its task event in the same transaction."""
    path = store_eligibility.grant_path(path)
    with store._thread_write(actor, task_id) as (task, now):
        store._require_claim(task, actor=actor, claim_id=claim_id)
        if task["builder"] != actor:
            raise ClaimLost()
        if not lease_runs(task["state"]):
            raise InvalidTransition(state=task["state"], action="task.own")
        payload: dict[str, EventValue] = {"path": path}
        cause_number, saved = store._cause(task, actor, "task.own", cause, payload)
        if saved is not None:
            return saved
        owned = json.loads(task["owned_files"])
        if len(owned) >= _MAX_OWNED_PATHS:
            raise TooLarge("Task already owns the maximum number of paths", limit=_MAX_OWNED_PATHS)
        store_eligibility.check_files(store._db, task["channel"], (path,), exclude=task["id"])
        owned.append(path)
        store._db.execute("UPDATE tasks SET owned_files = ? WHERE id = ?", (json.dumps(owned), task["id"]))
        event = store._append(task, "task.own", actor, now, payload, cause=cause_number)
        return store._record_result(actor, event, cause_number)
