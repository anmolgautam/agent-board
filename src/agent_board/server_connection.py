"""Server-issued MCP connections: provenance only, never authority.

``board mcp`` opens one connection per process (``POST /connections``) and sends
``X-Board-Connection: id.secret`` on every request. The board records ``via='mcp'`` and the
connection id on events that request writes. The proof never authorizes anything: the
bearer session still decides who acts. Requests without the header record ``via='cli'``.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from email.message import Message
import hashlib
from hmac import compare_digest
import re
import secrets
from urllib.parse import parse_qs

from .errors import BoardError, Busy, InvalidInput
from .store import Store
from .store_records import Provenance, bind_provenance, reset_provenance

CONNECTION_HEADER = "X-Board-Connection"
IDLE_SECONDS = 30 * 60
# A row idle this long is dead: its proof is refused and the next open deletes it. This bounds a
# row left by a killed client or an open whose reply was lost, which the client cannot close.
PRUNE_SECONDS = 3600
TOUCH_SECONDS = 60
# Last use is persisted at most once a minute, so a connection expires 30 to 31 minutes after
# its last request: never early, at most one touch interval late.
EXPIRY_SECONDS = IDLE_SECONDS + TOUCH_SECONDS
MAX_LIVE = 256
MAX_ROWS = 4096
_PROOF = re.compile(r"(c-[0-9a-f]{12})\.([0-9a-f]{64})")

# Reasons and detail fields these refusals put in the public body. The shared allow-list
# lives in errors.py (task A); until it lists them, ``public_refusal`` adds them here.
_REASONS: dict[str, frozenset[str]] = {
    "invalid_input": frozenset({"connection_unknown", "op_key_reused", "op_key_with_attachments"}),
    "busy": frozenset({"limit_reached"}),
    "identity_conflict": frozenset({"join_reply_lost"}),
    "session_replaced": frozenset({"rotated"}),
}
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_HANDLE = re.compile(r"[a-z0-9]{1,32}")


def parse_query(raw: str) -> dict[str, str]:
    """Decode a bounded query string and reject repeated or malformed fields."""
    try:
        values = parse_qs(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=8,
                          errors="strict")
    except ValueError as error:
        raise InvalidInput() from error
    if any(len(items) != 1 for items in values.values()):
        raise InvalidInput()
    return {key: items[0] for key, items in values.items()}


def limit_reached() -> Busy:
    """Return the refusal for a full connection or operation-key table."""
    return Busy(reason="limit_reached")


def _unknown() -> InvalidInput:
    return InvalidInput(reason="connection_unknown")


def _hash(secret: str) -> str:
    return hashlib.sha256(bytes.fromhex(secret)).hexdigest()


def _live(store: Store, now: float) -> int:
    return int(store._db.execute("SELECT count(*) FROM connections WHERE last_used > ?", (now - EXPIRY_SECONDS,)).fetchone()[0])


def open_connection(store: Store) -> dict[str, str]:
    """Issue a connection id and secret, storing only the secret's hash."""
    with store._write() as now:
        store._db.execute("DELETE FROM connections WHERE last_used <= ?", (now - PRUNE_SECONDS,))
        if _live(store, now) >= MAX_LIVE:
            raise limit_reached()
        # Only idle rows can be over the bound here; drop the oldest to keep the table bounded.
        store._db.execute(
            """DELETE FROM connections WHERE id IN (
                   SELECT id FROM connections WHERE last_used <= ? ORDER BY last_used, id
                   LIMIT max(0, (SELECT count(*) FROM connections) - ? + 1))""",
            (now - EXPIRY_SECONDS, MAX_ROWS),
        )
        for _ in range(8):
            issued = {"id": "c-" + secrets.token_hex(6), "secret": secrets.token_hex(32)}
            inserted = store._db.execute(
                "INSERT OR IGNORE INTO connections(id,secret_hash,opened_at,last_used) VALUES (?,?,?,?)",
                (issued["id"], _hash(issued["secret"]), now, now),
            )
            if inserted.rowcount:
                return issued
        raise Busy()


def _parse(raw: str) -> tuple[str, str]:
    match = _PROOF.fullmatch(raw)
    if match is None:
        raise _unknown()
    return match[1], match[2]


def _known(store: Store, connection: str, secret: str, now: float) -> float:
    row = store._db.execute("SELECT secret_hash,last_used FROM connections WHERE id=?", (connection,)).fetchone()
    if row is None or row["last_used"] <= now - PRUNE_SECONDS or not compare_digest(row["secret_hash"], _hash(secret)):
        raise _unknown()
    return float(row["last_used"])


def verify(store: Store, raw: str, *, refresh: bool = True) -> str:
    """Check a connection proof and optionally renew its activity."""
    connection, secret = _parse(raw)
    # Most requests only read. The write lock is taken at most once a minute per connection.
    with store._read() as now:
        last_used = _known(store, connection, secret, now)
        if now - last_used < TOUCH_SECONDS:
            return connection
        if not refresh:
            if last_used <= now - EXPIRY_SECONDS and _live(store, now) >= MAX_LIVE:
                raise limit_reached()
            return connection
    with store._write() as now:
        last_used = _known(store, connection, secret, now)
        if last_used <= now - EXPIRY_SECONDS and _live(store, now) >= MAX_LIVE:
            raise limit_reached()
        if now - last_used >= TOUCH_SECONDS:
            store._db.execute("UPDATE connections SET last_used=? WHERE id=?", (now, connection))
    return connection


def close(store: Store, raw: str) -> None:
    """Check the proof and delete the connection in one transaction, never reviving it first."""
    connection, secret = _parse(raw)
    with store._write() as now:
        _known(store, connection, secret, now)
        store._db.execute("DELETE FROM connections WHERE id=?", (connection,))


def proof(headers: Message) -> str | None:
    """Return the single connection header value, if any."""
    values = headers.get_all(CONNECTION_HEADER, [])
    if len(values) > 1:
        raise _unknown()
    return values[0] if values else None


@contextmanager
def request_scope(store: Store, headers: Message, path: str, *, refresh: bool = True) -> Iterator[None]:
    """Bind the request's transport for event writes and always reset it afterwards."""
    raw = proof(headers)
    if path in {"/connections", "/connections/close"} or raw is None:
        value = Provenance("cli", None)
    else:
        value = Provenance("mcp", verify(store, raw, refresh=refresh))
    token = bind_provenance(value)
    try:
        yield
    finally:
        reset_provenance(token)


def public_refusal(error: BoardError, details: dict[str, object]) -> None:
    """Add this feature's fixed reasons and its name and handle fields to a refusal body."""
    reason = error.details.get("reason")
    if not isinstance(reason, str) or reason not in _REASONS.get(error.code, ()):
        return
    details.setdefault("reason", reason)
    name, handle = error.details.get("name"), error.details.get("handle")
    if isinstance(name, str) and _NAME.fullmatch(name):
        details.setdefault("name", name)
    if reason == "rotated" and isinstance(handle, str) and _HANDLE.fullmatch(handle):
        details.setdefault("handle", handle)
