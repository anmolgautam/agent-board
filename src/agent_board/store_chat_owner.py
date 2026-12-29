"""The one OpenCode chat that an agent belongs to.

A new agent stores the chat it joins from. A resume or a wake request never fills or changes it.
After that only the owner moves the agent. Callers own the transaction.
"""

import sqlite3

from .errors import IdentityConflict, InvalidInput, InvalidTransition, NotFound
from .store_wake_controls import end_binding
from .wake_methods import OPENCODE_CHAT

_KIND = "opencode"


def check_form(kind: str, chat: str | None) -> None:
    """Refuse a malformed chat id, and any chat id for an agent of another tool."""
    if chat is not None and (kind != _KIND or not isinstance(chat, str) or not OPENCODE_CHAT.fullmatch(chat)):
        raise InvalidInput()


def stored_chat(db: sqlite3.Connection, agent: str) -> str | None:
    """Return the chat this agent belongs to, or None for another tool and for an agent from before the column."""
    row = db.execute("SELECT opencode_chat FROM agents WHERE name=?", (agent,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def check_new_agent(db: sqlite3.Connection, kind: str, chat: str | None, parent: str | None) -> None:
    """Refuse a new OpenCode agent whose own chat is not known. A parent's chat is never its helper's."""
    check_form(kind, chat)
    if kind != _KIND:
        return
    if chat is None:
        raise IdentityConflict(reason="no_chat")
    if parent is None:
        return
    row = db.execute("SELECT kind,opencode_chat FROM agents WHERE name=?", (parent,)).fetchone()
    if row["kind"] == _KIND and row["opencode_chat"] in (None, chat):
        raise IdentityConflict(reason="parent_chat")


def require(db: sqlite3.Connection, agent: str, kind: str, chat: str | None) -> None:
    """Refuse a chat that the agent does not belong to, before it gets a session or asks for wake."""
    check_form(kind, chat)
    if kind != _KIND:
        return
    if chat is None:
        raise IdentityConflict(reason="no_chat")
    if stored_chat(db, agent) != chat:
        raise IdentityConflict(reason="other_chat", name=agent)


def movable(db: sqlite3.Connection, agent: str) -> str | None:
    """Return the chat of an agent that the owner may move, or None when it has none yet."""
    row = db.execute("SELECT kind,opencode_chat FROM agents WHERE name=?", (agent,)).fetchone()
    if row is None:
        raise NotFound()
    if row["kind"] != _KIND:
        raise InvalidTransition(reason="opencode_other_tool")
    return None if row["opencode_chat"] is None else str(row["opencode_chat"])


def move(db: sqlite3.Connection, agent: str, current: str | None, target: str) -> None:
    """Move the agent from the chat the owner saw, and end the wake of that chat in the same step."""
    check_form(_KIND, target)
    moved = db.execute("UPDATE agents SET opencode_chat=? WHERE name=? AND kind=? AND opencode_chat IS ?", (target, agent, _KIND, current))
    if moved.rowcount != 1:
        raise InvalidTransition(reason="opencode_move_changed")
    end_binding(db, agent)
