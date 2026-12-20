"""Resume a paused pair on one task after owner-terminal authorization."""

from .api import _Fields
from .errors import InvalidInput, InvalidTransition, NotAllowed
from .store import Store
from .store_common import _id_number
from .store_identity import canonical_name


def resume(store: Store, actor: str, values: dict[str, object]) -> dict[str, object]:
    """Clear the selected pause and record the owner action in the same transaction."""
    if actor != "owner":
        raise NotAllowed()
    fields = _Fields(values, required=("task", "first", "second"))
    task = fields.text("task")
    _id_number(task, "T")
    low, high = sorted((canonical_name(fields.text("first")), canonical_name(fields.text("second"))))
    if low == high:
        raise InvalidInput()
    with store._thread_write(actor, task) as (row, now):
        removed = store._db.execute(
            """DELETE FROM wake_dispatch_pauses
               WHERE thread_id=? AND agent_low=? AND agent_high=? AND paused_at IS NOT NULL""",
            (row["id"], low, high),
        )
        if not removed.rowcount:
            raise InvalidTransition("This pair is not paused on the selected task", reason="pair_not_paused")
        event = store._append(row, "post", actor, now, {"text": f"Resumed wake delivery between {low} and {high}."})
    return {"task": task, "first": low, "second": high, "resumed": True, "event": event.id}
