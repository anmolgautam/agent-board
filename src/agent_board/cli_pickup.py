"""CLI requests and output for pickup and wake commands."""

import argparse
from collections.abc import Callable
import re
from urllib.parse import quote

from .client import Client, InvalidResponse
from .errors import BoardError


def _line(text: object) -> str:
    return "".join(char if char.isprintable() else " " for char in str(text)).strip()


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise InvalidResponse()
    return value


def _field(record: dict[str, object], key: str) -> object:
    try:
        return record[key]
    except KeyError:
        raise InvalidResponse() from None


def _text(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str):
        raise InvalidResponse()
    return value


def pickup(
    args: argparse.Namespace, client: Client,
) -> tuple[dict[str, object], dict[str, object], str]:
    """Request pickup and validate the exact event before rendering."""
    event = quote(args.event, safe="")
    result = client.request("POST", f"/events/{event}/pickup", commit=args.commit)
    request = _record(_field(result, "request"))
    data = _record(_field(request, "data"))
    subject = _line(_text(request, "subject"))
    match _text(request, "type"):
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
    if request_id != args.event or _text(receipt, "type") != "pickup" or _text(receipt, "cause") != request_id:
        raise InvalidResponse()
    return result, request, f"picked up {_line(request_id)} ({label})"


def _wake_value(reply: dict[str, object], key: str) -> str:
    value = _field(reply, key)
    if value is None:
        return "-"
    if not isinstance(value, str) or (key == "thread" and re.fullmatch(r"…[0-9a-f]{4}", value) is None):
        raise InvalidResponse()
    return _line(value)


def _wake_format(action: str, result: dict[str, object]) -> tuple[str, int]:
    agent = _line(_text(result, "agent"))
    match action:
        case "enable":
            state = _text(result, "state")
            thread = _wake_value(result, "thread")
            binding = f" (codex thread {thread})" if thread != "-" else ""
            if state == "pending":
                return f"wake pending approval for {agent}{binding}", 0
            if state != "approved":
                raise InvalidResponse()
            extra = "; handshake queued, confirm it in this window" if result.get("handshake") == "queued" else ""
            return f"wake approved for {agent}{binding}{extra}", 0
        case "approve":
            if _text(result, "state") != "approved":
                raise InvalidResponse()
            if result.get("handshake") == "queued":
                return f"wake approved for {agent}; handshake queued", 0
            return f"wake approved for {agent}; ask {agent} or its channel lead to run board wake show for status", 0
        case "confirm":
            match _text(result, "state"):
                case "verified":
                    return f"wake verified for {agent}", 0
                case "failed":
                    return "wake confirm failed; run board wake enable again", 1
                case "expired":
                    return "wake handshake expired; run board wake enable again", 1
            raise InvalidResponse()
        case "disable":
            approval = _text(result, "approval")
            if approval == "kept":
                return f"wake off for {agent} (approval kept)", 0
            if approval == "revoked":
                return f"wake off for {agent} (approval revoked; the next enable needs approval)", 0
            raise InvalidResponse()
        case "show":
            thread = _wake_value(result, "thread")
            binding = f" (codex thread {thread})" if thread != "-" else ""
            return (f"{agent} wake {_wake_value(result, 'wake')}{binding} | "
                    f"handshake {_wake_value(result, 'handshake')} | parent route {_wake_value(result, 'parent_route')}"), 0
        case "parent-route":
            route = _text(result, "parent_route")
            if route == "on":
                return f"parent route on for {agent} (copies to {_line(_text(result, 'parent'))})", 0
            if route == "off":
                return f"parent route off for {agent}", 0
    raise InvalidResponse()


def wake(
    args: argparse.Namespace, client: Client, hide: Callable[[str], None],
) -> tuple[dict[str, object], str, int]:
    """Execute a wake action and format its committed outcome."""
    match args.action:
        case "enable":
            hide(args.codex_thread)
            result = client.request("POST", "/wake/enable", codex_thread=args.codex_thread)
        case "confirm":
            hide(args.nonce)
            result = client.request("POST", "/wake/confirm", nonce=args.nonce)
        case "show":
            result = client.request("GET", "/wake", agent=args.name)
        case _:
            fields = {"agent": args.name}
            if args.action == "parent-route":
                fields["route"] = args.route
            result = client.request("POST", f"/wake/{args.action}", **fields)
    text, status = _wake_format(args.action, result)
    return result, text, status


def error_hint(args: argparse.Namespace, error: BoardError) -> str | None:
    """Explain how to recover from pickup and wake errors."""
    if args.command == "pickup" and error.code == "not_found":
        return "Check the event id. If the board predates W2, ask the lead to restart it on the current version."
    if args.command != "wake":
        return None
    if error.code == "not_found":
        return "If the board predates W2, ask the lead to restart it on the current version."
    if error.code == "invalid_transition":
        if args.action == "enable":
            return "Turn parent routing off first (board wake parent-route off)"
        if args.action == "parent-route" and args.route == "on":
            return "Turn wake-ups off first (board wake disable)"
    if error.details.get("ambiguous_write") is True:
        if args.action == "approve":
            return "Ask the agent or its channel lead to run board wake show before retrying."
        if args.action in {"enable", "confirm"}:
            return "Run board wake show before retrying."
    return None
