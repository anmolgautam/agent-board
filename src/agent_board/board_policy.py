"""Shared read-only policy for presence and pickup."""

from dataclasses import dataclass

from .store_archive import DEFAULT_AFTER_SECONDS, clamp_after_seconds


@dataclass(frozen=True, slots=True)
class BoardPolicy:
    """An immutable policy snapshot for one board, with timing in seconds.

    The parent-copy default applies to Claude helpers. Consumers still check
    membership and apply explicit parent-routing preferences.
    """

    quiet_after_seconds: int = 600
    escalation_seconds: tuple[int, int, int] = (600, 1800, 3600)
    wake_after_seconds: int = 120
    parent_copy_default: bool = True
    helper_archive_after_seconds: int = DEFAULT_AFTER_SECONDS
    not_listening_after_seconds: int = 600
    wake_minute_budget: int = 2
    wake_hourly_budget: int = 10
    wake_daily_budget: int = 200

    def __post_init__(self) -> None:
        object.__setattr__(self, "helper_archive_after_seconds", clamp_after_seconds(self.helper_archive_after_seconds))

    @property
    def wake_retry_after_seconds(self) -> int:
        """Return the first escalation milestone, when the wake retry is due."""
        return self.escalation_seconds[0]


@dataclass(frozen=True, slots=True)
class BoardPolicyContext:
    """Policy input from a caller that has already authorized the board."""

    override: BoardPolicy | None = None


_DEFAULT_POLICY = BoardPolicy()


def resolve_board_policy(context: BoardPolicyContext) -> BoardPolicy:
    """Resolve one board's policy without I/O or changes to runtime state."""
    return context.override if context.override is not None else _DEFAULT_POLICY
