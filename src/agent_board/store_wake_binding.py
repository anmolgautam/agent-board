"""Interpret a wake target for the dispatcher, pending receipt, and UI."""

from dataclasses import dataclass
import sqlite3
from typing import Literal

from .errors import InvalidInput
from .wake_methods import ROUTES, capabilities


# How long a confirmation code holds, and how long a new approval may wait for one.
HANDSHAKE_SECONDS = 600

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


@dataclass(frozen=True, slots=True)
class ChatHolder:
    """The agent whose wake names a chat, and whether that wake is in use."""

    agent: str
    in_use: bool


def chat_holder(db: sqlite3.Connection, chat: str, now: float) -> ChatHolder | None:
    """Return who holds the link to this chat. This is the one rule for whether another name may take it.

    Only the session that the binding was made for counts, because no other can receive its wake.
    """
    row = db.execute(
        """SELECT w.agent,w.state,w.set_at,w.nonce_until,w.expires_at,s.handle AS live FROM wake_targets w
           LEFT JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle AND s.ended_at IS NULL
           WHERE w.thread_uuid=?""", (chat,),
    ).fetchone()
    if row is None:
        return None
    match row["state"]:
        case "pending":  # It waits for the owner, who may be reading it now.
            waits = True
        case "approved":  # The limit on confirmations can hold the code back for some minutes.
            waits = now < max(row["nonce_until"] or 0.0, row["set_at"] + HANDSHAKE_SECONDS)
        case "verified":  # A channel without a project gives a wake that works and has no end.
            waits = row["expires_at"] is None or row["expires_at"] > now
        case _:
            waits = False
    return ChatHolder(str(row["agent"]), waits and row["live"] is not None)
