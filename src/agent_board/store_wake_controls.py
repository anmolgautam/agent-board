"""Wake disable, show, and parent-route storage.

Callers own the transaction and the clock. Names are already canonical.
This module does not change the binding-generation anchor in ``set_at``.
"""

import math
import sqlite3

from .board_policy import BoardPolicyContext, resolve_board_policy
from .errors import InvalidInput, InvalidTransition, NotAllowed, NotFound
from .store_wake_binding import binding_status
from .store_wake_cancel import cancel_reserved
from .wake_methods import DEFAULT_METHOD, ROUTES, capabilities, uses_connector

_LIVE_STATES = ("pending", "approved", "verified")


def binding_generation(db: sqlite3.Connection, agent: str, channel: str, now: float) -> int | None:
    """Return zero for legacy, the ready binding generation, or None for an unavailable migrated target."""
    row = db.execute(
        """SELECT w.generation,w.generation_floor,w.channel,w.state,w.expires_at,s.handle
           FROM wake_targets w LEFT JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle
             AND s.ended_at IS NULL WHERE w.agent=?""", (agent,),
    ).fetchone()
    if row is None or row["generation_floor"] == 0:
        return 0
    if (row["channel"] == channel and row["handle"]
            and binding_status(row["state"], row["generation"], row["expires_at"], now) == "ready"):
        return int(row["generation"])
    return None


def disable(db: sqlite3.Connection, actor: str, agent: str, now: float) -> dict[str, str]:
    """Turn wake off and cancel this agent's reserved attempts.

    Self keeps approval; a channel lead revokes it. Repeats stay revoked.
    A missing row changes nothing, so its reservations stay.
    """
    _clock(now)
    _require_reader(db, actor, agent)
    row = db.execute(
        "SELECT state, approved_by FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    if row is None:
        return {"agent": agent, "state": "off", "approval": "revoked"}
    cancel_reserved(db, agent)
    if actor == agent and row["approved_by"] is not None and row["state"] in ("verified", "off"):
        db.execute(
            """UPDATE wake_targets SET state='off', nonce_hash=NULL, nonce_until=NULL
               WHERE agent=?""",
            (agent,),
        )
        return {"agent": agent, "state": "off", "approval": "kept"}
    db.execute(
        """UPDATE wake_targets SET state='off', approved_by=NULL, nonce_hash=NULL, nonce_until=NULL
           WHERE agent=?""",
        (agent,),
    )
    return {"agent": agent, "state": "off", "approval": "revoked"}


def show(db: sqlite3.Connection, actor: str, agent: str) -> dict[str, str | None]:
    """Return the current binding projection for the agent or a lead of one of its channels."""
    _require_reader(db, actor, agent)
    row = db.execute(
        "SELECT method, thread_uuid, state, set_at FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    parent = _parent(db, agent)
    if row is None or row["method"] in ROUTES:
        route = _effective_route(db, agent, None if row is None else str(row["method"]), parent)
        # Without a parent, "none" is a wake that was turned off and whose chat went to another name.
        wake = "off" if row is not None and row["method"] == "none" and parent is None else None
        return {
            "agent": agent, "wake": wake, "thread": None, "handshake": None, "parent_route": route,
        }
    ability = capabilities(row["method"])
    thread = f"…{row['thread_uuid'][-4:]}" if ability.names_chat and row["thread_uuid"] else None
    attempt = None
    if row["state"] in ("approved", "verified"):
        attempt = db.execute(
            """SELECT state FROM wake_attempts
               WHERE agent=? AND stage='H' AND at>=?
               ORDER BY at DESC, id DESC LIMIT 1""",
            (agent, float(row["set_at"])),
        ).fetchone()
    return {
        "agent": agent,
        **({} if ability.name == DEFAULT_METHOD else {"method": ability.name}),
        "wake": str(row["state"]),
        "thread": thread,
        "handshake": None if attempt is None else str(attempt["state"]),
        "parent_route": _effective_route(db, agent, str(row["method"]), parent, state=str(row["state"])),
    }


def parent_route(
    db: sqlite3.Connection, actor: str, agent: str, route: str, now: float,
) -> dict[str, str]:
    """Turn parent routing on or off for a helper.

    Off is harmless in every state. Replacing the saved route cancels this
    agent's reserved attempts. A live Codex binding is left in place.
    """
    _clock(now)
    if route not in ("on", "off"):
        raise InvalidInput()
    if not _member(db, agent):
        raise NotAllowed()
    parent = _parent(db, agent)
    if not _authorized(db, actor, agent, parent):
        raise NotAllowed()
    if parent is None:
        raise InvalidTransition()
    if not _may_route(db, actor, agent, parent, route):
        raise NotAllowed()
    row = db.execute("SELECT method, state FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    # A chat keeps its binding until it is turned off. A connector's binding ends with the connector.
    names_chat = row is not None and row["method"] not in ROUTES and capabilities(row["method"]).names_chat
    direct = row is not None and row["method"] not in ROUTES and (
        row["state"] != "off" if names_chat else row["state"] in _LIVE_STATES
    )
    if route == "on":
        if direct:
            raise InvalidTransition()
        _set_parent(db, agent, now, row is None)
        return {"agent": agent, "parent_route": "on", "parent": parent}
    if not direct and not names_chat:
        _persist_off(db, agent, now, row is None)
    return {"agent": agent, "parent_route": "off"}


def _clock(now: float) -> None:
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise InvalidInput()


def _parent(db: sqlite3.Connection, agent: str) -> str | None:
    row = db.execute("SELECT joined_by FROM agents WHERE name=?", (agent,)).fetchone()
    if row is None:
        raise NotFound()
    return None if row["joined_by"] is None else str(row["joined_by"])


def _member(db: sqlite3.Connection, agent: str) -> bool:
    return db.execute("SELECT 1 FROM team_members WHERE agent=? LIMIT 1", (agent,)).fetchone() is not None


def leads_agent_channel(db: sqlite3.Connection, actor: str, agent: str) -> bool:
    """Return whether the actor leads a channel that the agent belongs to."""
    return db.execute(
        """SELECT 1 FROM team_members target
           JOIN channels c ON c.channel=target.channel AND c.lead=?
           JOIN team_members caller ON caller.channel=target.channel AND caller.agent=?
           WHERE target.agent=? LIMIT 1""",
        (actor, actor, agent),
    ).fetchone() is not None


def _require_reader(db: sqlite3.Connection, actor: str, agent: str) -> None:
    if not _member(db, agent) or (actor != agent and not leads_agent_channel(db, actor, agent)):
        raise NotAllowed()


def shares_channel(db: sqlite3.Connection, agent: str, parent: str) -> bool:
    """Return whether both agents belong to one channel."""
    return db.execute(
        """SELECT 1 FROM team_members helper
           JOIN team_members parent ON parent.channel=helper.channel AND parent.agent=?
           WHERE helper.agent=? LIMIT 1""",
        (parent, agent),
    ).fetchone() is not None


def _authorized(db: sqlite3.Connection, actor: str, agent: str, parent: str | None) -> bool:
    if actor == agent:
        return True
    if parent is not None and actor == parent and shares_channel(db, agent, parent):
        return True
    return leads_agent_channel(db, actor, agent)


def _may_route(db: sqlite3.Connection, actor: str, agent: str, parent: str, route: str) -> bool:
    if actor == agent or (actor == parent and shares_channel(db, agent, parent)):
        return True
    return route == "off" and leads_agent_channel(db, actor, agent)


def _effective_route(
    db: sqlite3.Connection, agent: str, method: str | None, parent: str | None, *, state: str | None = None,
) -> str | None:
    """Resolve parent routing from an explicit row, otherwise the Claude helper default."""
    if parent is None or not shares_channel(db, agent, parent):
        return None
    if method == "none" or (uses_connector(method) and state in _LIVE_STATES):
        return "off"
    if method == "parent":
        return "on"
    kind = db.execute("SELECT kind FROM agents WHERE name=?", (agent,)).fetchone()
    policy = resolve_board_policy(BoardPolicyContext())
    if kind is not None and kind["kind"] == "claude" and policy.parent_copy_default:
        return "on"
    return "off"


def _persist_off(db: sqlite3.Connection, agent: str, now: float, insert: bool) -> None:
    if insert:
        db.execute(
            """INSERT INTO wake_targets(agent, method, thread_uuid, state, approved_by, set_at)
               VALUES (?, 'none', NULL, 'off', NULL, ?)""",
            (agent, now),
        )
    else:
        _forget_binding(db, agent)
    cancel_reserved(db, agent)


def _forget_binding(db: sqlite3.Connection, agent: str) -> None:
    db.execute(
        """UPDATE wake_targets
           SET method='none', thread_uuid=NULL, state='off', approved_by=NULL,
               nonce_hash=NULL, nonce_until=NULL
           WHERE agent=?""",
        (agent,),
    )


def end_binding(db: sqlite3.Connection, agent: str) -> None:
    """End the agent's own wake with its request, its approval and what waits to be sent. A route to a parent stays."""
    row = db.execute("SELECT method FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    if row is None or row["method"] in ROUTES:
        return
    _forget_binding(db, agent)
    cancel_reserved(db, agent)


def release_chat(db: sqlite3.Connection, agent: str, now: float) -> None:
    """End a wake that nobody uses, so that its chat is free for another name.

    The row stays, and with it the floor that keeps old generations void. An old helper gets the route to its
    parent, because no route at all would also stop the copies of its work.
    """
    if _parent(db, agent) is None:
        end_binding(db, agent)
    else:
        _set_parent(db, agent, now, False)


def _set_parent(db: sqlite3.Connection, agent: str, now: float, insert: bool) -> None:
    if insert:
        db.execute(
            """INSERT INTO wake_targets(agent, method, thread_uuid, state, approved_by, set_at)
               VALUES (?, 'parent', NULL, 'off', NULL, ?)""",
            (agent, now),
        )
    else:
        db.execute(
            """UPDATE wake_targets
               SET method='parent', thread_uuid=NULL, state='off', approved_by=NULL,
                   session_handle=NULL, nonce_hash=NULL, nonce_until=NULL
               WHERE agent=?""",
            (agent,),
        )
    cancel_reserved(db, agent)
