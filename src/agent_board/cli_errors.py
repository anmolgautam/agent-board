"""Actionable CLI text for the supported J1 error reasons."""

from argparse import Namespace
import re

from .errors import BoardError, error_reason, why_line

_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_CLAIM = re.compile(r"c-[1-9][0-9]{0,18}")

_FIX_LINES = {
    "branch_required": "A working branch is required. Fix: pass --branch B (not main).",
    "unreachable": "No board is running in this state directory. Fix: ask the owner to run board up, or check BOARD_STATE.",
}
_NOT_ALLOWED_LINES = {
    "reclaim_limit": "This review cycle has reached its recovery limit. Fix: Ask the lead to reassign the task",
    "stale_too_old": "The claim is too old to recover. Fix: Ask the lead to reassign the task",
    "holds_claim": "This window holds another claim. Fix: Finish that task before reclaiming",
    "not_lead": "Only the channel lead can do this. Fix: Ask the channel lead to run the command",
    "same_builder": "The replacement is the current builder. Fix: Assign a different builder",
    "reviewer_kind": "The replacement builder must differ in kind from the reviewer. "
                     "Fix: Assign a builder of a different kind from the reviewer",
}


def _validated_id(value: object, pattern: re.Pattern[str], placeholder: str) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else placeholder


def fix_line(error: BoardError, args: Namespace | None) -> str | None:
    """Format a supported code and reason using only fixed text and validated IDs."""
    if error.code == "invalid_input" and error.details.get("reason") == "vague_name":
        from .agent_kinds import safe_suggestion
        if suggestion := safe_suggestion(error.details.get("suggestion")):
            return f"invalid_input (vague_name). Try {suggestion} with matching role and focus. Reserved tool prefixes and slugs over 27 characters use other."
    if (line := why_line(error.code, error.details.get("why"))) is not None:
        return line
    if error.code == "files_overlap" and args is not None and args.command == "task" and args.action in {"own", "grant"}:
        task = _validated_id(error.details.get("task_id"), _TASK, "")
        if task:
            return f"files_overlap: The path overlaps one owned by {task}."
    if args is not None and args.command == "task" and args.action == "move":
        hints = {
            "invalid_transition": "Move a ready or stale task. For a live builder, wait until its claim expires.",
            "claim_changed": "Read the handoff again. Confirm the source claim, team and committed checkout before retrying.",
            "invalid_input": "Choose a different destination team and a cause event on this task.",
            "no_team": "Choose an existing team on the task's channel.",
            "cause_reused": "Repeat the original move arguments or choose the event prompting this new move.",
        }
        if error.code in hints:
            return f"{error.code}: {hints[error.code]}"
    if args is not None and args.command == "task" and args.action == "claim" and error.code == "claim_changed":
        return "claim_changed: Read the handoff and choose a checkout containing its continuation or release commit."
    if error.details.get("reclaim_lost") is True:
        return f"{error.code}: Recovery may have succeeded. Stop editing. Fix: Ask the lead to check and reassign."
    if error.code != "not_allowed":
        if error.code == "unreachable" and error.details.get("socket_absent") is not True:
            return None
        line = _FIX_LINES.get(error.code)
        return None if line is None else f"{error.code}: {line}"

    reason = error_reason(error.code, error.details.get("reason"))
    if reason == "not_lead" and args is not None and args.command == "task" and args.action == "cancel":
        return "not_allowed: Ask the channel lead or this task's team coordinator to cancel it."
    if reason == "other_worktree":
        if args is not None and args.command == "task" and args.action == "claim":
            return "not_allowed: Use a separate checkout containing the continuation commit shown in the handoff."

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
