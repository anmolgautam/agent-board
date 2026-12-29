"""Interpret a wake target for the dispatcher, pending receipt, and UI."""

import sqlite3
from typing import Literal

from .errors import InvalidInput
from .wake_methods import ROUTES, capabilities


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


def owner_chat(db: sqlite3.Connection, agent: str, handle: str, now: float) -> str | None:
    """Return the chat that this session's wake binding names, or None when none does or the binding has ended."""
    row = db.execute(
        "SELECT method,thread_uuid,state,generation,expires_at FROM wake_targets WHERE agent=? AND session_handle=?", (agent, handle),
    ).fetchone()
    if row is None or row["method"] in ROUTES or not capabilities(row["method"]).names_chat:
        return None
    status = binding_status(row["state"], row["generation"], row["expires_at"], now)
    return str(row["thread_uuid"]) if status in ("awaiting_verification", "ready") else None
