"""Connection-local identity and transport contract for board tools."""

from dataclasses import dataclass, field
import re
import secrets
from threading import RLock
from typing import Protocol

from .client import InvalidResponse
from .errors import IdentityConflict, InvalidInput
from .store_identity import Session, window

OPERATION_KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,48}")


class BoardClient(Protocol):
    """One MCP connection; attach its connection proof on each board request."""

    def request(self, session: Session | None, method: str, path: str, fields: dict[str, object],
                *, op_key: str | None = None) -> dict[str, object]: ...
    def load(self, name: str, handle: str) -> Session: ...
    def save(self, session: Session) -> None: ...


@dataclass(frozen=True)
class Binding:
    """Saved board session and public enrollment metadata."""

    session: Session
    kind: str
    role: str | None
    channels: tuple[str, ...] | None
    team: str | None


@dataclass
class ToolContext:
    """Facts supplied by the transport and the identities enrolled on this connection."""

    client: BoardClient
    cwd: str
    repo: str
    git_dir: str
    host_kind: str | None
    connection_id: str = field(default_factory=lambda: "c-" + secrets.token_hex(6))
    bindings: dict[str, Binding] = field(default_factory=dict, init=False)
    enrollment: RLock = field(default_factory=RLock, init=False)

    map_lock: RLock = field(default_factory=RLock, init=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"c-[0-9a-f]{12}", self.connection_id):
            raise InvalidInput()

    def operation_key(self, args: dict[str, object]) -> str:
        """Create one namespaced key for a write and all transport attempts for that write."""
        if "op_key" in args:
            supplied = args["op_key"]
            if not isinstance(supplied, str) or not OPERATION_KEY_PATTERN.fullmatch(supplied):
                raise InvalidInput()
            key = supplied
        else:
            key = secrets.token_hex(16)
        return f"{self.connection_id}:{key}"

    def resolve(self, name: object) -> Binding:
        """Resolve an explicit public alias without consulting local session files."""
        if not isinstance(name, str) or not name:
            raise InvalidInput()
        with self.map_lock:
            if name not in self.bindings:
                raise IdentityConflict(reason="not_bound_here")
            return self.bindings[name]


def text(fields: dict[str, object], key: str) -> str:
    """Read a nonempty tool argument."""
    value = fields.get(key)
    if not isinstance(value, str) or not value:
        raise InvalidInput()
    return value


def session_from(reply: dict[str, object]) -> Session:
    """Validate the private join response before saving or exposing the public name."""
    name, handle, secret = (reply.get(key) for key in ("name", "handle", "secret"))
    if not isinstance(name, str) or not isinstance(handle, str) or not isinstance(secret, str) or not secret:
        raise InvalidResponse()
    if window(f"{name}@{handle}") != (name, handle):
        raise InvalidResponse()
    return Session(name, handle, secret)
