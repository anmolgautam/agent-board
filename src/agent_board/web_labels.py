"""Plain-text closure labels for the legacy owner page."""

from .store_records import Handoff


def done_label(card: Handoff) -> str:
    """Describe how the task closed and show the recorded merge commit."""
    parts = ["Done"]
    match card:
        case Handoff(close_basis="merge_verified"):
            parts.append("merge checked in git")
        case Handoff(close_basis="lead_recorded"):
            parts.append("recorded by lead")
        case Handoff(close_basis="owner_signoff", signoff_recorded_by=recorder):
            parts.append("owner sign-off" + (f", recorded by {recorder}" if recorder else ""))
    parts.append(f"merged at {card.merged_commit[:7]}" if card.merged_commit else "Closed without merge")
    return " · ".join(parts)
