"""CLI for `ack`: clear what `wait` returned, one result line per event id (spec 3.4).

For each id, in order: read the event; for a request addressed to the caller, record a pickup
receipt; then acknowledge the inbox entry. A refusal for one id never stops the others, and a
later failure never hides an earlier success: a pickup is its own committed write, and running
`board ack e-N` again replays the receipt. `ack --all` acknowledges the inbox only and never
records a pickup, because a pickup is a deliberate receipt.

One `GET /pending` per batch settles what an inbox ack alone cannot tell: a stale-claim notice
that is still pending, an id that was never in the caller's inbox but is still pending (an
inherited duty), and whether a picked-up request still owes its reply. A malformed argument is
named by its position and never echoed, since a pasted secret must not reach the transcript.
"""
from __future__ import annotations

import argparse
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from .client import Client, InvalidResponse
from .errors import BoardError, InvalidInput, NotAllowed, StalePickup, TooLarge
from .store_common import MAX_PAGE_SIZE, _id_number

if TYPE_CHECKING:
    from .cli import _Output

_EVENT = re.compile(r"e-[1-9][0-9]{0,18}")
_TASK = re.compile(r"T[1-9][0-9]{0,18}")
# Requests that take a pickup receipt (store_pickup_action._REQUEST_KINDS).
_REQUESTS = frozenset({
    "review.request", "doc.review.request", "question.ask", "decision.answer", "task.create", "task.assign", "task.move",
})
# A pickup is only a receipt; these duties stay pending (and listed by whoami) until done.
_STILL_OWED = {"review.request": "verdict", "doc.review.request": "doc verdict", "question.ask": "answer"}
_STALE = frozenset({"state.stale", "claim.stale"})
# Nothing is left to do for these ids. An "unchanged" id was acked before, or never in the inbox.
_CLEARED = frozenset({"picked_up", "acked", "unchanged"})
# Markers `_clear` leaves for `_settle`; none of them reaches the output.
_CHECKS = frozenset({"owed", "stale", "skipped"})


def run(args: argparse.Namespace, client: Client, output: _Output) -> int:
    """Clear each id (or the whole inbox with --all) and return 0 only if every id cleared."""
    if getattr(args, "all", False):
        result = client.request("POST", "/ack", all=True, type=args.type, task=args.task)
        output.show(result, f"acked {_count(result)}")
        return 0
    supplied: list[str] = [args.event] if args.command == "pickup" else args.ids
    if len(supplied) > MAX_PAGE_SIZE:
        raise TooLarge()
    first: dict[str, int] = {}
    for position, value in enumerate(supplied, 1):
        first.setdefault(value, position)
    results = [_clear(client, value, position) for value, position in first.items()]
    _settle(client, [result for result in results if _CHECKS & result.keys()])
    output.show({"results": results}, "\n".join(str(result["line"]) for result in results))
    return 0 if all(result["result"] in _CLEARED for result in results) else 1


def _clear(client: Client, event_id: str, position: int) -> dict[str, object]:
    from .cli import _text

    if not _EVENT.fullmatch(event_id):
        line = f"argument {position} refused: invalid_input (not an event id like e-12)"
        return {"id": None, "argument": position, "result": "refused", "code": "invalid_input", "line": line}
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
        reply = client.request("POST", "/ack", event_ids=[event_id])
        acked, skipped, owing = _count(reply), _skipped(reply), _helpers(reply, event_id)
    except BoardError as error:
        if receipt is None:
            return _refused(event_id, error.code)
        line = (f"{receipt['line']}; inbox ack refused: {error.code}. "
                f"Fix: run board ack {event_id} again (the pickup replays)")
        return {"id": event_id, "result": "not_cleared", "code": error.code, "receipt": receipt["receipt"], "line": line}
    if receipt is not None:
        result: dict[str, object] = {
            "id": event_id, "result": "picked_up", "acked": acked, "receipt": receipt["receipt"], "line": receipt["line"],
        }
        if kind in _STILL_OWED:
            result["owed"] = _STILL_OWED[kind]
        return result
    if owing:
        if acked:
            line = f"{event_id} acked for your copy; {owing} still owes it"
            return {"id": event_id, "result": "acked", "acked": acked, "line": line}
        line = (f"{event_id} not cleared: {owing} owes it, not you. "
                f"Fix: give it to {owing}; it leaves your list when it is done or reassigned")
        return {"id": event_id, "result": "not_cleared", "acked": acked, "line": line}
    result = {"id": event_id, "result": "acked", "acked": acked, "line": f"{event_id} acked{note}"}
    if not acked:
        change = "not in your inbox; nothing to ack" if skipped else "was already acked"
        result.update(result="unchanged", line=f"{event_id} {change}{note}")
    subject = event.get("subject")
    if kind in _STALE and isinstance(subject, str) and _TASK.fullmatch(subject):
        result["stale"] = subject
    elif skipped:
        result["skipped"] = True
    return result


def _settle(client: Client, results: list[dict[str, object]]) -> None:
    """Settle the markers `_clear` left with one pending read, then drop the markers.

    A stale notice or an id missing from the inbox that is still pending is not cleared. A
    still-owed note is shown only while the request is pending, and dropped if the read fails.
    """
    if not results:
        return
    try:
        pending = _pending_ids(client)
    except BoardError as error:
        # The acks already happened; report them with the failed check instead of hiding them.
        for result in results:
            result.pop("owed", None)
            if result.pop("stale", None) or result.pop("skipped", None):
                result.update(result="not_cleared", code=error.code, line=(
                    f"{result['line']}; pending check refused: {error.code}. "
                    "Fix: board whoami lists it if it is still pending"))
        return
    for result in results:
        event_id, owed = result["id"], result.pop("owed", None)
        task, skipped = result.pop("stale", None), result.pop("skipped", None)
        if owed and event_id in pending:
            result["line"] = f"{result['line']}; still owed: {owed}"
        elif task and event_id in pending:
            result.update(result="not_cleared", line=(
                f"{event_id} not cleared: your claim on {task} is stale. "
                "Fix: do its clear: step (board pending shows it)"))
        elif skipped and event_id in pending:
            result.update(result="not_cleared", line=(
                f"{event_id} not cleared: it is not in your inbox yet. "
                f"Fix: run board wait to receive it, then board ack {event_id}"))


def _pending_ids(client: Client) -> set[str]:
    """Read the caller's pending action ids; a malformed reply raises ``InvalidResponse``."""
    from .cli import _records

    ids = set()
    for entry in _records(client.request("GET", "/pending").get("entries")):
        event_id = entry.get("id")
        if not isinstance(event_id, str):
            raise InvalidResponse()
        try:
            _id_number(event_id, "e-")
        except InvalidInput:
            raise InvalidResponse() from None
        ids.add(event_id)
    return ids


def _skipped(result: dict[str, object]) -> int:
    skipped = result.get("skipped", 0)
    if type(skipped) is not int or skipped < 0:
        raise InvalidResponse()
    return skipped


def _helpers(result: dict[str, object], event_id: str) -> str:
    """Name the caller's helpers who still owe this request; an older server never sends them."""
    from .cli import _line, _record

    names = _record(result.get("helper_open", {})).get(event_id, [])
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise InvalidResponse()
    return ", ".join(_line(name) for name in names)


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
    return {"receipt": receipt, "line": f"{event_id} picked up ({label})"}
