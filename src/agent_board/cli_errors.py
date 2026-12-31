"""Actionable CLI text for the supported J1 error reasons."""

from argparse import Namespace
import os
import re

from . import cli_opencode, wrong_folder
from .errors import BoardError, error_reason, open_request, why_line
from .web_startup import PortInUse, WebRuntimeStartFailed

_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_CLAIM = re.compile(r"c-[1-9][0-9]{0,18}")

# How a chat asks for wake again, for each tool.
ENABLE_AGAIN = "board wake enable --codex-thread UUID (Claude Code: --claude-channel UUID; OpenCode: --opencode)"
_FRESH_CLAIM = "board task claim T --new-worktree --cause e-N"
_RESET_RECOVERY = "Post once on T and stop. The lead runs board task assign T --builder YOU --cause e-N to reset it."
_FIX_LINES = {
    "worktree_in_use": f"Another open claim or a generated path already uses that checkout. Fix: {_FRESH_CLAIM}.",
    "branch_required": "A working branch is required. Fix: pass --branch B (not main).",
    "unreachable": "No board is running in this state directory. Fix: ask the owner to run board up, or check BOARD_STATE.",
}
_NOT_ALLOWED_LINES = {
    "reclaim_limit": f"This review cycle used its recoveries. Fix: {_RESET_RECOVERY}",
    "stale_too_old": f"The claim is too old to recover. Fix: {_RESET_RECOVERY}",
    "holds_claim": "You hold another live claim. Fix: Finish or hand back that task first.",
    "not_lead": "Only the channel lead can do this. Fix: Ask the channel lead to run the command",
    "same_builder": "The replacement is the current builder. Fix: Assign a different builder",
    "reviewer_kind": "The builder and reviewer are the same kind. "
                     "Fix: Choose a reviewer or builder from another tool.",
}

_OWNER_COMMANDS = {
    "repo": "board --as LEAD@HANDLE repo attach (add --branch BRANCH the first time)", "down": "board down",
    "wake approve": "board wake approve NAME (the control-channel lead adds their own --as LEAD@HANDLE instead)",
    "wake move": "board wake move NAME --to CHAT",
}
_CONNECTION_LIMITS = {"BOARD_MAX_WAITERS": 1024, "BOARD_MAX_REQUESTS": 256}
_MAX_FD_EVIDENCE = 2**64 - 1

_RECOVERY_REASONS = {
    "active_elsewhere": "This identity is active elsewhere.",
    "many_bindings": "This window has several bindings for that identity.",
    "helper": "This identity belongs to a helper.",
    "no_binding": "This window has no binding for that identity.",
}
_MCP_REFUSAL_HINTS = {
    "limit_reached": "Use an existing agent if joining, or wait for board capacity before trying again.",
    "op_key_reused": "Use a new op_key for a different write.",
    "connection_unknown": "The next board call can use a fresh connection. Use board_read to check the task before resending a write.",
}


def _validated_id(value: object, pattern: re.Pattern[str], placeholder: str) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else placeholder


def _fd_evidence(value: object, *, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= _MAX_FD_EVIDENCE


def capacity_details(details: dict[str, object]) -> dict[str, object] | None:
    """Keep only the fixed reason and bounded fields of a startup capacity error."""
    reason = details.get("why")
    if reason == "fd_limit_too_low":
        required = details.get("required")
        if not _fd_evidence(required, minimum=1) or not {"soft", "hard"}.issubset(details):
            return None
        soft, hard = details["soft"], details["hard"]
        if any(limit is not None and not _fd_evidence(limit) for limit in (soft, hard)):
            return None
        return {"why": reason, "required": required, "soft": soft, "hard": hard}
    if reason == "invalid_connection_limit":
        setting = details.get("setting")
        if not isinstance(setting, str) or (maximum := _CONNECTION_LIMITS.get(setting)) is None:
            return None
        if not _fd_evidence(details.get("minimum")) or details["minimum"] != 1:
            return None
        if not _fd_evidence(details.get("maximum")) or details["maximum"] != maximum:
            return None
        return {"why": reason, "setting": setting, "minimum": 1, "maximum": maximum}
    if reason == "fd_limit_unavailable":
        return {"why": reason}
    return None


def _capacity_line(details: dict[str, object]) -> str:
    reason = details["why"]
    if reason == "fd_limit_too_low":
        soft, hard = ("unlimited" if details[key] is None else str(details[key]) for key in ("soft", "hard"))
        return (
            f"invalid_input: fd_limit_too_low. Need {details['required']} open file descriptors"
            f" (soft limit {soft}, hard limit {hard}). Lower BOARD_MAX_WAITERS or BOARD_MAX_REQUESTS."
        )
    if reason == "invalid_connection_limit":
        return f"invalid_input: invalid_connection_limit. Set {details['setting']} to an integer from 1 to {details['maximum']}."
    return "invalid_input: fd_limit_unavailable. Could not measure open file descriptors."


def _lost_selector_line(error: BoardError, args: Namespace) -> str | None:
    """Say what a chat that lost its selector does next, without naming the newer session."""
    if args.command == "wake" and args.action == "confirm":
        if error.code in {"explicit_identity", "no_window"}:
            return (f"{error.code}: The board does not guess which agent a chat is. Fix: run the whole command from the "
                    "confirmation message, board --as NAME@HANDLE wake confirm CODE.")
        if error.code == "session_replaced":
            return ("session_replaced: This selector's session has ended, and its wake request with it. Fix: with the newest "
                    "selector printed in this chat, request wake again with board --as NAME@HANDLE wake enable --codex-thread UUID "
                    "(Claude Code: --claude-channel UUID; OpenCode: --opencode).")
    if args.command == "join" and args.resume is not None and error.code == "session_replaced":
        return ("session_replaced: A newer session replaced this one. Fix: use the newest selector printed in this chat, "
                "or ask the person who launched you for it.")
    return None


def _at_owner_terminal() -> bool:
    # cli_lifecycle imports this module at load time.
    from . import cli_lifecycle

    return cli_lifecycle.owner_terminal()


def _join_again(args: Namespace | None) -> str | None:
    """Return the refused new join as it was typed. Any other command has no join to repeat."""
    if args is None or args.command != "join" or args.resume is not None:
        return None
    return wrong_folder.join_command(
        name=args.name, parent=args.selector, helper=args.helper, kind=args.kind, tool=args.tool, role=args.role,
        focus=args.focus, team=args.team, channels=args.channel)


def _chat_in_use(error: BoardError) -> str:
    """Say who has the wake of this chat. The board names an agent only to a reader who shares a channel with it."""
    if not isinstance(holder := error.details.get("name"), str):
        return (f"{error.code}: This chat is already set up for wake as another agent.\n"
                "Fix: Turn wake off under the name this chat used before, then enable it again.")
    return (f"{error.code}: This chat is already set up for wake as {holder}.\n"
            f"Fix: Run board --as {holder}@HANDLE wake disable in this chat, or ask the channel lead to run"
            f" board wake disable {holder}. Then enable wake again.")


def fix_line(error: BoardError, args: Namespace | None) -> str | None:
    """Format a supported code and reason using only fixed text and validated IDs."""
    if isinstance(error, WebRuntimeStartFailed):
        return f"{error.code}: {error.reason.code}"
    if isinstance(error, PortInUse):
        return (f"port_in_use: Another program uses port {error.details['port']}. Fix: Run board serve --port N with a free port "
                "in its own terminal and keep it open. Then run board open in a second terminal.")
    if error.code == "invalid_input" and (startup := capacity_details(error.details)) is not None:
        return _capacity_line(startup)
    if error.code == "invalid_input" and error.details.get("reason") == "vague_name":
        from .agent_kinds import safe_suggestion
        if suggestion := safe_suggestion(error.details.get("suggestion")):
            return f"invalid_input (vague_name). Try {suggestion} with matching role and focus. Reserved tool prefixes and slugs over 27 characters use other."
    if error.code == "wrong_repo":
        return wrong_folder.line(error.details, _join_again(args))
    if error.code == "not_git_root" and args is not None:
        checked = getattr(args, "worktree", None) or (os.getcwd() if args.command in {"join", "repo", "up"} else None)
        if checked is not None:
            return wrong_folder.not_root(checked)
    if error.code == "owner_terminal_only" and args is not None:
        command = f"wake {args.action}" if args.command == "wake" else args.command
        if command in _OWNER_COMMANDS:
            return f"owner_terminal_only: Ask the owner to run {_OWNER_COMMANDS[command]} from a real terminal app."
    if args is not None and (line := _lost_selector_line(error, args)) is not None:
        return line
    reason = error_reason(error.code, error.details.get("reason"))
    if reason == "other_chat":
        return cli_opencode.not_its_chat(error.details.get("name"), cli_opencode.chat_id(os.environ)) or why_line(error.code, reason)
    if reason == "opencode_family_chat" and (line := cli_opencode.family_chat(error.details)) is not None:
        return line
    if reason == "chat_in_use":
        return _chat_in_use(error)
    if reason in ("invalid_cursor", "no_chat", "parent_chat", "helper_uses_parent") or (
        reason is not None and reason.startswith(("opencode_", "wake_"))
    ):
        return why_line(error.code, reason)
    if reason == "not_bound_here":
        return "Join this connection or select one of its bound agent names."
    if reason in _MCP_REFUSAL_HINTS:
        return _MCP_REFUSAL_HINTS[reason]
    if reason in _RECOVERY_REASONS:
        return f"{error.code}: {_RECOVERY_REASONS[reason]} Fix: Ask the person who launched you for your selector."
    if (line := why_line(error.code, error.details.get("why"))) is not None:
        current = open_request(error.details)
        return f"{line} The open review request is {current['open_request']}." if current else line
    if error.code == "files_overlap" and args is not None and args.command == "task" and args.action in {"own", "grant"}:
        task = _validated_id(error.details.get("task_id"), _TASK, "")
        if task:
            return f"files_overlap: The path overlaps one owned by {task}."
    if error.code == "files_overlap" and (task := _validated_id(error.details.get("task_id"), _TASK, "")):
        return (f"files_overlap: Unfinished task {task} owns a file of this task. Fix: Finish {task} first, or ask the lead to close it"
                " with board task cancel T --reason R.")
    if error.code == "no_team" and args is not None and args.command == "join":
        return "no_team: Ask a channel member to run board who --channel CHANNEL, then retry with an existing --team TEAM."
    if args is not None and args.command == "task" and args.action == "move":
        hints = {
            "invalid_transition": "Move a ready or stale task. For a live builder, wait until its claim expires.",
            "claim_changed": "Read the handoff again. Confirm the source claim, team and committed checkout before retrying.",
            "invalid_input": "Choose a different destination team and a cause event on this task.",
            "no_team": "Run board who --channel CHANNEL to find an existing team on the task's channel.",
            "cause_reused": "Repeat the original move arguments or choose the event prompting this new move.",
        }
        if error.code in hints:
            return f"{error.code}: {hints[error.code]}"
    if args is not None and args.command == "task" and args.action == "claim" and error.code == "claim_changed":
        return f"claim_changed: The checkout does not contain the old head. Fix: {_FRESH_CLAIM}."
    if args is not None and args.command == "task" and args.action == "assign" and error.code == "claim_changed":
        return "claim_changed: The task changed while you acted. Fix: Check board handoff T, then run the command again."
    if error.details.get("reclaim_lost") is True:
        return (f"{error.code}: Recovery may have succeeded. Fix: Stop editing. Run board join NAME --resume, "
                "then board task claim T from the worktree.")
    if error.code == "unreachable" and isinstance(log := error.details.get("log"), str):
        shown = "".join(char if char.isprintable() else " " for char in log)
        return f"unreachable: The board did not start. Fix: Read the last lines of {shown}."
    if error.code != "not_allowed":
        stopped = error.details.get("socket_refused") is True or error.details.get("socket_absent") is True
        if error.code == "unreachable" and stopped and args is not None and _at_owner_terminal():
            return "unreachable: The board is not running. Fix: Run board up."
        if error.code == "unreachable" and error.details.get("socket_refused") is True:
            return "unreachable: The board is not running. Fix: ask the owner to run board up."
        if error.code == "unreachable" and error.details.get("socket_absent") is not True:
            return None
        line = _FIX_LINES.get(error.code)
        return None if line is None else f"{error.code}: {line}"

    if reason == "not_lead" and args is not None and args.command == "task" and args.action == "cancel":
        return "not_allowed: Ask the channel lead or this task's team coordinator to cancel it."
    if reason == "other_worktree":
        if args is not None and args.command == "task" and args.action == "claim":
            return f"not_allowed: That checkout overlaps the retired checkout of this task. Fix: {_FRESH_CLAIM} from the continuation commit."

        task, claim = "T", "c-N"
        if args is not None and args.command == "takeover":
            task = _validated_id(args.task, _TASK, task)
            claim = _validated_id(args.from_claim or error.details.get("takeover_from_claim"), _CLAIM, claim)
        return (
            f"not_allowed: That checkout overlaps the current claim. Fix: board takeover {task} --from {claim} "
            "--worktree <a different path>"
        )
    line = _NOT_ALLOWED_LINES.get(reason) if reason is not None else None
    return None if line is None else f"not_allowed: {line}"
