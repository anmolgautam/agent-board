"""Actionable CLI text for the supported J1 error reasons."""

from argparse import Namespace
import re

from .errors import BoardError, error_reason, why_line
from .web_startup import WebRuntimeStartFailed

_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_CLAIM = re.compile(r"c-[1-9][0-9]{0,18}")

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

_OWNER_COMMANDS = {"repo": "board --as LEAD@HANDLE repo attach (add --branch BRANCH the first time)", "down": "board down"}

_RECOVERY_REASONS = {
    "active_elsewhere": "This identity is active elsewhere.",
    "many_bindings": "This window has several bindings for that identity.",
    "helper": "This identity belongs to a helper.",
    "no_binding": "This window has no binding for that identity.",
}


def _validated_id(value: object, pattern: re.Pattern[str], placeholder: str) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else placeholder


def fix_line(error: BoardError, args: Namespace | None) -> str | None:
    """Format a supported code and reason using only fixed text and validated IDs."""
    if isinstance(error, WebRuntimeStartFailed):
        return f"{error.code}: {error.reason.code}"
    if error.code == "invalid_input" and error.details.get("reason") == "vague_name":
        from .agent_kinds import safe_suggestion
        if suggestion := safe_suggestion(error.details.get("suggestion")):
            return f"invalid_input (vague_name). Try {suggestion} with matching role and focus. Reserved tool prefixes and slugs over 27 characters use other."
    if error.code == "owner_terminal_only" and args is not None and args.command in _OWNER_COMMANDS:
        return f"owner_terminal_only: Ask the owner to run {_OWNER_COMMANDS[args.command]} from a real terminal app."
    reason = error_reason(error.code, error.details.get("reason"))
    if reason in _RECOVERY_REASONS:
        return f"{error.code}: {_RECOVERY_REASONS[reason]} Fix: Ask the person who launched you for your selector."
    if (line := why_line(error.code, error.details.get("why"))) is not None:
        return line
    if error.code == "files_overlap" and args is not None and args.command == "task" and args.action in {"own", "grant"}:
        task = _validated_id(error.details.get("task_id"), _TASK, "")
        if task:
            return f"files_overlap: The path overlaps one owned by {task}."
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
    if error.code != "not_allowed":
        if error.code == "unreachable" and error.details.get("socket_refused") is True:
            return "unreachable: The board socket refused the connection. Check that the board is running and try again."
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
