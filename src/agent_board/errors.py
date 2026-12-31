"""Stable errors shared by the store and its callers."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import re
from typing import Any


# Why an OpenCode chat cannot be bound, approved or confirmed now: (what is wrong, how to fix it).
_OPENCODE_WHY: dict[str, tuple[str, str]] = {
    "opencode_missing": ("The OpenCode program was not found.", "Write its full path in the file opencode-path in the board's home folder."),
    "opencode_guard": ("This computer cannot stop the OpenCode command from starting OpenCode, so wake is off for it.", "Listen with board wait instead."),
    "opencode_version": ("This OpenCode version is not supported.", "Use version 2.1.4 or a later 2.x version."),
    "opencode_stopped": ("OpenCode is not running, so the board cannot tell which chat this is.", "Open OpenCode and run this again."),
    "opencode_not_local": ("OpenCode accepts connections from other computers.", "Set it back to this computer only."),
    "opencode_unclear": ("The board could not read this chat or its project folder.",
                         "Run this again. If it stays, run git status in that folder, or update OpenCode."),
    "opencode_busy": ("The board is still waiting for an earlier answer from OpenCode.", "Run this again in a few seconds."),
    "opencode_gone": ("That chat no longer exists.", "Enable wake again from an open chat."),
    "opencode_archived": ("That chat is archived.", "Restore it in OpenCode and run this again."),
    "opencode_moved": ("That chat now works in another project.", "Move it back or enable wake again."),
    "opencode_other_project": ("This chat works in another project than your channel.", "Open a chat in the channel's project and enable there."),
    "opencode_no_project": ("This channel has no attached project.", "Attach this project to the channel first with board repo attach."),
    "opencode_private": ("This chat runs in its own private OpenCode server, which the board cannot reach.",
                         "Reopen it without --standalone, then enable again."),
    "opencode_sub_agent": ("This is a sub-agent's chat.", "Enable wake from the main chat."),
    "opencode_no_chat": ("This shell has no OpenCode chat id.", "Run this command from the OpenCode chat itself."),
    "opencode_same_chat": ("The agent already belongs to that chat.", "Resume it there."),
    "opencode_other_tool": ("That agent does not use OpenCode, so it has no chat to move.", "Check the name with board who."),
    "opencode_move_gone": ("OpenCode cannot find the chat to move to.", "Open that chat in OpenCode, check its id and run this again."),
    "opencode_move_sub_agent": ("The chat to move to is a sub-agent's chat.", "Move the agent to a main chat."),
    "opencode_family_chat": ("That chat belongs to the agent's parent or helper, and each of them needs a chat of its own.",
                             "Choose another chat and run this again."),
    "opencode_move_changed": ("The agent or the chat to move to changed meanwhile, so nothing was moved.",
                              "Run this again to see what is there now."),
    "opencode_changed": ("The agent, its project or its wake request changed meanwhile, so nothing was done.", "Run this again."),
    "opencode_not_sending": ("This board version cannot send to an OpenCode chat yet.", "Leave the request open and approve it after an upgrade that can."),
}

_ERROR_REASONS: dict[str, tuple[str, ...]] = {
    "invalid_input": ("invalid_cursor", "vague_name", "connection_unknown", "op_key_reused", "op_key_with_attachments",
                      "workspace_required", "op_key_expired", "cursor_invalid", "setting_too_loose"),
    "busy": ("limit_reached", "deadline_exceeded"),
    "identity_conflict": ("other_window", "active_elsewhere", "many_bindings", "not_bound_here", "already_bound", "join_reply_lost", "pinned",
                          "as_mismatch", "no_chat", "parent_chat", "other_chat"),
    "invalid_transition": ("approval_void", "chat_in_use", *_OPENCODE_WHY),
    "session_replaced": ("rotated",),
    "no_window": ("no_binding",),
    "not_allowed": ("not_lead", "same_builder", "other_worktree", "reviewer_kind",
                    "reclaim_limit", "stale_too_old", "holds_claim", "helper",
                    "builder_helper", "shared_connection", "agent_limit", "tool_not_allowed", "model_not_allowed",
                    "model_not_reported", "fetch_required", "approval_required", "opencode_owner_only",
                    "chat_in_use", "wake_not_approver", "wake_not_pending", "wake_code_unknown", "wake_other_tool",
                    "helper_uses_parent"),
}


# A lead of the board's first channel cannot be replaced while its session lives, so no handover is named.
_LEAD_ACTIVE = (
    "The earlier lead still counts as active, so a new chat cannot take its place.",
    "Continue that chat. If it is gone, open a new chat in the same tool and make it the same agent with"
    " board join NAME --resume HANDLE --kind KIND (NAME@HANDLE is in the earlier chat's private notes),"
    " or ask the owner for a new channel.",
)
# Live wake ties the lead to its chat: the board refuses a resume from any other chat (pinned).
_LEAD_WAKE = (
    "The earlier lead still counts as active and the board can wake its chat, so a new chat cannot take its place or resume it.",
    "Continue that chat. If it is gone, ask the owner for a new channel.",
)
# An OpenCode agent belongs to one chat, and only the owner moves it to another.
_LEAD_CHAT = (
    "The earlier lead still counts as active, so a new chat cannot take its place.",
    "Continue that chat. If it is gone, run board join NAME --resume HANDLE --kind opencode in a new OpenCode chat"
    " (NAME@HANDLE is in the earlier chat's private notes) and show your owner the line it prints. Your owner then moves the agent"
    " to the new chat. Or ask the owner for a new channel.",
)

# Approved "why" keys per error code: (what was wrong, how to fix it). Fixed text only, so a
# reason can never carry a secret, a token, private text or another owner's data.
_ERROR_WHY: dict[str, dict[str, tuple[str, str]]] = {
    "invalid_input": {
        "invalid_cursor": (
            "This continuation is invalid for the current wake binding and position.",
            "Restart the pending read without a cursor.",
        ),
        "signoff_commit_mismatch": (
            "The owner decision does not sign this exact commit.",
            "Use the full signed SHA or ask the owner about the intended commit.",
        ),
        "signoff_commit_unavailable": (
            "Git could not resolve the signed commit in the attached repository.",
            "Make the signed commit available in that repository and retry.",
        ),
        "noop_assign": ("Nothing would change.", "Name a different builder, team or reviewer."),
        "same_team": ("The task is already on that team.", "Use --builder NAME to hand over or reset within the team."),
        "cause_required": ("A stale or team change needs a cause.", "Add --cause e-N from board handoff T."),
        "restart_with_team": ("--restart keeps the team.", "Use --team TEAM alone to move, or --restart without --team."),
        "restart_needs_builder": ("--restart needs the builder.", "Add --builder NAME naming the stale holder."),
        "restart_same_builder": ("--restart is for the same builder.", "Drop --restart for a new builder."),
        "cause_other_task": (
            "The cause event belongs to a different task.",
            "Use an event from this task as --cause (board read T).",
        ),
        "cause_needs_task": ("A cause needs a named task.", "Pass the task id together with --cause."),
        "bad_id": ("An identifier is malformed.", "Use ids like T12 or e-34."),
        "bad_commit": (
            "The commit is not a 7 to 64 character hex SHA.", "Pass the commit SHA from git rev-parse HEAD.",
        ),
        "commit_full_id_required": (
            "A full 40 or 64 character hexadecimal commit ID is required.",
            "Use the full ID from git rev-parse HEAD.",
        ),
        "commit_unavailable": (
            "Git could not resolve that ID to a commit in the linked repository.",
            "Make that commit available in the linked repository and retry.",
        ),
        "same_commit": (
            "The new review request uses the commit already under review.",
            "Commit your fix, then request review of the new commit.",
        ),
        "reviewed_not_in_merge": (
            "The reviewed commit is not part of that merge commit. This is normal after a squash merge.",
            "Check that the merge holds the reviewed work, then run board task done T --merged SHA --cause e-N"
            " with the event of the passing verdict.",
        ),
        "bad_verdict": ("The verdict must be pass or findings.", "Use result pass or result findings."),
        "task_or_channel": (
            "Name either a task or a ready channel, not both and not neither.",
            "Pass one task id, or --channel for the oldest ready task.",
        ),
        "checkout_required": ("A fresh claim needs a checkout.", "board task claim T --new-worktree --cause e-N."),
        "pool_cause": ("A reviewer pool takes no cause.", "Drop --cause. Set the pool with board task assign T --reviewer A,B."),
        "workspace_required": ("The request names no workspace.", "Sign in to a workspace and repeat the request."),
        "op_key_expired": (
            "The request key was issued too long ago, or its time is in the future.",
            "Read the task to see whether the write was applied. If it was not, send it with a new key.",
        ),
        "cursor_invalid": ("This cursor does not belong to this stream.", "Start the read again without a cursor."),
        "setting_too_loose": (
            "A personal setting may not be looser than the workspace's.", "Choose a value within the workspace setting.",
        ),
    },
    "identity_conflict": {
        "as_mismatch": (
            "The selected agent is not the agent this credential belongs to.",
            "Select the agent that owns the credential, or select none.",
        ),
        "no_chat": (
            "An OpenCode agent belongs to one chat, and this call names none.",
            "Run it from inside the OpenCode chat. Start the board's tools for OpenCode with board mcp --host opencode.",
        ),
        "other_chat": (
            "The agent does not belong to this OpenCode chat, so nothing changed.",
            "Work in its own chat, or ask the owner to move it with board wake move NAME --to CHAT.",
        ),
        "parent_chat": (
            "A helper needs an OpenCode chat of its own. This one is its parent's, or the board does not know the parent's.",
            "Run the join in the helper's own chat, with the parent's selector.",
        ),
    },
    "membership_unchecked": {
        "membership_unchecked": (
            "The board could not confirm the workspace membership recently enough.", "Wait a moment and repeat the request.",
        ),
    },
    "resync_required": {
        "resync_required": ("The stream cannot continue from this position.", "Read a new snapshot, then follow from its position."),
    },
    "reservation_expired": {
        "reservation_expired": ("The reservation ended before it was confirmed.", "Reserve the task again. The same folder can be used."),
    },
    "start_commit_unavailable": {
        "start_commit_unavailable": (
            "The commit to start from could not be fetched from the shared host.",
            "Start from an older push that was fetched, or from the base commit.",
        ),
    },
    "invalid_transition": {
        **_OPENCODE_WHY,
        "approval_void": ("The task changed after this approval was asked for, or the approval ran out.", "Ask for a new approval."),
        "signoff_not_yes": ("The owner answer is not an unconditional yes.", "Ask for a new owner decision before closing."),
        "signoff_superseded": ("A newer sign-off or review request superseded this decision.", "Use the current owner answer or passing verdict."),
        "signoff_needs_builder": ("The task has no named builder.", "Assign the builder before requesting sign-off."),
        "signoff_never_claimed": ("No builder has claimed the task.", "Have the builder claim and complete the work before sign-off."),
        "stale_merged": (
            "The builder's claim went stale, so this command cannot close the task.",
            "Run board task done T --merged SHA --cause e-N with the event of the passing verdict or of the owner's yes.",
        ),
        "stale_needs_signoff": (
            "The builder's claim went stale, and no passing review covers exactly what was merged.",
            "Run board decision ask T \"Sign off on commit SHA?\" --rec yes --option yes --option no --cause e-N."
            " Record the owner's yes, then run board task done T --merged SHA --cause e-N with the event of that answer.",
        ),
        "withdraw_settled": (
            "That review request is no longer open: it has a verdict, a newer request replaced it, or the task closed.",
            "Read the task with board handoff T.",
        ),
        "withdraw_not_request": (
            "That event is not a review request on this task.", "Name the open review request from board handoff T.",
        ),
        "park_in_review": (
            "Only a Ready task that nobody has claimed can be parked, and this one is in review.",
            "The lead runs board review withdraw T --cause e-N --reason TEXT --park with the review request from board handoff T.",
        ),
        "park_claimed": (
            "Only a Ready task that nobody has claimed can be parked.",
            "Let the builder finish, or end the work with board task cancel T --reason R.",
        ),
        "park_open_questions": (
            "A task with an open question cannot be parked.",
            "Answer each question with board answer Q-N TEXT, then try again.",
        ),
        "park_open_decision": (
            "A task that waits for the owner cannot be parked.", "Record the owner's answer first, then try again.",
        ),
        "already_parked": ("The task is already in Backlog.", "Return it to Ready with board task promote T --cause e-N."),
        "task_closed": ("The task is closed, so it cannot be parked.", "Create a new task for further work."),
        "builder_active": ("The builder holds a live claim.", "Wait until the claim is stale, or board task cancel T --reason R."),
        "builder_paused": ("The task is in review or waiting on the owner.", "Change the reviewer, or cancel."),
        "restart_not_stale": ("Only a stale task can restart.", "Check board handoff T."),
        "has_reviewed_commit": ("A reviewed commit is waiting.",
                                "Merge it and run board task merged T --merge-sha SHA, or board task cancel T --reason R."),
    },
    "lead_taken": {"lead_active": _LEAD_ACTIVE, "lead_wake": _LEAD_WAKE, "lead_chat": _LEAD_CHAT},
    "claim_changed": {
        "source_unreadable": ("The stale checkout has no readable commit.",
                              "Ask its builder to commit there, or board task cancel T --reason R."),
    },
    "not_allowed": {
        "lead_active": _LEAD_ACTIVE,
        "lead_wake": _LEAD_WAKE,
        "lead_chat": _LEAD_CHAT,
        "opencode_owner_only": (
            "Only the owner can approve an OpenCode chat, because only the owner can recognise it.",
            "The owner runs board wake approve NAME in their own terminal.",
        ),
        "helper_uses_parent": (
            "A helper has no wake of its own. The board wakes its parent for it.", "Enable wake as the parent, in the parent's chat.",
        ),
        "wake_not_approver": ("This agent cannot approve wake requests.", "The owner runs board wake approve NAME in their own terminal."),
        "wake_not_pending": (
            "No wake request from that agent is waiting for approval. It may have been approved or ended already.",
            "Check the name with board who, or ask the agent to enable wake in its chat.",
        ),
        "wake_code_unknown": (
            "This confirmation code is not valid. It was used already, or a newer request replaced it.",
            "Run board wake show. If wake is not on, enable it again.",
        ),
        "wake_other_tool": (
            "This agent joined from another tool than the one this command names.",
            "Use the option for its tool: --codex-thread, --claude-channel or --opencode. For any other tool listen with board wait.",
        ),
        "withdraw_role": (
            "Only the channel lead or the agent that asked for this review can withdraw it.", "Ask one of them on the task.",
        ),
        "park_lead_only": ("Only the channel lead can park a task.", "Withdraw without --park, or ask the lead."),
        "signoff_not_owner": ("The cause is not a linked owner answer.", "Use the answer event from the relayed owner decision."),
        "builder_helper": (
            "A builder of this task started this reviewer, or the reviewer's parent chain is too long to check.",
            "To assign, choose a reviewer that no builder of this task started. If you are the reviewer:"
            " Post your findings as an ordinary post on the task and ask the lead to reassign.",
        ),
        "same_builder": (
            "The named reviewer builds this task or held its claim earlier, so it cannot review it.",
            "Name a different reviewer.",
        ),
        "reviewer_held_claim": (
            "This task's reviewer held its claim earlier, so it cannot review it.",
            "Ask the lead to name a different reviewer, then try again.",
        ),
        "reviewer_is_helper": (
            "A builder of this task started its reviewer, or the reviewer's parent chain is too long to check.",
            "Ask the lead to name a different reviewer, then try again.",
        ),
        "shared_connection": (
            "This review came from a connection that a builder of this task also used.",
            "Post your findings as an ordinary post on the task and ask the lead to reassign.",
        ),
        "review_post_shared": (
            "The review post was sent on a builder's connection, so it cannot be accepted.",
            "Ask the reviewer to post the review again from its own session, or name a different reviewer.",
        ),
        "review_post_helper": (
            "A builder of this task started the reviewer who posted,"
            " or that reviewer's parent chain is too long to check.",
            "Name a different reviewer.",
        ),
        "independent_reviewer_available": ("An independent reviewer is available.", "Assign the reviewer and obtain a passing verdict."),
        "holds_coordinator_seat": (
            "That agent coordinates its team, and this assignment would empty that seat.",
            "Name another builder, let another member take that seat first, or add --release-coordinator to move it anyway.",
        ),
        "builds_elsewhere": (
            "The agent still builds an open task on its current team.",
            "Finish, move or reassign that task first, then assign the agent here.",
        ),
        "reclaim_same_checkout": (
            "Recover from the checkout you used.",
            "Run it from that worktree, or ask the lead for board task assign T --builder YOU --restart --cause e-N.",
        ),
        "stale_other": (
            "Another builder's claim on this task is stale.",
            "Ask the lead for board task assign T --builder YOU --cause e-N.",
        ),
        "agent_limit": ("This computer already runs as many agents as its limit allows.", "End an agent that is no longer needed, then try again."),
        "tool_not_allowed": ("This tool is not on the allowed list.", "Use an allowed tool, or ask an admin to change the list."),
        "model_not_allowed": ("This model is not on the allowed list.", "Use an allowed model, or ask an admin to change the list."),
        "model_not_reported": (
            "Only listed models are allowed, and this tool did not report its model.", "Use a tool that reports an allowed model.",
        ),
        "fetch_required": (
            "The reviewer has not reported fetching this commit from the shared host.",
            "Fetch the full commit from the shared host, then send the verdict with the fetch report.",
        ),
        "approval_required": ("This action needs a person's approval first.", "Ask the task's person or an admin to approve it."),
    },
    "not_found": {
        "unknown_cause": (
            "The cause event does not exist or is not visible to you.", "Pick an event id from board read T.",
        ),
        "unknown_event": (
            "No such event, or it is not visible to you.", "Check the event id in board read T or your inbox.",
        ),
        "unknown_task": ("No such task.", "Check the task id with board tasks."),
    },
    "busy": {
        "deadline_exceeded": (
            "The board did not answer this tool call in time.",
            "Retry a read. A write may still have been applied: check with board_read before repeating it."
            " Repeating with the same cause is safe."
            " The same op_key is safe to repeat for 24 hours, or until this MCP server process restarts,"
            " whichever comes first.",
        ),
        "join_deadline_exceeded": (
            "The board did not answer this join in time; it may have created an agent.",
            "Join again with the same op_key if you passed one in the last 24 hours and this MCP server process has"
            " not restarted:"
            " join_reply_lost names the agent it created."
            " A join without that key creates another agent and leaves the first idle.",
        ),
        "resume_deadline_exceeded": (
            "The board did not answer this resume in time; it may have replaced the session.",
            "Resume again with the same op_key if you passed one in the last 24 hours and this MCP server process has"
            " not restarted:"
            " session_lost means the resume was applied."
            " Without that key a repeat may answer session_replaced. After either answer, join fresh.",
        ),
    },
    "cause_reused": {
        "cause_payload_differs": (
            "This cause already produced a result with different content.",
            "Retry with the original arguments, or use a new cause event.",
        ),
        "withdraw_recorded": (
            "This review request was already withdrawn, by someone else or with another --reason or --park.",
            "Nothing changed. Read the first withdrawal with board read T.",
        ),
        "verdict_recorded": (
            "Your verdict is already recorded.",
            "Read the task's handoff; do not resend reworded text.",
        ),
    },
    "stale_verdict": {
        "request_withdrawn": ("This review request was withdrawn.", "Stop the review. board read T shows the reason."),
        "request_settled": (
            "This request was already answered or replaced.",
            "Read the task's handoff for the current one.",
        ),
    },
}


def error_why(code: str, value: object) -> str | None:
    """Return only a why key approved for this error code."""
    if isinstance(value, str) and value in _ERROR_WHY.get(code, {}):
        return value
    return None


def why_line(code: str, value: object) -> str | None:
    """Format the fixed reason and fix for an approved why key."""
    why = error_why(code, value)
    if why is None:
        return None
    reason, fix = _ERROR_WHY[code][why]
    return f"{code}: {reason} Fix: {fix}"


def error_reason(code: str, value: object) -> str | None:
    """Return only a reason approved for this error code."""
    if isinstance(value, str) and value in _ERROR_REASONS.get(code, ()):
        return value
    return None


class BoardError(Exception):
    """A domain failure with a stable code and machine-readable context."""

    code = "board_error"

    def __init__(self, message: str = "", **details: Any) -> None:
        super().__init__(message or self.code)
        self.details = details


class ClaimLost(BoardError):
    """The supplied claim is expired, absent, or superseded."""

    code = "claim_lost"


class StaleVerdict(BoardError):
    """A verdict does not match the current review request."""

    code = "stale_verdict"


class StalePickup(BoardError):
    """The pickup does not match an open obligation or its review commit."""

    code = "stale_pickup"


class PickupRuntimeStartFailed(BoardError):
    """The reminder runtime could not start with the board listeners."""

    code = "pickup_runtime_start_failed"


class AlreadyClaimed(BoardError):
    """A task already has a holder."""

    code = "already_claimed"


class InvalidTransition(BoardError):
    """The requested action is invalid in the current state."""

    code = "invalid_transition"


class NotAllowed(BoardError):
    """The identity may not perform this action."""

    code = "not_allowed"


@contextmanager
def explain_not_allowed(reason: str) -> Iterator[None]:
    """Tag a permission error at the guard that identifies its reason, unless a check already named one."""
    try:
        yield
    except NotAllowed as error:
        error.details.setdefault("reason", reason)
        raise


class NotFound(BoardError):
    """A referenced identity or resource does not exist."""

    code = "not_found"


class TooLarge(BoardError):
    """An input exceeds a documented bound."""

    code = "too_large"


class AttachmentTooLarge(TooLarge):
    """An attachment or attachment bundle exceeds a hard limit."""

    code = "attachment_too_large"


class AttachmentTypeRefused(BoardError):
    """Attachment admission refused the supplied name or content."""

    code = "attachment_type_refused"


class AttachmentUnavailable(BoardError):
    """The authorized attachment bytes cannot be retrieved."""

    code = "attachment_unavailable"


class AttachmentQuotaExceeded(TooLarge):
    """An attachment would exceed the board storage allowance."""

    code = "attachment_quota_exceeded"


class AttachmentsScopeUnsupported(BoardError):
    """Attachments require a task discussion event."""

    code = "attachments_scope_unsupported"


class InvalidInput(BoardError):
    """An input is malformed or inconsistent."""

    code = "invalid_input"


class AlreadyExists(BoardError):
    """A named resource already exists."""

    code = "already_exists"


class Busy(BoardError):
    """The board could not acquire a lock or is at capacity."""

    code = "busy"


class NameTaken(BoardError):
    """The canonical name is already registered."""

    code = "name_taken"


class NoSession(BoardError):
    """The requested window has no matching session credential."""

    code = "no_session"


class SandboxDenied(BoardError):
    """Access to the board socket or session state was denied."""

    code = "sandbox_denied"


class SessionReplaced(BoardError):
    """The window's session has ended."""

    code = "session_replaced"


class IdentityConflict(BoardError):
    """Two different window identities were selected."""

    code = "identity_conflict"


class UnsafeHostMode(BoardError):
    """The host explicitly reported a mode without the required sandbox."""

    code = "unsafe_host_mode"


class SchemaOld(BoardError):
    """The database uses an earlier board schema."""

    code = "schema_old"


class BoardRunning(BoardError):
    """A running board already owns this database or socket."""

    code = "board_running"


class SocketPathTooLong(BoardError):
    """The socket pathname does not fit a Unix socket address."""

    code = "socket_path_too_long"


class CoordinatorTaken(BoardError):
    """The channel has a coordinator and replacement was not requested."""

    code = "coordinator_taken"


class NoReviewer(BoardError):
    """A review request needs an assigned reviewer."""

    code = "no_reviewer"


class NotGitRoot(BoardError):
    """The supplied worktree is not the root of a Git checkout."""

    code = "not_git_root"


class WorktreeInUse(BoardError):
    """A live or paused task claim already holds the checkout."""

    code = "worktree_in_use"


class TooManyQuestions(BoardError):
    """The task already has the maximum number of open questions."""

    code = "too_many_questions"


class StalePass(BoardError):
    """Merge confirmation does not cite the current passing verdict."""

    code = "stale_pass"


class NoClaim(BoardError):
    """The caller has no saved or ended claim for the requested task."""

    code = "no_claim"


class WorktreeMismatch(BoardError):
    """The working directory is outside the active checkout."""

    code = "worktree_mismatch"


class CauseReused(BoardError):
    """A cause was replayed with a different action payload."""

    code = "cause_reused"


class BlankText(BoardError):
    """The submitted message contains no non-whitespace text."""

    code = "blank_text"


class SchemaNew(BoardError):
    """A newer board owns this database format."""

    code = "schema_new"


class MigrationFailed(BoardError):
    """The backup or the atomic upgrade could not be verified."""

    code = "migration_failed"


class NotATask(BoardError):
    """A workflow action addressed a discussion room."""

    code = "not_a_task"


class NoRoute(BoardError):
    """A role target has no eligible destination."""

    code = "no_route"


class NoTeam(BoardError):
    """The named team does not exist in the channel."""

    code = "no_team"


class LeadTaken(BoardError):
    """The channel already has a lead."""

    code = "lead_taken"


class TeamTaken(BoardError):
    """The team already has a coordinator."""

    code = "team_taken"


class RoleChanged(BoardError):
    """The supplied holder and generation are obsolete."""

    code = "role_changed"


class HoldsClaim(BoardError):
    """The proposed lead holds work in the channel."""

    code = "holds_claim"


class NotInTeam(BoardError):
    """The agent lacks the required membership."""

    code = "not_in_team"


class LeadCannotBuild(BoardError):
    """The channel lead cannot accept a builder binding."""

    code = "lead_cannot_build"


class ClaimChanged(BoardError):
    """The stale claim no longer matches the expected id."""

    code = "claim_changed"


class FilesOverlap(BoardError):
    """Another task already owns an overlapping repository path."""

    code = "files_overlap"


class WrongRepo(BoardError):
    """A checkout belongs to another repository or the channel is unbound."""

    code = "wrong_repo"


class BranchRequired(BoardError):
    """A working branch is required to bind this channel."""

    code = "branch_required"


class WrongBranch(BoardError):
    """The requested branch disagrees with the channel's binding."""

    code = "wrong_branch"


class UseDocCommand(BoardError):
    """The requested change belongs to the document workflow."""

    code = "use_doc_command"


class TooManyWaiters(BoardError):
    """All concurrent wait slots are in use."""

    code = "too_many_waiters"


class SlotFull(BoardError):
    """The named queue or board has reached its slot ticket capacity."""

    code = "slot_full"


class SlotExpired(BoardError):
    """The holder's slot lease reached its deadline."""

    code = "slot_expired"


class InvalidSlotConfig(BoardError):
    """A server-side slot setting is outside its supported range."""

    code = "invalid_slot_config"


class SlotLost(BoardError):
    """The wrapper can no longer confirm ownership of its exact ticket."""

    code = "slot_lost"


class SessionLost(BoardError):
    """The local proof for a rotated board session is unavailable."""

    code = "session_lost"


class MembershipUnchecked(BoardError):
    """The caller's workspace membership was not confirmed recently enough."""

    code = "membership_unchecked"


class ResyncRequired(BoardError):
    """An event stream cannot continue from the requested position."""

    code = "resync_required"


class ReservationExpired(BoardError):
    """A task reservation ended before the claim was confirmed."""

    code = "reservation_expired"


class StartCommitUnavailable(BoardError):
    """The commit a takeover starts from could not be fetched."""

    code = "start_commit_unavailable"


def open_request(details: Mapping[str, object]) -> dict[str, str]:
    """Return the validated id of the review request that is open now, when a refusal names one."""
    value = details.get("open_request")
    return {"open_request": value} if isinstance(value, str) and re.fullmatch(r"e-[1-9][0-9]{0,18}", value) else {}


# Refusals about a chat whose text needs an agent's name, on whatever route they come.
NAMED_REASONS = frozenset({"other_chat", "opencode_family_chat", "chat_in_use"})


def recovery_fields(code: str, details: dict[str, object]) -> dict[str, str]:
    """Select validated fields for a recognized refusal of a join or a chat."""
    reason = error_reason(code, details.get("reason"))
    if reason not in {"join_reply_lost", "rotated", *NAMED_REASONS}:
        return {}

    fields: dict[str, str] = {}
    for key in ("name", "other") if reason == "opencode_family_chat" else ("name",):
        name = details.get(key)
        if isinstance(name, str) and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", name):
            fields[key] = name
    handle = details.get("handle")
    if reason == "rotated" and isinstance(handle, str) and re.fullmatch(r"[a-f0-9]{12}", handle):
        fields["handle"] = handle
    return fields
