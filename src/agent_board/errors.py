"""Stable errors shared by the store and its callers."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


_ERROR_REASONS: dict[str, tuple[str, ...]] = {
    "invalid_input": ("vague_name",),
    "identity_conflict": ("other_window",),
    "not_allowed": ("not_lead", "same_builder", "other_worktree", "reviewer_kind",
                    "reclaim_limit", "stale_too_old", "holds_claim"),
}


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
    """Tag an existing permission error at the guard that identifies its reason."""
    try:
        yield
    except NotAllowed as error:
        error.details["reason"] = reason
        raise


class NotFound(BoardError):
    """A referenced identity or resource does not exist."""

    code = "not_found"


class TooLarge(BoardError):
    """An input exceeds a documented bound."""

    code = "too_large"


class InvalidInput(BoardError):
    """An input is malformed or inconsistent."""

    code = "invalid_input"


class AlreadyExists(BoardError):
    """A named resource already exists."""

    code = "already_exists"


class Busy(BoardError):
    """SQLite could not acquire a lock within the configured timeout."""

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
