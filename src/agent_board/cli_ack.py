"""CLI for `ack`: clear what `wait` returned, one result line per event id (spec 3.4).

For each id, in order: read the event; for a request addressed to the caller, record a pickup
receipt; then acknowledge the inbox entry. A refusal for one id never stops the others, and a
later failure never hides an earlier success: a pickup is its own committed write, and running
`board ack e-N` again replays the receipt. `ack --all` acknowledges the inbox only and never
records a pickup, because a pickup is a deliberate receipt.
"""
from __future__ import annotations

import argparse
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from .client import Client, InvalidResponse
from .errors import BoardError, NotAllowed, StalePickup, TooLarge
from .store_common import MAX_PAGE_SIZE

if TYPE_CHECKING:
    from .cli import _Output

_EVENT = re.compile(r"e-[1-9][0-9]{0,18}")
_TASK = re.compile(r"T[1-9][0-9]{0,18}")
# Requests that take a pickup receipt (store_pickup_action._REQUEST_KINDS).
_REQUESTS = frozenset({
    "review.request", "doc.review.request", "question.ask", "decision.answer", "task.create", "task.assign", "task.move",
})
# A pickup is only a receipt; these duties stay listed by whoami until done.
_STILL_OWED = {"review.request": "verdict", "doc.review.request": "doc verdict", "question.ask": "answer"}
_STALE = frozenset({"state.stale", "claim.stale"})


def run(args: argparse.Namespace, client: Client, output: _Output) -> int:
    """Clear each id (or the whole inbox with --all) and return 0 only if every id cleared."""
    if getattr(args, "all", False):
        result = client.request("POST", "/ack", all=True, type=args.type, task=args.task)
        output.show(result, f"acked {_count(result)}")
        return 0
    ids = list(dict.fromkeys([args.event] if args.command == "pickup" else args.ids))
    if len(ids) > MAX_PAGE_SIZE:
        raise TooLarge()
    results = [_clear(client, event_id) for event_id in ids]
    stale = [result for result in results if result.get("stale")]
    if stale:
        _check_stale(client, stale)
    output.show({"results": results}, "\n".join(str(result["line"]) for result in results))
    return 0 if all(result["result"] in {"picked_up", "acked"} for result in results) else 1


def _clear(client: Client, event_id: str) -> dict[str, object]:
    from .cli import _line, _text

    if not _EVENT.fullmatch(event_id):
        return _refused(_line(event_id) or "-", "invalid_input")
    try:
        event = client.request("GET", f"/events/{quote(event_id, safe='')}")
        kind = _text(event, "type")
        if _text(event, "id") != event_id:
            raise InvalidResponse()
    except BoardError as error:
        return _refused(event_id, error.code)
    receipt, note = None, ""
    if kind in _REQUESTS:
        try:
            receipt = pickup(client, event_id)
        except NotAllowed:
            note = "; not yours to pick up"
        except StalePickup:
            note = "; that request was replaced or closed"
        except BoardError as error:
            return _refused(event_id, error.code)
    try:
        acked = _count(client.request("POST", "/ack", event_ids=[event_id]))
    except BoardError as error:
        if receipt is None:
            return _refused(event_id, error.code)
        line = (f"{receipt['line']}; inbox ack refused: {error.code}. "
                f"Fix: run board ack {event_id} again (the pickup replays)")
        return {"id": event_id, "result": "not_cleared", "code": error.code, "receipt": receipt["receipt"], "line": line}
    if receipt is not None:
        return {"id": event_id, "result": "picked_up", "acked": acked, "receipt": receipt["receipt"], "line": receipt["line"]}
    result: dict[str, object] = {"id": event_id, "result": "acked", "acked": acked, "line": f"{event_id} acked{note}"}
    subject = event.get("subject")
    if kind in _STALE and isinstance(subject, str) and _TASK.fullmatch(subject):
        result["stale"] = subject
    return result


def _check_stale(client: Client, results: list[dict[str, object]]) -> None:
    """Mark stale-claim ids that are still pending: an inbox ack cannot clear them."""
    from .cli import _records

    try:
        pending = {entry.get("id") for entry in _records(client.request("GET", "/pending").get("entries"))}
    except BoardError as error:
        # The acks already happened; report them with the failed check instead of hiding them.
        for result in results:
            result.pop("stale")
            result.update(result="not_cleared", code=error.code,
                          line=f"{result['id']} acked; stale check refused: {error.code}. Fix: board whoami lists it if it is still pending")
        return
    for result in results:
        task = result.pop("stale")
        if result["id"] in pending:
            result["result"] = "not_cleared"
            result["line"] = f"{result['id']} not cleared: your claim on {task} is stale. Fix: board task claim {task} from your worktree"


def _refused(event_id: str, code: str) -> dict[str, object]:
    return {"id": event_id, "result": "refused", "code": code, "line": f"{event_id} refused: {code}"}


def _count(result: dict[str, object]) -> int:
    acked = result.get("acked")
    if type(acked) is not int or acked < 0:
        raise InvalidResponse()
    return acked


def pickup(client: Client, event_id: str) -> dict[str, object]:
    """Record the pickup receipt and validate the exact request before rendering its line."""
    from .cli import _field, _line, _record, _text

    result = client.request("POST", f"/events/{quote(event_id, safe='')}/pickup")
    request = _record(_field(result, "request"))
    data = _record(_field(request, "data"))
    subject = _line(_text(request, "subject"))
    kind = _text(request, "type")
    match kind:
        case "review.request":
            label = f"review request {subject} at {_line(_text(data, 'commit'))}"
        case "doc.review.request":
            version = _field(data, "version")
            if type(version) is not int or version <= 0:
                raise InvalidResponse()
            label = f"review request {subject} at v{version}"
        case "question.ask":
            label = f"question {_line(_text(data, 'question_id'))} on {subject}"
        case "decision.answer":
            label = f"owner answer {_line(_text(data, 'decision_id'))} on {subject}"
        case "task.create" | "task.assign" | "task.move":
            label = f"assignment on {subject}"
        case _:
            raise InvalidResponse()
    receipt = _record(_field(result, "receipt"))
    request_id = _text(request, "id")
    if request_id != event_id or _text(receipt, "type") != "pickup" or _text(receipt, "cause") != request_id:
        raise InvalidResponse()
    owed = _STILL_OWED.get(kind)
    line = f"{event_id} picked up ({label})" + (f"; still owed: {owed}" if owed else "")
    return {"receipt": receipt, "line": line}
