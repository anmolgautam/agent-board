"""Pure deadline calculations for pickup escalation."""

from dataclasses import dataclass
from typing import Literal

from .board_policy import BoardPolicy

WakeTiming = Literal["initial", "retry", "skipped_late"]


@dataclass(frozen=True, slots=True)
class PickupTiming:
    """Caller-provided timing inputs for an obligation.

    The initial wake deadline is absolute and already accounts for pauses.
    A backfilled row supplies neither a wake deadline nor retry eligibility.
    """

    armed_at: float
    stage: int = 0
    paused_s: float = 0
    paused_at: float | None = None
    closed_at: float | None = None
    wake_due: float | None = None
    retry_pending: bool = False
    first_due_floor: float | None = None


@dataclass(frozen=True, slots=True)
class TimingDecision:
    """Deadlines currently due and the next deadline after handling them."""

    due_stages: tuple[int, ...] = ()
    wake: WakeTiming | None = None
    next_due: float | None = None

    @property
    def stage(self) -> int | None:
        """Return the highest stage to emit, if any."""
        return self.due_stages[-1] if self.due_stages else None

    @property
    def late(self) -> bool:
        """Return whether multiple outstanding escalation stages were crossed."""
        return len(self.due_stages) > 1


def evaluate_timing(state: PickupTiming, *, now: float, policy: BoardPolicy) -> TimingDecision:
    """Evaluate one valid pickup row without changing state or sending anything."""
    if state.closed_at is not None or state.paused_at is not None or state.stage == 3:
        return TimingDecision()

    anchor = state.armed_at + state.paused_s
    floor = state.first_due_floor if state.first_due_floor is not None else anchor
    due_stages = []
    future_deadlines = []
    for stage, elapsed in enumerate(policy.escalation_seconds, start=1):
        if stage <= state.stage:
            continue
        deadline = max(anchor + elapsed, floor)
        if deadline <= now:
            due_stages.append(stage)
        else:
            future_deadlines.append(deadline)

    wake: WakeTiming | None = None
    if state.stage == 0:
        if due_stages and due_stages[-1] > 1:
            if state.wake_due is not None or state.retry_pending:
                wake = "skipped_late"
        elif due_stages:
            if state.retry_pending:
                wake = "retry"
        elif state.wake_due is not None:
            if state.wake_due <= now:
                wake = "initial"
            else:
                future_deadlines.append(state.wake_due)
    return TimingDecision(tuple(due_stages), wake, min(future_deadlines, default=None))
