"""CLI requests and output for the wake commands (pickup moved to cli_ack)."""

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
import re

from .client import Client, InvalidResponse
from .errors import BoardError, InvalidInput, InvalidTransition, NotAllowed
from .store_identity import canonical_name

CHANNEL_NOT_CONNECTED = (
    "This selector's terminal channel is not connected for that binding. "
    "Run board wake channel-setup with your current selector, launch Claude with the new line, "
    "then run the enable command it prints."
)


class _ChannelNotConnected(InvalidTransition):
    """A terminal-channel enable refused while parent routing is off: the binding's connector is not live."""

    hint = CHANNEL_NOT_CONNECTED


_UNAVAILABLE_WAKE = {
    "terminal_channel_required": "Start this agent in Claude Code in a terminal with the board channel to wake it.",
    "channel_disconnected": "Channel disconnected. In Claude Code, open /mcp and reconnect agent-board.",
    "unsupported_tool": "This tool cannot be woken while idle yet.",
    "codex_unavailable": "Codex wake is off on this machine. See board wake show.",
}


class _ChannelDisconnected(_ChannelNotConnected):
    """The saved binding still stands and only its connector dropped, so the step is the one wake show names."""

    hint = _UNAVAILABLE_WAKE["channel_disconnected"]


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


def _timestamp(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidResponse()
    try:
        return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError) as exc:
        raise InvalidResponse() from exc


def _wake_value(reply: dict[str, object], key: str) -> str:
    value = _field(reply, key)
    if value is None:
        return "-"
    if not isinstance(value, str) or (key == "thread" and re.fullmatch(r"…[0-9a-f]{4}", value) is None):
        raise InvalidResponse()
    return _line(value)


def _wake_binding(result: dict[str, object]) -> str:
    thread = _wake_value(result, "thread")
    if result.get("method") == "claude_channel":
        if thread != "-":
            raise InvalidResponse()
        return " (Claude terminal channel)"
    return f" (codex thread {thread})" if thread != "-" else ""


def _pending_approval(result: dict[str, object], agent: str) -> str:
    channel = result.get("control_channel")
    if not isinstance(channel, str):
        return ""
    lead = result.get("approval_lead")
    if not isinstance(lead, str):
        return f"; control channel {_line(channel)} has no lead"
    return (f"; {_line(lead)} leads control channel {_line(channel)}. "
            f"With the owner's assent, they run board wake approve {agent}.")


def _wake_format(action: str, result: dict[str, object]) -> tuple[str, int]:
    agent = _line(_text(result, "agent"))
    match action:
        case "enable":
            state = _text(result, "state")
            binding = _wake_binding(result)
            if state == "pending":
                return f"wake pending approval for {agent}{binding}{_pending_approval(result, agent)}", 0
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
            binding = _wake_binding(result)
            reason = result.get("unavailable_reason")
            explanation = _UNAVAILABLE_WAKE.get(reason) if isinstance(reason, str) else None
            suffix = f" | {explanation}" if explanation else ""
            if result.get("wake") == "pending":
                suffix = _pending_approval(result, agent)
            if "binding_state" in result:
                suffix += f" | binding {_line(_text(result, 'binding_state'))}"
                if result.get("delivery_state"):
                    suffix += f" | {_line(_text(result, 'delivery_state'))}"
                for key, label in (("sent_at", "sent"), ("received_at", "received"), ("expires_at", "expires")):
                    if result.get(key) is not None:
                        suffix += f" | {label} {_timestamp(result[key])}"
            pauses = result.get("pauses", [])
            if not isinstance(pauses, list):
                raise InvalidResponse()
            for raw in pauses:
                pause = _record(raw)
                suffix += (
                    f"\nPaused {_line(_text(pause, 'task'))}: {_line(_text(pause, 'first'))} / "
                    f"{_line(_text(pause, 'second'))} since {_timestamp(pause.get('since'))}"
                )
            return (f"{agent} wake {_wake_value(result, 'wake')}{binding} | "
                    f"handshake {_wake_value(result, 'handshake')} | parent route {_wake_value(result, 'parent_route')}{suffix}"), 0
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
            field, binding = ("codex_thread", args.codex_thread) if args.claude_channel is None else ("claude_channel", args.claude_channel)
            hide(binding)
            result = _enable(client, field, binding)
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


def _enable(client: Client, field: str, binding: str) -> dict[str, object]:
    """Enable wake; tell a disconnected terminal channel apart from parent routing by one existing read.

    The server refuses both with the same ``invalid_transition``. Only a Claude channel can be the
    disconnected case; if the read fails, the original refusal and its hint stand.
    """
    try:
        if field == "claude_channel":
            return client.request("POST", "/wake/enable", claude_channel=binding)
        return client.request("POST", "/wake/enable", codex_thread=binding)
    except InvalidTransition as error:
        if field != "claude_channel":
            raise
        try:
            wake = client.request("GET", "/wake")
        except BoardError:
            raise error from None
        if wake.get("parent_route") == "on":
            raise
        if wake.get("unavailable_reason") == "channel_disconnected":
            raise _ChannelDisconnected(**error.details) from error
        raise _ChannelNotConnected(**error.details) from error


def error_hint(args: argparse.Namespace, error: BoardError) -> str | None:
    """Explain how to recover from wake errors."""
    if args.command != "wake":
        return None
    if args.action == "approve" and error.code == "not_allowed" and isinstance(channel := error.details.get("control_channel"), str):
        try:
            target = canonical_name(args.name)
        except (InvalidInput, NotAllowed):
            target = "NAME"
        return (f"Ask the lead of control channel {_line(channel)} to run board --as LEAD@HANDLE "
                f"wake approve {target} with their own selector and the owner's consent.")
    if error.code == "not_found":
        return "If the board predates W2, ask the lead to restart it on the current version."
    if isinstance(error, _ChannelNotConnected):
        return error.hint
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
