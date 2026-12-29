"""Wake binding, reservation, dispatch fencing and startup recovery.

Callers own the transaction and the clock. Nothing here commits, and reservation
records carry no path, nonce, or thread UUID.
"""

from dataclasses import dataclass, field
import hashlib
import json
import math
import re
import sqlite3
from typing import cast

from . import store_wake_dispatch
from .errors import IdentityConflict, InvalidInput, InvalidTransition, NotAllowed, NotFound
from .store_common import MAX_PAGE_SIZE
from .store_roles import membership
from .store_wake_approval import approval_route, pending_since
from .store_wake_binding import HANDSHAKE_SECONDS, chat_holder
from .store_wake_cancel import cancel_reserved
from .store_wake_controls import leads_agent_channel, release_chat, shares_channel
from .store_wake_controls import disable as disable_wake_control
from .wake_methods import CHAT_UUID, DEFAULT_METHOD, ROUTES, WakeMethod, bound_kind, capabilities, kind_needs_project

_UUID = CHAT_UUID
_NONCE = re.compile(r"[^\s\x00-\x1f]{1,128}")
_WAKE_STAGES = ("W", "1")
MAX_ACTIVE_BINDINGS = 32
BINDING_RENEW_INTERVAL_SECONDS = 600
BINDING_LEASE_SECONDS = 7 * 24 * 60 * 60
_AGENT_WINDOW_SECONDS = 300
_BOARD_WINDOW_SECONDS = 3600
_AGENT_ATTEMPT_LIMIT = 1
_BOARD_REMINDER_LIMIT = 20
_BOARD_HANDSHAKE_LIMIT = 10
_APPROVED_STATES = ("approved", "verified", "stale", "off")


@dataclass(frozen=True, slots=True)
class TargetBinding:
    """The target's wake binding without proof material."""

    agent: str
    state: str


@dataclass(frozen=True, slots=True)
class BoundChat:
    """A chat that must be read from its host, and the Git directory it must work in."""

    chat: str = field(repr=False)
    git_dir: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Deadlines:
    """Wake and escalation deadlines copied from the pickup row."""

    wake_due: float | None
    next_due: float | None


@dataclass(frozen=True, slots=True)
class Reservation:
    """One reserved wake attempt and the deadlines it was taken against."""

    pickup_id: int
    stage: str
    agent: str
    binding: TargetBinding
    attempt_id: int
    deadlines: Deadlines


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """A dispatch CAS outcome. changed is true only for the call that left reserved."""

    state: str
    changed: bool


def renew_binding_lease(db: sqlite3.Connection, agent: str, handle: str, now: float, *, kind: str | None = None) -> None:
    """Extend an unexpired verified binding only for activity from its current session.

    A caller that knows the agent's kind passes it, and a kind that needs a project keeps its old end without one.
    """
    if kind is not None and kind_needs_project(kind) and bound_project(db, agent) is None:
        return
    db.execute(
        """UPDATE wake_targets SET expires_at=max(expires_at,?)
           WHERE agent=? AND session_handle=? AND state='verified' AND generation>0 AND expires_at>?
           AND expires_at<=?
           AND EXISTS (SELECT 1 FROM sessions s WHERE s.name=wake_targets.agent
                       AND s.handle=wake_targets.session_handle AND s.ended_at IS NULL)""",
        (now + BINDING_LEASE_SECONDS, agent, handle, now, now + BINDING_LEASE_SECONDS - BINDING_RENEW_INTERVAL_SECONDS),
    )


def _require_enabler(db: sqlite3.Connection, agent: str, session_handle: str, kind: str) -> None:
    registered = db.execute("SELECT kind FROM agents WHERE name=?", (agent,)).fetchone()
    if registered is not None and registered["kind"] != kind:
        raise NotAllowed(reason="wake_other_tool")
    _require_live_kind(db, agent, session_handle, kind)
    if db.execute("SELECT joined_by FROM agents WHERE name=?", (agent,)).fetchone()[0] is not None:
        raise NotAllowed("Helpers receive wake through their coordinator", reason="helper_uses_parent")


def chat_project(db: sqlite3.Connection, agent: str, session_handle: str, method: str) -> tuple[str, str, str]:
    """Return the channel, repository id and Git directory a new request would bind, or refuse the agent."""
    _require_enabler(db, agent, session_handle, capabilities(method).kind)
    return _attached_project(db, agent)


def _attached_project(db: sqlite3.Connection, agent: str) -> tuple[str, str, str]:
    row = db.execute(
        """SELECT c.channel,c.repo_id,c.git_dir FROM agents a
           JOIN channels c ON c.channel=json_extract(a.channels,'$[0]')
           JOIN team_members m ON m.channel=c.channel AND m.agent=a.name
           WHERE a.name=? AND c.repo_id IS NOT NULL AND c.git_dir IS NOT NULL""", (agent,),
    ).fetchone()
    if row is None:
        raise InvalidTransition(reason="opencode_no_project")
    return str(row["channel"]), str(row["repo_id"]), str(row["git_dir"])


def bound_project(db: sqlite3.Connection, agent: str) -> str | None:
    """Return the Git directory of the bound channel, or None when that project is no longer the agent's."""
    row = db.execute(
        """SELECT c.git_dir FROM wake_targets w JOIN channels c ON c.channel=w.channel AND c.repo_id=w.repo_id
           JOIN team_members m ON m.channel=c.channel AND m.agent=w.agent WHERE w.agent=?""", (agent,),
    ).fetchone()
    return None if row is None or row["git_dir"] is None else str(row["git_dir"])


def enable(
    db: sqlite3.Connection, agent: str, session_handle: str, thread_uuid: str, now: float, *, method: str = DEFAULT_METHOD,
) -> str:
    """Record this window's own opt-in for its native wake transport."""
    _clock(now)
    ability = capabilities(method)
    _require_enabler(db, agent, session_handle, ability.kind)
    if not isinstance(thread_uuid, str) or not ability.binding_id.fullmatch(thread_uuid):
        raise InvalidInput()
    if ability.needs_project:
        _attached_project(db, agent)
    project = db.execute(
        """SELECT c.channel,c.repo_id FROM agents a
           JOIN channels c ON c.channel=json_extract(a.channels,'$[0]')
           JOIN team_members m ON m.channel=c.channel AND m.agent=a.name
           WHERE a.name=? AND c.repo_id IS NOT NULL""", (agent,),
    ).fetchone()
    current = db.execute(
        "SELECT method,thread_uuid,state,approved_by,session_handle,set_at,repo_id,channel FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    if current is not None and current["method"] == "parent":
        raise InvalidTransition()
    _take_unused_chat(db, agent, method, thread_uuid, now)
    same_binding = (
        current is not None
        and current["method"] == method
        and ((not ability.needs_connector and project is None) or current["session_handle"] == session_handle)
        and (project is None or (current["repo_id"], current["channel"]) == (project["repo_id"], project["channel"]))
        and current["thread_uuid"] == thread_uuid
    )
    kept = (same_binding and current["approved_by"] is not None and current["state"] in _APPROVED_STATES)
    state = "approved" if kept else "pending"
    set_at = now
    if state == "pending":
        if same_binding and current["state"] == "pending":
            set_at = float(current["set_at"])
        else:
            set_at = pending_since(db, agent, now)
    if ability.owner_approves and current is not None:
        # Each request is a new one, so that an approval of an earlier screen never fits it.
        set_at = max(now, math.nextafter(float(current["set_at"]), math.inf))
    db.execute(
        """
        INSERT INTO wake_targets(
            agent, method, thread_uuid, state, session_handle, approved_by, nonce_hash, nonce_until, set_at
        ) VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, ?)
        ON CONFLICT(agent) DO UPDATE SET
            method=excluded.method, thread_uuid=excluded.thread_uuid, state=excluded.state,
            session_handle=excluded.session_handle, nonce_hash=NULL, nonce_until=NULL, set_at=excluded.set_at,
            approved_by=CASE WHEN excluded.state='approved' THEN wake_targets.approved_by ELSE NULL END
        """,
        (agent, method, thread_uuid, state, session_handle, set_at),
    )
    # Closing the old generation also expires its outstanding dispatch in this transaction.
    db.execute("UPDATE wake_targets SET generation=0,channel=NULL,repo_id=NULL,expires_at=NULL WHERE agent=?", (agent,))
    if project is not None:
        db.execute("UPDATE wake_targets SET channel=?,repo_id=? WHERE agent=?", (*project, agent))
    if not kept:
        cancel_reserved(db, agent)
    return state


def _take_unused_chat(db: sqlite3.Connection, agent: str, method: str, thread_uuid: str, now: float) -> None:
    """End the unused wake of an earlier name of this chat, or refuse while that wake is in use.

    The chat id is the caller's word, not a proof. So only a link that nobody uses may change hands, and the new
    name still needs the approval and the confirmation inside the chat.
    """
    holder = chat_holder(db, thread_uuid, now)
    if holder is None or holder.agent == agent:
        return
    if holder.in_use:
        raise NotAllowed(reason="chat_in_use", name=holder.agent if shares_channel(db, agent, holder.agent) else None)
    if capabilities(method).owner_approves:
        chat = db.execute("SELECT opencode_chat FROM agents WHERE name=?", (agent,)).fetchone()["opencode_chat"]
        if chat != thread_uuid:  # Only the owner gives an OpenCode chat to another agent.
            raise IdentityConflict(reason="other_chat", name=agent)
    release_chat(db, holder.agent, now)


def approve(db: sqlite3.Connection, actor: str, agent: str, now: float) -> None:
    """Approve a pending binding as the control-channel lead."""
    _clock(now)
    route = approval_route(db)
    channel = route.get("control_channel")
    if channel is None:
        raise NotAllowed(reason="wake_not_approver")
    if route.get("approval_lead") != actor:
        if leads_agent_channel(db, actor, agent) and db.execute(
            "SELECT 1 FROM wake_targets WHERE agent=? AND state='pending'", (agent,),
        ).fetchone() is not None:
            raise NotAllowed(control_channel=channel)
        raise NotAllowed(reason="wake_not_approver")
    _approve_pending(db, actor, agent, now, shown=False)


def pending_chat(db: sqlite3.Connection, agent: str) -> BoundChat | None:
    """Return the chat of a pending request when its host must be read before the owner can judge it."""
    if not _require_pending(db, agent).needs_project:
        return None
    row = db.execute("SELECT thread_uuid FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    return BoundChat(str(row["thread_uuid"]), bound_project(db, agent))


def pending_request(db: sqlite3.Connection, agent: str, now: float) -> dict[str, object]:
    """Describe the request an approval would apply to, for the owner to read before confirming it.

    ``request`` is an opaque reference to exactly this binding; the chat id and session handle stay here.
    """
    _clock(now)
    _require_pending(db, agent)
    row = db.execute(
        "SELECT a.kind,w.method,w.thread_uuid,w.set_at FROM agents a JOIN wake_targets w ON w.agent=a.name WHERE a.name=?", (agent,),
    ).fetchone()
    return {
        "agent": agent, "tool": row["kind"], "method": row["method"],
        "thread": f"…{row['thread_uuid'][-4:]}" if capabilities(row["method"]).names_chat else None,
        "channels": _request_channels(db, agent), "pending_seconds": max(0, int(now - float(row["set_at"]))),
        "request": request_reference(db, agent),
    }


def approve_request(db: sqlite3.Connection, actor: str, agent: str, request: str, now: float) -> None:
    """Approve a pending binding for the owner, only while it is still the request they were shown."""
    _clock(now)
    if actor != "owner" or request_reference(db, agent) != request:
        raise NotAllowed()
    _approve_pending(db, actor, agent, now, shown=True)


def _request_channels(db: sqlite3.Connection, agent: str) -> list[str]:
    rows = db.execute("SELECT channel FROM team_members WHERE agent=? ORDER BY channel LIMIT ?", (agent, MAX_PAGE_SIZE))
    return [str(row["channel"]) for row in rows]


def request_reference(db: sqlite3.Connection, agent: str) -> str | None:
    """Digest what identifies this binding, its live session and the channels shown with it."""
    row = db.execute(
        "SELECT method,thread_uuid,state,session_handle,set_at,generation,generation_floor FROM wake_targets WHERE agent=?", (agent,),
    ).fetchone()
    if row is None:
        return None
    parts = [agent, *row, _live_handle(db, agent), _request_channels(db, agent)]
    if row["method"] not in ROUTES and capabilities(row["method"]).needs_project:
        bound = db.execute("SELECT channel,repo_id FROM wake_targets WHERE agent=?", (agent,)).fetchone()
        parts += [*bound, bound_project(db, agent)]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _require_pending(db: sqlite3.Connection, agent: str) -> WakeMethod:
    """Return the method of a binding that may be approved, or refuse. The lead and the owner share this one rule."""
    target = db.execute("SELECT kind FROM agents WHERE name=?", (agent,)).fetchone()
    binding = db.execute("SELECT state, method FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    if (
        target is None or binding is None or binding["state"] != "pending"
        or bound_kind(binding["method"]) != target["kind"]
        or not _member_somewhere(db, agent)
    ):
        raise NotAllowed(reason="wake_not_pending")
    return capabilities(binding["method"])


def _approve_pending(db: sqlite3.Connection, actor: str, agent: str, now: float, *, shown: bool) -> None:
    """Approve the pending binding for an approver the caller has already authorized.

    ``shown`` says that the owner read this exact request first. Some methods need that.
    """
    if _require_pending(db, agent).owner_approves and not shown:
        raise NotAllowed(reason="opencode_owner_only")
    updated = db.execute(
        """UPDATE wake_targets SET state='approved', approved_by=?, set_at=?
           WHERE agent=? AND state='pending'""",
        (actor, now, agent),
    )
    if updated.rowcount == 1:
        cancel_reserved(db, agent)


def queue_handshake(db: sqlite3.Connection, agent: str, nonce: str, now: float) -> None:
    """Store a one-use hashed handshake for an approved binding. The nonce is not retained."""
    _clock(now)
    if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        raise InvalidInput()
    row = db.execute(
        "SELECT state, session_handle FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    if row is None or row["state"] != "approved" or _live_handle(db, agent) != row["session_handle"]:
        raise NotAllowed()
    digest = hashlib.sha256(nonce.encode()).hexdigest()
    db.execute(
        "UPDATE wake_targets SET nonce_hash=?, nonce_until=? WHERE agent=? AND state='approved'",
        (digest, now + HANDSHAKE_SECONDS, agent),
    )


def confirm(db: sqlite3.Connection, agent: str, session_handle: str, nonce: str, now: float) -> str:
    """Verify the registering window, or burn the nonce when the window or the clock does not match."""
    _clock(now)
    if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        raise InvalidInput()
    digest = hashlib.sha256(nonce.encode()).hexdigest()
    row = db.execute(
        """SELECT agent, state, session_handle, nonce_until, channel, repo_id FROM wake_targets WHERE nonce_hash=?""",
        (digest,),
    ).fetchone()
    if row is None:
        raise NotAllowed(reason="wake_code_unknown")
    owner = str(row["agent"])
    same_window = (
        agent == owner
        and session_handle == row["session_handle"]
        and _live_handle(db, owner) == session_handle
        and row["state"] == "approved"
        and _member_somewhere(db, owner)
    )
    if not same_window:
        _burn(db, owner, failed=True)
        return "failed"
    if row["nonce_until"] is None or float(row["nonce_until"]) <= now:
        _burn(db, owner, failed=False)
        return "expired"
    if row["repo_id"] is not None:
        project = db.execute(
            """SELECT 1 FROM channels c JOIN team_members m USING(channel)
               WHERE m.agent=? AND c.channel=? AND c.repo_id=?""", (owner, row["channel"], row["repo_id"]),
        ).fetchone()
        if project is None:
            _burn(db, owner, failed=True)
            return "failed"
        active = db.execute(
            """SELECT count(*) FROM wake_targets w JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle
               WHERE s.ended_at IS NULL AND w.generation>0 AND w.state='verified' AND w.expires_at>?""", (now,),
        ).fetchone()[0]
        if active >= MAX_ACTIVE_BINDINGS:
            raise InvalidTransition("Active wake binding limit reached", reason="wake_binding_limit")
    updated = db.execute(
        """UPDATE wake_targets SET state='verified', nonce_hash=NULL, nonce_until=NULL
           WHERE agent=? AND state='approved'""",
        (owner,),
    )
    if updated.rowcount == 1:
        if row["repo_id"] is not None:
            binding = db.execute(
                """UPDATE wake_targets SET generation=generation_floor+1,generation_floor=generation_floor+1,
                   expires_at=? WHERE agent=? AND state='verified' AND generation=0 AND session_handle=? RETURNING generation""",
                (now + BINDING_LEASE_SECONDS, owner, session_handle),
            ).fetchone()
            if binding is None:
                raise InvalidTransition()
            # The duty projection imports Session from store_identity, which imports this module.
            from .store_actions import wake_duty_latest

            store_wake_dispatch.offer_pending(
                db, store_wake_dispatch.BindingKey(owner, binding[0]), now, wake_duty_latest,
            )
        cancel_reserved(db, owner)
    return "verified"


def confirming_chat(db: sqlite3.Connection, agent: str, nonce: str) -> BoundChat | None:
    """Return the bound chat when this agent's own chat must be checked before it confirms."""
    row = db.execute("SELECT method,thread_uuid,nonce_hash FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    if (row is None or row["method"] in ROUTES or not capabilities(row["method"]).needs_project
            or row["nonce_hash"] != hashlib.sha256(nonce.encode()).hexdigest()):
        return None
    return BoundChat(str(row["thread_uuid"]), bound_project(db, agent))


def fail_confirmation(db: sqlite3.Connection, agent: str) -> str:
    """Burn a confirmation that this agent ran in another chat than the bound one."""
    _burn(db, agent, failed=True)
    return "failed"


def disable(db: sqlite3.Connection, agent: str, session_handle: str, now: float) -> None:
    """Disable wake using the current self-disable rule after checking the live window."""
    _require_live_kind(db, agent, session_handle, "codex")
    disable_wake_control(db, agent, agent, now)
    cancel_reserved(db, agent)


def invalidate_session(db: sqlite3.Connection, agent: str, now: float) -> None:
    """Stale an approved binding after its window is replaced. A never-approved opt-in stays pending."""
    _clock(now)
    updated = db.execute(
        """UPDATE wake_targets SET state='stale', nonce_hash=NULL, nonce_until=NULL
           WHERE agent=? AND approved_by IS NOT NULL AND state IN ('pending', 'approved', 'verified')""",
        (agent,),
    )
    if updated.rowcount == 1:
        cancel_reserved(db, agent)


def reserve(
    db: sqlite3.Connection, pickup_id: int, stage: str, agent: str, now: float,
) -> Reservation | None:
    """Reserve one wake stage inside the caller's transaction, or return None when it must not fire."""
    _clock(now)
    if stage not in _WAKE_STAGES:
        raise InvalidInput()
    row = _obligation(db, pickup_id)
    if row is None or not _eligible(db, row, agent, now):
        return None
    predecessors = _predecessor_ids(db, row) if row["kind"] == "review" else []
    if _stage_taken(db, stage, [int(row["id"]), *predecessors]):
        return None
    # §7 / §16: one admitted wake per target per 5 minutes, and 20 reminders per board per hour.
    # A refusal is recorded as rate_limited and does not consume either budget.
    if _rolling_limit(db, agent, now, handshake=False):
        _insert_attempt(db, int(row["id"]), stage, agent, now, "rate_limited")
        return None
    attempt_id = _reserve_attempt(db, int(row["id"]), stage, agent, now)
    if attempt_id is None:
        return None
    wake_due = float(row["wake_due"])
    next_due = None if row["next_due"] is None else float(row["next_due"])
    return Reservation(
        int(row["id"]), stage, agent, TargetBinding(agent, "verified"), attempt_id, Deadlines(wake_due, next_due),
    )


def begin_dispatch(db: sqlite3.Connection, attempt_id: int, now: float) -> DispatchResult:
    """Move a reserved attempt to dispatching, or cancel it when its winning binding or target no longer holds.

    A repeat call returns the current state with changed false. It is not another winning transition.
    """
    _clock(now)
    row = db.execute(
        "SELECT id, state, agent, pickup_id, at FROM wake_attempts WHERE id=?", (attempt_id,)
    ).fetchone()
    if row is None:
        raise NotFound()
    if row["state"] != "reserved":
        return DispatchResult(str(row["state"]), False)
    agent = str(row["agent"])
    won = _reservation_binding(db, agent, float(row["at"])) and _dispatch_current(
        db, agent, int(row["pickup_id"])
    )
    if won:
        updated = db.execute(
            "UPDATE wake_attempts SET state='dispatching' WHERE id=? AND state='reserved'", (attempt_id,)
        )
        if updated.rowcount == 1:
            return DispatchResult("dispatching", True)
        return DispatchResult(_attempt_state(db, attempt_id), False)
    updated = db.execute(
        "UPDATE wake_attempts SET state='cancelled' WHERE id=? AND state='reserved'", (attempt_id,)
    )
    if updated.rowcount == 1:
        return DispatchResult("cancelled", True)
    return DispatchResult(_attempt_state(db, attempt_id), False)


def recover_startup(db: sqlite3.Connection) -> None:
    """Close abandoned reservations and in-flight dispatches so neither is sent again."""
    db.execute("UPDATE wake_attempts SET state='cancelled' WHERE state='reserved'")
    db.execute("UPDATE wake_attempts SET state='ambiguous' WHERE state='dispatching'")


def _clock(now: float) -> None:
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise InvalidInput()


def _live_handle(db: sqlite3.Connection, agent: str) -> str | None:
    row = db.execute(
        "SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (agent,)
    ).fetchone()
    return None if row is None else str(row["handle"])


def _member_somewhere(db: sqlite3.Connection, agent: str) -> bool:
    return db.execute("SELECT 1 FROM team_members WHERE agent=? LIMIT 1", (agent,)).fetchone() is not None


def _require_live_kind(db: sqlite3.Connection, agent: str, session_handle: str, kind: str | None) -> None:
    row = db.execute("SELECT kind FROM agents WHERE name=?", (agent,)).fetchone()
    if row is None or row["kind"] != kind or not _member_somewhere(db, agent):
        raise NotAllowed()
    if _live_handle(db, agent) != session_handle:
        raise NotAllowed()


def _burn(db: sqlite3.Connection, agent: str, *, failed: bool) -> None:
    if not failed:
        db.execute(
            "UPDATE wake_targets SET nonce_hash=NULL, nonce_until=NULL WHERE agent=?", (agent,)
        )
        return
    updated = db.execute(
        """UPDATE wake_targets SET state='failed', nonce_hash=NULL, nonce_until=NULL WHERE agent=?""",
        (agent,),
    )
    if updated.rowcount == 1:
        cancel_reserved(db, agent)


def _obligation(db: sqlite3.Connection, pickup_id: int) -> sqlite3.Row | None:
    return cast(
        sqlite3.Row | None,
        db.execute(
            """
            SELECT p.id, p.thread_id, p.kind, p.slot, p.target, p.paused_at, p.wake_due, p.next_due,
                   p.pickup_event_id, p.closed_at, t.channel, a.kind AS target_kind
            FROM pickups p
            JOIN threads t ON t.id=p.thread_id
            LEFT JOIN agents a ON a.name=p.target
            WHERE p.id=?
            """,
            (pickup_id,),
        ).fetchone(),
    )


def _eligible(db: sqlite3.Connection, row: sqlite3.Row, agent: str, now: float) -> bool:
    if row["closed_at"] is not None or row["paused_at"] is not None or row["pickup_event_id"] is not None:
        return False
    if row["target"] != agent:
        return False
    if row["wake_due"] is None or float(row["wake_due"]) > now:
        return False
    if membership(db, str(row["channel"]), agent) is None:
        return False
    binding = db.execute(
        "SELECT state, session_handle, method FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    return (
        binding is not None
        and binding["state"] == "verified"
        and bound_kind(binding["method"]) == row["target_kind"]
        and binding["session_handle"] == _live_handle(db, agent)
    )


def _predecessor_ids(db: sqlite3.Connection, row: sqlite3.Row) -> list[int]:
    """Walk earlier review rows in this slot until a close reason other than superseded.

    pickups_open_thread covers only open rows, so this lookup on closed predecessors has no index.
    """
    found = []
    earlier = db.execute(
        """
        SELECT id, closed_reason FROM pickups
        WHERE thread_id=? AND kind='review' AND slot=? AND id<?
        ORDER BY id DESC
        """,
        (int(row["thread_id"]), int(row["slot"]), int(row["id"])),
    )
    for item in earlier:
        if item["closed_reason"] != "superseded":
            break
        found.append(int(item["id"]))
    return found


def _stage_taken(db: sqlite3.Connection, stage: str, pickup_ids: list[int]) -> bool:
    return any(_has_attempt(db, pickup_id, stage) for pickup_id in pickup_ids)


def _has_attempt(db: sqlite3.Connection, pickup_id: int, stage: str) -> bool:
    return db.execute(
        """SELECT 1 FROM wake_attempts
           WHERE pickup_id=? AND stage=? AND state!='rate_limited' LIMIT 1""",
        (pickup_id, stage),
    ).fetchone() is not None


def _rolling_limit(db: sqlite3.Connection, agent: str, now: float, *, handshake: bool) -> bool:
    """Count admitted wakes for this target and for the whole board, ignoring refusals."""
    agent_hits = db.execute(
        """SELECT count(*) FROM wake_attempts
           WHERE agent=? AND at>? AND state!='rate_limited'""",
        (agent, now - _AGENT_WINDOW_SECONDS),
    ).fetchone()
    if int(agent_hits[0]) >= _AGENT_ATTEMPT_LIMIT:
        return True
    board_hits = db.execute(
        """SELECT count(*) FROM wake_attempts
           WHERE at>? AND state!='rate_limited' AND (stage='H')=?""",
        (now - _BOARD_WINDOW_SECONDS, handshake),
    ).fetchone()
    board_limit = _BOARD_HANDSHAKE_LIMIT if handshake else _BOARD_REMINDER_LIMIT
    return int(board_hits[0]) >= board_limit


def next_handshake_at(db: sqlite3.Connection, agent: str, now: float) -> float | None:
    """Return when the rolling limits let the next handshake through, or nothing if they let one through now."""
    if not _rolling_limit(db, agent, now, handshake=True):
        return None
    # A window has room again when the oldest of its last admitted attempts leaves it.
    last_of_agent = db.execute(
        "SELECT at FROM wake_attempts WHERE agent=? AND at>? AND state!='rate_limited' ORDER BY at DESC LIMIT 1 OFFSET ?",
        (agent, now - _AGENT_WINDOW_SECONDS, _AGENT_ATTEMPT_LIMIT - 1),
    ).fetchone()
    last_of_board = db.execute(
        "SELECT at FROM wake_attempts WHERE stage='H' AND at>? AND state!='rate_limited' ORDER BY at DESC LIMIT 1 OFFSET ?",
        (now - _BOARD_WINDOW_SECONDS, _BOARD_HANDSHAKE_LIMIT - 1),
    ).fetchone()
    return max(float(row["at"]) + window for row, window in (
        (last_of_agent, _AGENT_WINDOW_SECONDS), (last_of_board, _BOARD_WINDOW_SECONDS)) if row is not None)


def _reserve_attempt(
    db: sqlite3.Connection, pickup_id: int, stage: str, agent: str, now: float,
) -> int | None:
    existing = db.execute(
        "SELECT id, state FROM wake_attempts WHERE pickup_id=? AND stage=?", (pickup_id, stage)
    ).fetchone()
    if existing is None:
        return _insert_attempt(db, pickup_id, stage, agent, now, "reserved")
    if existing["state"] != "rate_limited":
        return None
    updated = db.execute(
        """UPDATE wake_attempts SET state='reserved', agent=?, at=?
           WHERE id=? AND state='rate_limited'""",
        (agent, now, int(existing["id"])),
    )
    if updated.rowcount != 1:
        return None
    return int(existing["id"])


def _insert_attempt(
    db: sqlite3.Connection, pickup_id: int, stage: str, agent: str, now: float, state: str,
) -> int | None:
    inserted = db.execute(
        """
        INSERT INTO wake_attempts(pickup_id, stage, agent, at, state) VALUES (?,?,?,?,?)
        ON CONFLICT(pickup_id, stage) DO NOTHING
        """,
        (pickup_id, stage, agent, now, state),
    )
    if inserted.rowcount != 1:
        return None
    return int(db.execute("SELECT last_insert_rowid()").fetchone()[0])


def _reservation_binding(db: sqlite3.Connection, agent: str, attempt_at: float) -> bool:
    """Return whether this attempt still belongs to the binding generation that won it.

    Enable and approval advance the anchor. Binding changes that do not move
    the anchor still cancel reserved attempts in their own transaction.
    """
    row = db.execute("SELECT set_at FROM wake_targets WHERE agent=?", (agent,)).fetchone()
    if row is None or row["set_at"] is None:
        return False
    return float(row["set_at"]) <= attempt_at


def _dispatch_current(db: sqlite3.Connection, agent: str, pickup_id: int) -> bool:
    row = _obligation(db, pickup_id)
    if row is None or row["target"] != agent:
        return False
    if row["closed_at"] is not None or row["paused_at"] is not None or row["pickup_event_id"] is not None:
        return False
    if membership(db, str(row["channel"]), agent) is None:
        return False
    binding = db.execute(
        "SELECT state, session_handle, method FROM wake_targets WHERE agent=?", (agent,)
    ).fetchone()
    return (
        binding is not None
        and binding["state"] == "verified"
        and bound_kind(binding["method"]) == row["target_kind"]
        and binding["session_handle"] == _live_handle(db, agent)
    )


def _attempt_state(db: sqlite3.Connection, attempt_id: int) -> str:
    row = db.execute("SELECT state FROM wake_attempts WHERE id=?", (attempt_id,)).fetchone()
    if row is None:
        raise NotFound()
    return str(row["state"])
