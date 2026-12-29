"""Wake controls on the authenticated local listener."""

from collections.abc import Callable
from hashlib import sha256
import logging
import sqlite3

from . import api_wake_chat, store_wake_dispatch, store_wake, store_wake_controls as controls
from . import store_wake_recovery as recovery
from . import store_wake_permission as permission
from . import store_wake_budget as budget
from . import store_wake_limit as limits
from .api import _Fields
from .errors import BoardError, InvalidInput, InvalidTransition, NotAllowed, NotFound
from .store import Store
from .store_identity import canonical_name
from .store_pickup_read import target_for
from .wake_channel_registry import ChannelNotice, ChannelRegistry, Connector
from .store_wake_binding import binding_status, chat_holder
from .store_wake_approval import approval_route, post_pending_notice
from .store_wake_delivery import HandshakeReservation, finish_delivery, prepare_handshake
from .store_wake_hold import QUEUED, SENT_BY_ITSELF, UNKNOWN
from .wake_methods import DEFAULT_METHOD, KINDS, capabilities, is_wake_method, matching, uses_connector

_LOG = logging.getLogger(__name__)
_CONNECTED = matching(lambda method: method.needs_connector)
Reply = api_wake_chat.Reply
_PROMPT_OPEN = " (permission prompt open)"
LIMIT_LABELS = {"day": "daily wake limit reached", "hour": "hourly wake limit reached"}
_HELD_LABELS = {label: label + _PROMPT_OPEN for label in ("stalled", "needs owner")}


def _delivery_label(
    state: str | None, recovery_status: str | None, now: float, *,
    sent_at: float | None, received_at: float | None, reported_at: float | None,
) -> str | None:
    """Return the owner-facing delivery label for one dispatch row, or None when there is nothing to show.

    A recovery status wins over the delivery state. While a permission hold is in force the label
    is the hold's own; once it lapses, a prompt reported and never cleared is named on every label.
    """
    delivery: str | None
    if state == "sent":
        delivery = "awaiting pickup" if sent_at is not None and now - sent_at >= 60 else "sent (pickup unconfirmed)"
    elif state == "idle":
        delivery = "received" if received_at is not None else None
    else:
        delivery = {"dispatching": "queued", "needs_permission": "needs permission",
                    "deferred": "deferred (waiting for the window)", "expired": None,
                    "revoked": None}.get(state or "", state)
    if state == "needs_permission" and recovery_status in _HELD_LABELS:
        # Owner decision: an escalated duty keeps its label and also names the open prompt.
        return _HELD_LABELS[recovery_status]
    label = recovery_status or delivery
    if label and state != "needs_permission" and reported_at is not None:
        # Owner decision: once the hold lapses, every label names the prompt reported and never cleared.
        label += _PROMPT_OPEN
    return label


def _delivery_view(db: sqlite3.Connection, target: str, now: float) -> dict[str, object] | None:
    """Read one agent's binding and delivery fields for ``wake show``; None when it was never bound.

    Recovery statuses, a wake limit and the reported prompt describe a live binding only, so they
    are read only while the dispatcher's own check says the generation is current.
    """
    status = db.execute(
        """SELECT w.state,w.generation,w.expires_at,w.channel,w.method,d.newest_event_id,d.state AS delivery,d.sent_at,d.received_at,
                  d.permission_reported_at
           FROM wake_targets w LEFT JOIN wake_dispatch d USING(agent,generation)
           WHERE w.agent=? AND (w.repo_id IS NOT NULL OR w.generation_floor>0)""", (target,),
    ).fetchone()
    if status is None:
        return None
    bound = store_wake_dispatch.binding(db, store_wake_dispatch.BindingKey(target, status["generation"]), now) if status["generation"] else None
    held = limits.hold(db, bound, now) if bound is not None else None
    recovery_status = None
    if held is not None:
        recovery_status = LIMIT_LABELS[held.limit]
    elif bound is not None:
        recovery_status = recovery.status(db, target, status["generation"], status["channel"], status["method"],
                                          status["newest_event_id"] or 0, now)
    label = _delivery_label(status["delivery"], recovery_status, now, sent_at=status["sent_at"],
                            received_at=status["received_at"],
                            reported_at=status["permission_reported_at"] if bound is not None else None)
    return {"binding_state": binding_status(status["state"], status["generation"], status["expires_at"], now),
            "delivery_state": label, "sent_at": status["sent_at"], "received_at": status["received_at"],
            "expires_at": status["expires_at"],
            **({"wake_limit": held.limit, "next_wake_at": held.opens_at} if held is not None else {})}


def _apply_hold(db: sqlite3.Connection, view: dict[str, object], generation: int, reason: str | None) -> None:
    """Replace the shown state of a binding that waits for its chat, as a disconnected terminal's is replaced."""
    row = db.execute("SELECT state FROM wake_dispatch WHERE agent=? AND generation=?", (view["agent"], generation)).fetchone()
    waits = row is not None and row["state"] == "deferred"
    if waits and str(view.get("delivery_state")).startswith("deferred"):
        view["delivery_state"] = "deferred (waiting for the chat)"
    if reason == "opencode_gone":
        view["unavailable_reason"] = reason
    elif reason is not None and (waits or view["wake"] == "approved"):
        if reason == QUEUED:
            view["delivery_state"] = "awaiting pickup"
        elif reason in SENT_BY_ITSELF:
            view["unavailable_reason"] = reason  # It explains the wait of a wake that works.
        elif reason == UNKNOWN:
            view.update(delivery_state="delivery unknown", unavailable_reason="notice_unknown")
        else:
            view.update(wake="unavailable" if reason.startswith("opencode_") else "held", unavailable_reason=reason)
    if view.get("delivery_state") == "uncertain":
        view["delivery_state"] = "delivery uncertain"


def _target(values: dict[str, object], actor: str) -> str:
    value = values.get("agent", actor)
    if not isinstance(value, str):
        raise InvalidInput()
    return canonical_name(value)


def dispatch(
    store: Store, actor: str, handle: str, method: str, path: str, values: dict[str, object],
    *, wake_available: bool, channels: ChannelRegistry | None = None, codex_reason: str | None = None,
    hold_reason: Callable[[str, int], str | None] = lambda _agent, _generation: None,
) -> Reply | api_wake_chat.ChatStep:
    """Validate a wake action under the caller's authenticated scope.

    An optional reservation is returned only after commit and is never
    serialized. Submit it after releasing the authentication lock. A request
    that names an OpenCode chat returns a step for ``complete`` to run then.
    """
    db = store._db
    if (method, path) == ("GET", "/wake"):
        _Fields(values, optional=("agent",))
        with store._read() as now:
            target = _target(values, actor)
            view = controls.show(db, actor, target)
            binding = db.execute(
                """SELECT a.kind, w.method, w.session_handle, w.thread_uuid, w.generation FROM agents a
                   LEFT JOIN wake_targets w ON w.agent=a.name WHERE a.name=?""", (target,),
            ).fetchone()
            if uses_connector(binding["method"]):
                if view["wake"] in ("pending", "approved", "verified") and (
                    channels is None or not channels.connected(target, binding["session_handle"], binding["thread_uuid"])
                ):
                    view.update(wake="unavailable", unavailable_reason="channel_disconnected")
            elif binding["kind"] == "claude" and binding["method"] is None and view["parent_route"] != "on":
                view.update(wake="unavailable", unavailable_reason="terminal_channel_required")
            elif binding["kind"] not in KINDS and binding["method"] is None:
                view.update(wake="unavailable", unavailable_reason="unsupported_tool")
            elif not wake_available and binding["method"] == DEFAULT_METHOD and view["wake"] in ("approved", "verified"):
                view["wake"] = "unavailable"
                if codex_reason is not None:
                    view["unavailable_reason"] = codex_reason
            if view["wake"] == "pending" and not capabilities(binding["method"]).owner_approves:
                view.update(approval_route(db))
            delivery = _delivery_view(db, target, now)
            pauses = db.execute(
                """SELECT p.thread_id,p.agent_low,p.agent_high,p.paused_at FROM wake_dispatch_pauses p
                   JOIN tasks t ON t.id=p.thread_id
                   JOIN team_members m ON m.channel=t.channel AND m.agent=?
                   WHERE p.paused_at IS NOT NULL AND ? IN (p.agent_low,p.agent_high)
                   ORDER BY p.paused_at,p.thread_id,p.agent_low,p.agent_high LIMIT 50""", (target, target),
            ).fetchall()
            reply: dict[str, object] = {**view, **(delivery or {})}
            if is_wake_method(binding["method"]) and capabilities(binding["method"]).own_lane:
                _apply_hold(db, reply, binding["generation"], hold_reason(target, binding["generation"]))
        if pauses:
            reply["pauses"] = [{"task": f"T{p[0]}", "first": p[1], "second": p[2], "since": p[3]} for p in pauses]
        return reply, None
    if method != "POST":
        raise NotFound()
    if path == "/wake/enable" and "opencode_session" in values:
        return api_wake_chat.enable(store, actor, handle, values)
    if path == "/wake/enable":
        terminal = "claude_channel" in values
        key = "claude_channel" if terminal else "codex_thread"
        thread = _Fields(values, required=(key,)).text(key)
        with store._write() as now:
            method_name = "claude_channel" if terminal else DEFAULT_METHOD
            state = store_wake.enable(db, actor, handle, thread, now, method=method_name)
            if terminal and (channels is None or not channels.connected(actor, handle, thread)):
                raise InvalidTransition()
            approval = {}
            if state == "pending":
                approval = approval_route(db)
                post_pending_notice(store, actor, now, approval)
            job = prepare_handshake(db, actor, now) if state == "approved" else None
        result: dict[str, object] = {"agent": actor, "state": state, "handshake": None, **approval}
        if terminal:
            result.update(method=method_name, thread=None)
        else:
            result["thread"] = "…" + thread[-4:]
        return result, job
    if path == "/wake/approve":
        agent = canonical_name(_Fields(values, required=("agent",)).text("agent"))
        with store._write() as now:
            store_wake.approve(db, actor, agent, now)
            job = prepare_handshake(db, agent, now)
        return {"agent": agent, "state": "approved", "handshake": None}, job
    if path == "/wake/confirm":
        fields = _Fields(values, required=("nonce",), optional=("opencode_session",))
        nonce = fields.text("nonce")
        if not nonce.isprintable():
            raise InvalidInput()
        with store._write() as now:
            bound = store_wake.confirming_chat(db, actor, nonce)
            if bound is None:
                return {"agent": actor, "state": store_wake.confirm(db, actor, handle, nonce, now)}, None
        return api_wake_chat.confirm(store, actor, handle, nonce, fields.optional("opencode_session"), bound)
    if path == "/wake/permission":
        # Kind only: the hook never sends prompt text, tool input or paths.
        fields = _Fields(values, required=("binding",), optional=("state",))
        given = fields.optional("state")
        state = "waiting" if given is None else given
        if state not in ("waiting", "clear"):
            raise InvalidInput()
        report = permission.report if state == "waiting" else permission.clear
        with store._write() as now:
            if not report(db, actor, handle, fields.text("binding"), now):
                raise NotAllowed()
        return {"agent": actor, "state": state}, None
    if path == "/wake/disable":
        _Fields(values, optional=("agent",))
        with store._write() as now:
            return dict(controls.disable(db, actor, _target(values, actor), now)), None
    if path == "/wake/parent-route":
        route = _Fields(values, required=("route",), optional=("agent",)).text("route")
        if route not in {"on", "off"}:
            raise InvalidInput()
        with store._write() as now:
            return dict(controls.parent_route(db, actor, _target(values, actor), route, now)), None
    raise NotFound()


def owner_approve(
    store: Store, actor: str, values: dict[str, object], chats: api_wake_chat.Chats | None = None,
) -> Reply:
    """Show the owner a pending request, or approve it when the reference they were shown comes back.

    Without ``request`` nothing changes, so a caller that never saw the request cannot approve one.
    """
    if actor != "owner":
        raise NotAllowed()
    fields = _Fields(values, required=("agent",), optional=("request",))
    agent = canonical_name(fields.text("agent"))
    request = fields.optional("request")
    if "request" in values and request is None:
        raise InvalidInput()
    with store._read() as now:
        shown = store_wake.pending_request(store._db, agent, now)
        chat = store_wake.pending_chat(store._db, agent)
    if chat is not None:
        if chats is None:
            raise InvalidTransition(reason="opencode_missing")
        return api_wake_chat.approve(store, actor, shown, chat, request).run(chats)
    if request is None:
        return shown, None
    with store._write() as now:
        store_wake.approve_request(store._db, actor, agent, request, now)
        job = prepare_handshake(store._db, agent, now)
    return {"agent": agent, "state": "approved", "handshake": None}, job


def complete(
    store: Store, reply: Reply | api_wake_chat.ChatStep, enqueue: Callable[[HandshakeReservation], bool], *,
    chats: api_wake_chat.Chats | None = None,
) -> dict[str, object]:
    """Run what must wait for the authentication lock, then report queue acceptance apart from the committed approval."""
    if isinstance(reply, api_wake_chat.ChatStep):
        if chats is None:
            raise InvalidTransition(reason="opencode_missing")
        reply = reply.run(chats)
    result, job = reply
    if job is None:
        return result
    try:
        accepted = enqueue(job)
    except (BoardError, sqlite3.Error):
        _LOG.error("wake_enqueue_failed")
        accepted = False
    if accepted:
        result["handshake"] = "queued"
    else:
        try:
            with store._write():
                finish_delivery(store._db, job.attempt_id, "reserved", "failed")
        except (BoardError, sqlite3.Error):
            # Startup recovery settles outstanding reservations if the store is unavailable.
            _LOG.error("wake_enqueue_settle_failed")
    return result

def register_channel(
    store: Store, channels: ChannelRegistry, actor: str, handle: str, values: dict[str, object], *, capacity: int,
) -> Connector:
    """Check membership and persisted ownership before admitting a live poll."""
    fields = _Fields(values, required=("binding", "instance"))
    binding, instance = fields.text("binding"), fields.text("instance")
    relaunched = channels.relaunched(binding, instance)
    with store._read() as now:
        db = store._db
        store_wake._require_live_kind(db, actor, handle, "claude")
        link = chat_holder(db, binding, now)
        if link is not None and link.agent != actor and link.in_use:
            raise InvalidTransition(reason="chat_in_use")  # The connector tries again after this code.
        own = db.execute("SELECT session_handle,method FROM wake_targets WHERE thread_uuid=? AND agent=?", (binding, actor)).fetchone()
        if own is not None and (own["session_handle"] != handle or not uses_connector(own["method"])):
            raise NotAllowed()
        lease = channels.register(actor, handle, binding, instance, capacity=capacity)
    if relaunched:
        # Only an admitted new connector process proves the old prompt is gone. The lease is
        # already polling, so a failed release is only logged: the hold's deadline still resumes
        # reminders, and the label keeps naming the prompt until the next clear, bound read or board write.
        try:
            with store._write() as now:
                permission.clear(store._db, actor, handle, binding, now)
        except (BoardError, sqlite3.Error):
            _LOG.warning("wake_permission_release_failed")
    return lease


def current_notice(store: Store, lease: Connector, notice: ChannelNotice) -> bool:
    """Consume the persisted authorization once, just before the connector write."""
    with store._write() as now:
        db = store._db
        if notice.generation is not None:
            return store_wake_dispatch.channel_notice_current(
                db, notice.attempt_id, store_wake_dispatch.BindingKey(lease.actor, notice.generation),
                lease.handle, lease.binding, now,
            ) and budget.take_channel(db, "dispatch_attempt_id", notice.attempt_id)
        row = db.execute(
            f"""SELECT a.stage,a.pickup_id,w.state,w.nonce_hash,w.nonce_until FROM wake_attempts a
               JOIN wake_targets w ON w.agent=a.agent
               WHERE a.id=? AND a.agent=? AND a.state='dispatching' AND w.method{_CONNECTED} AND w.generation=0
                 AND w.session_handle=? AND w.thread_uuid=? AND w.approved_by IS NOT NULL""",  # noqa: S608 - the condition comes from the method table
            (notice.attempt_id, lease.actor, lease.handle, lease.binding),
        ).fetchone()
        if row is None:
            return False
        if notice.nonce is not None:
            return bool(row["stage"] == "H" and row["state"] == "approved" and row["nonce_until"]
                        and row["nonce_until"] > now and row["nonce_hash"] == sha256(notice.nonce.encode()).hexdigest()
                        and store_wake._member_somewhere(db, lease.actor)) and budget.take_channel(db, "legacy_attempt_id", notice.attempt_id)
        return bool(row["stage"] in ("W", "1") and row["state"] == "verified"
                    and target_for(db, row["pickup_id"]) == lease.actor
                    and store_wake._dispatch_current(db, lease.actor, row["pickup_id"])) and budget.take_channel(db, "legacy_attempt_id", notice.attempt_id)
