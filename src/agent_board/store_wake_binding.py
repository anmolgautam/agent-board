"""Interpret a wake target for the dispatcher, pending receipt, and UI."""

from typing import Literal

from .errors import InvalidInput


BindingStatus = Literal["awaiting_verification", "ready", "expired", "revoked", "failed_setup"]
_LEGACY_STATUS: dict[str, BindingStatus] = {
    "pending": "awaiting_verification",
    "approved": "awaiting_verification",
    "stale": "expired",
    "off": "revoked",
    "failed": "failed_setup",
}


def binding_status(state: str, generation: int, expires_at: float | None, now: float) -> BindingStatus:
    """Return readiness without bypassing verification for a legacy target."""
    if state == "verified":
        if generation <= 0 or expires_at is None:
            return "awaiting_verification"
        return "ready" if expires_at > now else "expired"
    try:
        return _LEGACY_STATUS[state]
    except KeyError:
        raise InvalidInput() from None
