"""HTTP status codes for board errors and the fixed public fields a refusal may carry."""

from http import HTTPStatus
import re

from . import wrong_folder
from .auth import Unauthorized
from .store_signoff import blocking_reviewer
from .errors import NAMED_REASONS, open_request, recovery_fields
from .errors import (
    WrongRepo, WrongBranch, BranchRequired, NotGitRoot,
    LeadTaken, TeamTaken, RoleChanged, NotInTeam, LeadCannotBuild, HoldsClaim, FilesOverlap, ClaimChanged,
    NoRoute, NoTeam, NotATask, UseDocCommand, IdentityConflict,
    AlreadyClaimed, AlreadyExists, BlankText, BoardError, Busy, CauseReused, ClaimLost, InvalidInput,
    CoordinatorTaken, InvalidTransition, NameTaken, NoClaim, NoReviewer, NoSession, NotAllowed, NotFound,
    SlotFull, SlotExpired, SlotLost, TooManyWaiters, MembershipUnchecked, ReservationExpired, ResyncRequired, StartCommitUnavailable,
    SessionReplaced, StalePass, StalePickup, StaleVerdict, TooLarge, TooManyQuestions, WorktreeInUse, WorktreeMismatch, error_reason, error_why,
)

STATUS_BY_CODE: dict[str, HTTPStatus] = {
    "attachment_too_large": HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    "attachment_quota_exceeded": HTTPStatus.INSUFFICIENT_STORAGE,
    "attachment_type_refused": HTTPStatus.BAD_REQUEST,
    "attachments_scope_unsupported": HTTPStatus.BAD_REQUEST,
    "attachment_unavailable": HTTPStatus.GONE,
    NoTeam.code: HTTPStatus.NOT_FOUND,
    WrongRepo.code: HTTPStatus.FORBIDDEN,
    WrongBranch.code: HTTPStatus.CONFLICT,
    BranchRequired.code: HTTPStatus.BAD_REQUEST,
    NotGitRoot.code: HTTPStatus.BAD_REQUEST,
    NotInTeam.code: HTTPStatus.FORBIDDEN,
    LeadCannotBuild.code: HTTPStatus.FORBIDDEN,
    NoSession.code: HTTPStatus.UNAUTHORIZED,
    Unauthorized.code: HTTPStatus.UNAUTHORIZED,
    NotAllowed.code: HTTPStatus.FORBIDDEN,
    NotFound.code: HTTPStatus.NOT_FOUND,
    InvalidInput.code: HTTPStatus.BAD_REQUEST,
    BlankText.code: HTTPStatus.BAD_REQUEST,
    SlotFull.code: HTTPStatus.CONFLICT,
    SlotExpired.code: HTTPStatus.CONFLICT,
    SlotLost.code: HTTPStatus.CONFLICT,
    "doc_conflict": HTTPStatus.CONFLICT,
    "no_change": HTTPStatus.CONFLICT,
    TooLarge.code: HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    Busy.code: HTTPStatus.SERVICE_UNAVAILABLE,
    **{error.code: HTTPStatus.CONFLICT for error in (
        AlreadyClaimed, AlreadyExists, CauseReused, ClaimLost, CoordinatorTaken, InvalidTransition, NameTaken, NoClaim, NoReviewer,
        NoRoute, NotATask, UseDocCommand, IdentityConflict, LeadTaken, TeamTaken, RoleChanged, HoldsClaim, FilesOverlap, ClaimChanged,
        SessionReplaced, StalePass, StalePickup, StaleVerdict, TooManyQuestions, WorktreeInUse, WorktreeMismatch,
        ReservationExpired, ResyncRequired, StartCommitUnavailable,
    )},
    TooManyWaiters.code: HTTPStatus.SERVICE_UNAVAILABLE,
    MembershipUnchecked.code: HTTPStatus.SERVICE_UNAVAILABLE,
}


def refusal(error: BoardError, path: str) -> tuple[HTTPStatus, dict[str, object], dict[str, str]]:
    """Return the status, the public body and any extra headers for a refused request."""
    status = STATUS_BY_CODE.get(error.code, HTTPStatus.INTERNAL_SERVER_ERROR)
    details: dict[str, object] = {"error": error.code}
    if error.code == "doc_conflict":
        details["details"] = {key: error.details[key] for key in ("base", "current_version", "diff")}
    reason = error_reason(error.code, error.details.get("reason"))
    if reason is not None:
        details["reason"] = reason
    if path == "/join" or reason in NAMED_REASONS:
        details.update(recovery_fields(error.code, error.details))
    if reason == "vague_name":
        from .agent_kinds import safe_suggestion
        if suggestion := safe_suggestion(error.details.get("suggestion")):
            details["suggestion"] = suggestion
    if (why := error_why(error.code, error.details.get("why"))) is not None:
        details["why"] = why
        details.update(open_request(error.details))
        if reviewer := blocking_reviewer(error.code, error.details):
            details["reviewer"] = reviewer
    if isinstance(error, ClaimLost):
        details.update({key: error.details[key] for key in ("agent", "worktree") if key in error.details})
    if isinstance(error, FilesOverlap):  # The other task is always in the caller's own channel.
        task_id = error.details.get("task_id")
        if isinstance(task_id, str) and re.fullmatch(r"T[1-9][0-9]{0,18}", task_id):
            details["task_id"] = task_id
    if isinstance(error, WrongRepo):
        details.update(wrong_folder.public(error.details))
    if isinstance(error, NotInTeam):
        from .store_roles import public_refusal

        details.update(public_refusal(error.details))
    if isinstance(error, NotAllowed) and "control_channel" in error.details:
        details["control_channel"] = error.details["control_channel"]
    if isinstance(error, RoleChanged):
        details.update(holder=error.details["holder"], generation=error.details["generation"])
    headers = {"WWW-Authenticate": "Bearer"} if status == HTTPStatus.UNAUTHORIZED else {}
    if isinstance(error, TooManyWaiters):
        headers["Retry-After"] = "1"
    return status, details, headers
