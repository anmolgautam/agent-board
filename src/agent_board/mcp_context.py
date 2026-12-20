"""Connection-local identity and transport contract for board tools."""

from collections.abc import Callable
from dataclasses import dataclass, field
import re
import secrets
from threading import RLock
from time import monotonic
from typing import Protocol

from .client import Client, InvalidResponse
from .paths import Paths
from .errors import IdentityConflict, InvalidInput
from .store_identity import Session, window

OPERATION_KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,48}")
_CODEX_THREAD = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class BoardClient(Protocol):
    """One MCP connection; attach its connection proof on each board request."""

    def request(self, session: Session | None, method: str, path: str, fields: dict[str, object],
                *, op_key: str | None = None) -> dict[str, object]: ...
    def load(self, name: str, handle: str) -> Session: ...
    def save(self, session: Session) -> None: ...


_MCP_JOIN_SECONDS = 30
_MCP_CLOSE_SECONDS = 1


class StdioClient:
    """One lazily opened board connection shared by the stdio worker threads."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._proof: str | None = None
        self._closed = False
        self._lock = RLock()

    def _connection(self, *, expected_id: str | None = None) -> str:
        with self._lock:
            if self._closed or (expected_id is not None and (self._proof is None or self._proof.partition(".")[0] != expected_id)):
                raise InvalidInput(reason="connection_unknown")
            if self._proof is None:
                self._proof = Client(self._paths.socket).open_connection()
            return self._proof

    def connection_id(self) -> str:
        return self._connection().partition(".")[0]

    def request(self, session: Session | None, method: str, path: str, fields: dict[str, object],
                *, op_key: str | None = None) -> dict[str, object]:
        deadline = monotonic() + _MCP_JOIN_SECONDS if path == "/join" else None
        expected_id = None
        if op_key is not None:
            fields = {**fields, "op_key": op_key}
            prefix, separator, _ = op_key.partition(":")
            if separator:
                expected_id = prefix
        proof = self._connection(expected_id=expected_id)
        client = Client(self._paths.socket, session, connection=proof)
        try:
            return client.request(method, path, deadline=deadline, **fields)
        except InvalidInput as error:
            if error.details.get("reason") == "connection_unknown":
                with self._lock:
                    # A slow refusal must not clear a connection another worker already reopened.
                    if self._proof == proof:
                        self._proof = None
            raise

    def load(self, name: str, handle: str) -> Session:
        return self._paths.read_session(f"{name}@{handle}")

    def save(self, session: Session) -> None:
        self._paths.save_session(session)

    def close(self) -> None:
        """Stop opening connections and attempt to release the current slot once."""
        with self._lock:
            proof, self._proof = self._proof, None
            self._closed = True
        if proof is not None:
            Client(self._paths.socket, connection=proof).request("POST", "/connections/close", deadline=monotonic() + _MCP_CLOSE_SECONDS)


@dataclass(frozen=True)
class Binding:
    """Saved board session and public enrollment metadata."""

    session: Session
    kind: str
    role: str | None
    channels: tuple[str, ...] | None
    team: str | None


@dataclass(frozen=True)
class CodexToolCall:
    """Host identity and diagnostic mode evidence captured for one stdio tool call."""

    thread: str = field(repr=False)
    unsafe_mode: bool = False
    mode_reported: bool = False


@dataclass
class ToolContext:
    """Facts supplied by the transport and the identities enrolled on this connection."""

    client: BoardClient
    cwd: str
    repo: str
    git_dir: str
    host_kind: str | None
    connection_id: str | Callable[[], str] = field(default_factory=lambda: "c-" + secrets.token_hex(6))
    trusted_codex_transport: bool = field(default=False, kw_only=True)
    bindings: dict[str, Binding] = field(default_factory=dict, init=False)
    enrollment: RLock = field(default_factory=RLock, init=False)

    map_lock: RLock = field(default_factory=RLock, init=False)
    _pinned_codex_thread: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.connection_id, str) and not re.fullmatch(r"c-[0-9a-f]{12}", self.connection_id):
            raise InvalidInput()

    def pin_codex_call(self, metadata: object) -> CodexToolCall:
        """Pin the first agreeing host thread without using tool arguments or Board state."""
        if not self.trusted_codex_transport or self.host_kind != "codex" or not isinstance(metadata, dict):
            raise IdentityConflict()
        thread = metadata.get("threadId")
        turn = metadata.get("x-codex-turn-metadata")
        if (not isinstance(thread, str) or not _CODEX_THREAD.fullmatch(thread)
                or not isinstance(turn, dict) or turn.get("thread_id") != thread):
            raise IdentityConflict()
        with self.map_lock:
            if self._pinned_codex_thread is None:
                self._pinned_codex_thread = thread
            elif self._pinned_codex_thread != thread:
                raise IdentityConflict()
        backend = turn.get("sandbox")
        mode = turn.get("sandbox_mode")
        return CodexToolCall(
            thread,
            unsafe_mode=backend == "none" or mode == "danger-full-access",
            mode_reported=isinstance(backend, str) and backend not in ("", "unknown")
            and mode in ("read-only", "workspace-write", "danger-full-access", "external-sandbox"),
        )

    def operation_key(self, args: dict[str, object]) -> str:
        """Create one namespaced key for a write and all transport attempts for that write."""
        if "op_key" in args:
            supplied = args["op_key"]
            if not isinstance(supplied, str) or not OPERATION_KEY_PATTERN.fullmatch(supplied):
                raise InvalidInput()
            key = supplied
        else:
            key = secrets.token_hex(16)
        prefix = self.connection_id() if callable(self.connection_id) else self.connection_id
        return f"{prefix}:{key}"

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
