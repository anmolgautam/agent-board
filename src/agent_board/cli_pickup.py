"""CLI requests and output for the wake commands (pickup moved to cli_ack)."""

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
import math
import os
import re

from . import cli_opencode, cli_owner
from .cli_errors import ENABLE_AGAIN
from .client import Client, InvalidResponse
from .errors import BoardError, InvalidInput, InvalidTransition, NotAllowed
from .next_steps import CODEX_OFF
from .paths import Paths
from .store_common import _id_number
from .store_identity import canonical_name
from .wake_methods import DEFAULT_METHOD, capabilities, is_wake_method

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
    **{reason: off.for_agent for reason, off in CODEX_OFF.items()},
}


class _ChannelDisconnected(_ChannelNotConnected):
    """The saved binding still stands and only its connector dropped, so the step is the one wake show names."""

    hint = _UNAVAILABLE_WAKE["channel_disconnected"]


_REQUEST_AGAIN = f"request wake again with {ENABLE_AGAIN}"


class OwnerStopped(BoardError):
    """The owner's command ended without a state change."""

    hint = ""


class _WakeNotPending(OwnerStopped):
    """The named agent has no request that can be approved."""

    code = "wake_not_pending"
    hint = (
        "No wake request from that agent is waiting for approval. Check the name with board who, or ask the agent to run "
        f"{ENABLE_AGAIN}."
    )


class _WakeNotConfirmed(OwnerStopped):
    """The owner did not type the agent's name."""

    code = "wake_not_confirmed"
    hint = "Nothing was approved. To approve, run the command again and type the agent's name exactly as shown."


class _WakeRequestChanged(OwnerStopped):
    """The binding on screen is no longer the pending one."""

    code = "wake_request_changed"
    hint = "That request changed or was settled while you were confirming it, so this command approved nothing. Run it again to see the current request."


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


def _clock_time(value: object) -> str:
    """Return the local time of day of a moment within the next day."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidResponse()
    try:
        return datetime.fromtimestamp(value).strftime("%H:%M")
    except (OverflowError, OSError, ValueError) as exc:
        raise InvalidResponse() from exc


def _wake_value(reply: dict[str, object], key: str) -> str:
    value = _field(reply, key)
    if value is None:
        return "-"
    if not isinstance(value, str) or (key == "thread" and re.fullmatch(r"…[0-9A-Za-z]{4}", value) is None):
        raise InvalidResponse()
    return _line(value)


def _wake_binding(result: dict[str, object]) -> str:
    thread = _wake_value(result, "thread")
    method = result.get("method") or DEFAULT_METHOD
    if not isinstance(method, str) or not is_wake_method(method):
        raise InvalidResponse()
    ability = capabilities(method)
    if not ability.names_chat:
        if thread != "-":
            raise InvalidResponse()
        return f" ({ability.label})"
    return f" ({ability.label} {thread})" if thread != "-" else ""


def _owner_approves(result: dict[str, object]) -> bool:
    method = result.get("method") or DEFAULT_METHOD
    return isinstance(method, str) and is_wake_method(method) and capabilities(method).owner_approves


def _pending_approval(result: dict[str, object], agent: str) -> str:
    if _owner_approves(result):
        return f". {cli_opencode.owner_command(agent)}"
    channel = result.get("control_channel")
    if not isinstance(channel, str):
        return ""
    lead = result.get("approval_lead")
    owner = f"The owner can run board wake approve {agent} in their own terminal."
    if not isinstance(lead, str):
        return f"; control channel {_line(channel)} has no lead. {owner}"
    return (f"; {_line(lead)} leads control channel {_line(channel)}. "
            f"With the owner's assent, they run board wake approve {agent}. {owner}")


def not_sent(result: dict[str, object], who: str = "") -> str | None:
    """Say that the limit kept the confirmation back and when to ask again, or nothing if it did not.

    ``who`` names the agent when somebody else reads this.
    """
    free_at = result.get("next_confirmation_at")
    if free_at is None:
        return None
    if isinstance(free_at, bool) or not isinstance(free_at, (int, float)) or not math.isfinite(free_at):
        raise InvalidResponse()
    # The clock shows whole minutes, and one that is too early would meet the limit again.
    minute = _clock_time(math.ceil(free_at / 60) * 60)
    again = f"{who} enables wake again in its chat" if who else "An earlier confirmation no longer works. Enable wake again in this chat"
    return f"No confirmation was sent, because the board limits how often it sends one. {again} from {minute} on."


def wake_text(action: str, result: dict[str, object]) -> str:
    """Return what the wake command prints for this answer of the board."""
    return _wake_format(action, result)[0].strip()


def _wake_format(action: str, result: dict[str, object]) -> tuple[str, int]:
    agent = _line(_text(result, "agent"))
    match action:
        case "enable":
            state = _text(result, "state")
            binding = _wake_binding(result)
            if state == "pending" and _owner_approves(result):
                return f"wake pending approval for {agent}{binding}{cli_opencode.show_owner(agent, _wake_value(result, 'thread'))}", 0
            if state == "pending":
                return f"wake pending approval for {agent}{binding}{_pending_approval(result, agent)}", 0
            if state != "approved":
                raise InvalidResponse()
            extra = "; handshake queued, confirm it in this window" if result.get("handshake") == "queued" else ""
            if held := not_sent(result):
                extra = f". {held}"
            return f"wake approved for {agent}{binding}{extra}", 0
        case "approve":
            if _text(result, "state") != "approved":
                raise InvalidResponse()
            if result.get("handshake") == "queued":
                return f"wake approved for {agent}; handshake queued", 0
            if held := not_sent(result, agent):
                return f"wake approved for {agent}. {held}", 0
            return f"wake approved for {agent}; ask {agent} or its channel lead to run board wake show for status", 0
        case "confirm":
            match _text(result, "state"):
                case "verified":
                    return f"wake verified for {agent}", 0
                case "failed":
                    return f"wake confirm failed; {_REQUEST_AGAIN}", 1
                case "expired":
                    return f"wake handshake expired; {_REQUEST_AGAIN}", 1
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
            wake = _wake_value(result, "wake")
            is_confirmed = result.get("binding_state") != "awaiting_verification"
            if isinstance(reason, str) and (words := cli_opencode.waits(reason if is_confirmed else cli_opencode.not_confirmed(reason))):
                suffix = f" | {words}"
                if wake in ("unavailable", "held"):
                    wake += f" ({reason})"
            if result.get("wake") == "pending":
                suffix = _pending_approval(result, agent)
            if "binding_state" in result:
                suffix += f" | binding {_line(_text(result, 'binding_state'))}"
                if result.get("delivery_state"):
                    suffix += f" | {_line(_text(result, 'delivery_state'))}"
                    if result.get("next_wake_at") is not None:
                        suffix += f", next wake possible at {_clock_time(result['next_wake_at'])}"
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
            return (f"{agent} wake {wake}{binding} | "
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
        case "enable" if args.opencode:
            chat = cli_opencode.required_chat_id(os.environ)
            result = client.request("POST", "/wake/enable", opencode_session=chat, opencode_pids=cli_opencode.process_ids())
            hide(chat)  # A refusal may name this chat: the owner needs its whole id to move the agent here.
        case "enable":
            field, binding = ("codex_thread", args.codex_thread) if args.claude_channel is None else ("claude_channel", args.claude_channel)
            hide(binding)
            result = _enable(client, field, binding)
        case "confirm":
            hide(args.nonce)
            # The board compares it for an OpenCode binding and ignores it for any other.
            confirmation = {"nonce": args.nonce}
            if (own_chat := cli_opencode.chat_id(os.environ)) is not None:
                hide(own_chat)
                confirmation["opencode_session"] = own_chat
            result = client.request("POST", "/wake/confirm", **confirmation)
        case "show":
            result = client.request("GET", "/wake", agent=args.name)
        case _:
            fields = {"agent": args.name}
            if args.action == "parent-route":
                fields["route"] = args.route
            result = client.request("POST", f"/wake/{args.action}", **fields)
    text, status = _wake_format(args.action, result)
    return result, text, status


def _waiting(seconds: object) -> str:
    if type(seconds) is not int or seconds < 0:
        raise InvalidResponse()
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if count := seconds // size:
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "less than a minute"


def _owner_question(shown: dict[str, object]) -> str:
    """Render the pending request the owner is about to approve."""
    agent, method = _line(_text(shown, "agent")), _text(shown, "method")
    channels = _field(shown, "channels")
    if not is_wake_method(method) or not isinstance(channels, list):
        raise InvalidResponse()
    ability = capabilities(method)
    codex = ability.names_chat
    wakes = [f"  Wakes: {'Codex chat ' + _wake_value(shown, 'thread') if codex else 'Claude terminal'}"]
    warning: list[str] = []
    if ability.owner_approves:
        wakes, warning = cli_opencode.question(_line(_text(shown, "title")), _wake_value(shown, "thread"), _line(_text(shown, "folder")))
    elif codex:
        warning = ["Wake messages can appear in that chat as if you typed them."]
    lines = [
        f"Wake request from {agent}",
        f"  Tool: {_line(_text(shown, 'tool'))}",
        *wakes,
        f"  Channels: {', '.join(map(_line, channels))}",
        f"  Waiting: {_waiting(_field(shown, 'pending_seconds'))}",
    ]
    return "\n".join([*lines, *warning, f"Type {agent} to approve: "])


def resume_as_owner(args: argparse.Namespace, paths: Paths, selected: str | None) -> tuple[dict[str, object], str]:
    """Resume wake delivery for a paused pair on one task."""
    _id_number(args.task, "T")
    result = cli_owner.owner_operation(paths, selected, lambda client: client.request(
        "POST", "/owner/wake/resume", task=args.task, first=args.first, second=args.second,
    ))
    task, first, second = (_line(_text(result, field)) for field in ("task", "first", "second"))
    return result, f"Resumed wake delivery on {task} for {first} and {second}."


def approve_as_owner(paths: Paths, name: str) -> tuple[dict[str, object], str]:
    """Show the pending request in the owner's terminal and approve it once they type the agent's name."""
    def send(agent: str, request: str | None = None) -> dict[str, object]:
        return cli_owner.owner_operation(paths, None, lambda client: client.request(
            "POST", "/owner/wake/approve", agent=agent, request=request,
        ))

    try:
        shown = send(name)
    except NotAllowed:
        raise _WakeNotPending() from None
    agent, request = _text(shown, "agent"), _text(shown, "request")
    if cli_owner.typed_answer(_owner_question(shown)) != agent:
        raise _WakeNotConfirmed()
    try:
        result = send(agent, request)
    except NotAllowed:
        raise _WakeRequestChanged() from None
    return result, _wake_format("approve", result)[0]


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
    if args.command != "wake" or str(error.details.get("reason")).startswith("opencode_"):
        return None
    if args.action == "approve" and error.code == "not_allowed" and isinstance(channel := error.details.get("control_channel"), str):
        try:
            target = canonical_name(args.name)
        except (InvalidInput, NotAllowed):
            target = "NAME"
        return (f"Ask the lead of control channel {_line(channel)} to run board --as LEAD@HANDLE "
                f"wake approve {target} with their own selector and the owner's consent. "
                f"The owner can run board wake approve {target} in their own terminal.")
    if error.code == "not_found":
        return "If the board predates W2, ask the lead to restart it on the current version."
    if isinstance(error, (_ChannelNotConnected, OwnerStopped)):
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
        if args.action == "move":
            return "The agent may have moved. Run the command again to see which chat it belongs to now."
    return None
