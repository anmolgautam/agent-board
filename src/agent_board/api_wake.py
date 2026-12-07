"""Wake controls on the authenticated local listener."""

from collections.abc import Callable
import logging
import sqlite3

from . import store_wake, store_wake_controls as controls
from .api import _Fields
from .errors import BoardError, InvalidInput, NotFound
from .store import Store
from .store_identity import canonical_name
from .store_wake_delivery import HandshakeReservation, finish_delivery, prepare_handshake

_LOG = logging.getLogger(__name__)
Reply = tuple[dict[str, object], HandshakeReservation | None]


def _target(values: dict[str, object], actor: str) -> str:
    value = values.get("agent", actor)
    if not isinstance(value, str):
        raise InvalidInput()
    return canonical_name(value)


def dispatch(
    store: Store, actor: str, handle: str, method: str, path: str, values: dict[str, object],
    *, wake_available: bool,
) -> Reply:
    """Validate a wake action under the caller's authenticated scope.

    An optional reservation is returned only after commit and is never
    serialized. Submit it after releasing the authentication lock.
    """
    db = store._db
    if (method, path) == ("GET", "/wake"):
        _Fields(values, optional=("agent",))
        with store._read():
            view = controls.show(db, actor, _target(values, actor))
        if not wake_available and view["wake"] in ("approved", "verified"):
            view["wake"] = "unavailable"
        return dict(view), None
    if method != "POST":
        raise NotFound()
    if path == "/wake/enable":
        thread = _Fields(values, required=("codex_thread",)).text("codex_thread")
        with store._write() as now:
            state = store_wake.enable(db, actor, handle, thread, now)
            job = prepare_handshake(db, actor, now) if state == "approved" else None
        return {"agent": actor, "state": state, "thread": "…" + thread[-4:], "handshake": None}, job
    if path == "/wake/approve":
        agent = canonical_name(_Fields(values, required=("agent",)).text("agent"))
        with store._write() as now:
            store_wake.approve(db, actor, agent, now)
            job = prepare_handshake(db, agent, now)
        return {"agent": agent, "state": "approved", "handshake": None}, job
    if path == "/wake/confirm":
        nonce = _Fields(values, required=("nonce",)).text("nonce")
        if not nonce.isprintable():
            raise InvalidInput()
        with store._write() as now:
            state = store_wake.confirm(db, actor, handle, nonce, now)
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


def complete(store: Store, reply: Reply, enqueue: Callable[[HandshakeReservation], bool]) -> dict[str, object]:
    """Report queue acceptance separately from the already committed approval."""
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
