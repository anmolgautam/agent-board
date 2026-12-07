"""Owned-path additions: the claim holder's own, and a channel lead's grant."""

import json
from typing import TYPE_CHECKING

from . import store_eligibility
from .errors import ClaimLost, InvalidInput, InvalidTransition, NotAllowed, TooLarge
from .states import is_closed, lease_runs
from .store_records import Event, EventValue, stored_event_type

if TYPE_CHECKING:
    from .store import Store


_MAX_OWNED_PATHS = 50
# Five extra paths is a realistic approval. Fifty is ten times that load.
_MAX_GRANTS = 50
_GRANT = "task.grant"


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


def host_grant_allowed(side: str | None) -> bool:
    """Return whether this side may grant files.

    ``None`` means the side field does not exist yet, so every joined agent is
    on the host side. A later field supplies ``host`` or ``guest``.
    """
    return side in (None, "host")


def agent_side(store: "Store", actor: str) -> str | None:
    """Read the later side field. A missing column means it has not been added."""
    with store._lock:
        columns = {row["name"] for row in store._db.execute("PRAGMA table_info(agents)")}
        if "side" not in columns:
            return None
        row = store._db.execute("SELECT side FROM agents WHERE name = ?", (actor,)).fetchone()
    side = None if row is None else row["side"]
    return side if isinstance(side, str) else None


# One scalar subquery, so the handoff read folds grants into a query it already runs.
# Parameters: the task id, the stored grant type and the grant limit.
GRANTS_COLUMN = """(SELECT json_group_array(json_array(id, json_extract(data, '$.path'))) FROM (
    SELECT id, data FROM events WHERE thread_id = ? AND type = ? ORDER BY id LIMIT ?))"""


def grants_params(task: int) -> tuple[int, str, int]:
    """Return the parameters for ``GRANTS_COLUMN``."""
    return task, stored_event_type(_GRANT), _MAX_GRANTS


def parse_grants(value: str | None) -> tuple[str, ...]:
    """Return granted paths from ``GRANTS_COLUMN`` in event order, without repeats."""
    rows = json.loads(value) if value else []
    paths: list[str] = []
    seen: set[str] = set()
    for _id, path in sorted(rows, key=lambda row: row[0]):
        if isinstance(path, str) and path not in seen:
            seen.add(path)
            paths.append(path)
    return tuple(paths)


def grant(store: "Store", actor: str, task_id: str, path: str, *, cause: str) -> Event:
    """Grant one free path as the channel lead and record who acted."""
    path = store_eligibility.grant_path(path)
    with store._thread_write(actor, task_id) as (task, now):
        if not host_grant_allowed(agent_side(store, actor)):
            raise NotAllowed("Granting files is a host-side power", reason="host_only")
        store._require_coordinator(actor, task["channel"])
        if is_closed(task["state"]):
            raise InvalidTransition(state=task["state"], action=_GRANT)
        payload: dict[str, EventValue] = {"path": path}
        cause_number, saved = store._cause(task, actor, _GRANT, cause, payload)
        if saved is not None:
            return saved
        owned = json.loads(task["owned_files"])
        if not isinstance(owned, list) or path in owned:
            raise InvalidInput("That path is already recorded for this task")
        grant_count = store._db.execute(
            "SELECT count(*) FROM events WHERE thread_id = ? AND type = ?",
            (task["id"], stored_event_type(_GRANT)),
        ).fetchone()[0]
        if len(owned) >= _MAX_OWNED_PATHS or grant_count >= _MAX_GRANTS:
            raise TooLarge("Task already has the maximum number of granted paths", limit=_MAX_GRANTS)
        store_eligibility.check_files(store._db, task["channel"], (path,), exclude=task["id"])
        owned.append(path)
        store._db.execute("UPDATE tasks SET owned_files = ? WHERE id = ?", (json.dumps(owned), task["id"]))
        event = store._append(task, _GRANT, actor, now, payload, cause=cause_number)
        return store._record_result(actor, event, cause_number)
