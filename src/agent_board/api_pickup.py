"""Unix API projections for pickup receipts and routed inbox labels."""

from collections.abc import Sequence
from dataclasses import asdict
import json
import re
from typing import TYPE_CHECKING

from .errors import InvalidInput
from .store_common import _id_number
from .store_pickup_action import pickup_with_request
from .store_records import Event

if TYPE_CHECKING:
    from .store import Store


_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")


def pickup(store: "Store", actor: str, request: str, values: dict[str, object]) -> dict[str, object]:
    """Validate pickup input and project its atomic store response."""
    if values.keys() - {"commit"}:
        raise InvalidInput()
    commit = values.get("commit")
    if "commit" in values and (not isinstance(commit, str) or _COMMIT.fullmatch(commit) is None):
        raise InvalidInput()
    receipt, original = pickup_with_request(store, actor, request, commit=commit if isinstance(commit, str) else None)
    request_data = asdict(original)
    request_data.pop("recipients")
    return {"receipt": asdict(receipt), "request": request_data}


def wait_payload(store: "Store", actor: str, entries: Sequence[Event], *, actions: bool = False) -> dict[str, object]:
    """Add current parent labels for exactly the events on the caller's wait page."""
    rows = [asdict(event) for event in entries]
    if actions:
        for row in rows:
            row["delivery"] = "action"
    payload: dict[str, object] = {"entries": rows}
    if not entries:
        return payload
    requested = json.dumps([_id_number(event.id, "e-") for event in entries])
    with store._read():
        labels = store._db.execute(
            """
            SELECT c.event_id,c.for_agent FROM json_each(?) page
            JOIN parent_copies c ON c.event_id=page.value AND c.parent=?
            JOIN events e ON e.id=c.event_id
            JOIN threads t ON t.id=e.thread_id
            JOIN team_members parent ON parent.channel=t.channel AND parent.agent=c.parent
            JOIN team_members helper ON helper.channel=t.channel AND helper.agent=c.for_agent
            ORDER BY c.event_id,c.for_agent
            """,
            (requested, actor),
        ).fetchall()
    routed: dict[str, list[str]] = {}
    for label in labels:
        routed.setdefault(f"e-{label['event_id']}", []).append(label["for_agent"])
    if routed:
        payload["routed"] = routed
    return payload
