"""Connection-local identity and transport contract for board tools."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
import os
import re
import secrets
from threading import RLock
from time import monotonic
from typing import Protocol

from . import cli_identity
from .client import Client, InvalidResponse, Unreachable, whole_deadline
from .paths import Paths
from .release import installed_version
from .errors import BoardError, Busy, IdentityConflict, InvalidInput
from .store_identity import Session, window

OPERATION_KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,48}")
_CODEX_THREAD = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class BoardClient(Protocol):
    """One MCP connection; attach its connection proof on each board request."""

    def request(self, session: Session | None, method: str, path: str, fields: dict[str, object],
                *, op_key: str | None = None) -> dict[str, object]: ...
    def load(self, name: str, handle: str) -> Session: ...
    def save(self, session: Session) -> None: ...
    def rebind(self, old: str, new: Session, codex_thread: str | None) -> None: ...


_MCP_JOIN_SECONDS = 30
_MCP_CLOSE_SECONDS = 1
_MCP_TOOL_SECONDS = 20.0
_MCP_TOOL_SECONDS_MIN = 1.0
_MCP_TOOL_SECONDS_MAX = 120.0
_MCP_TOOL_SECONDS_ENV = "BOARD_MCP_TOOL_SECONDS"
_SECONDS_TEXT = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,6})?")
# Monotonic end of the tool call the current worker thread runs; set and reset by call_deadline.
_CALL_DEADLINE: ContextVar[float | None] = ContextVar("mcp_call_deadline", default=None)


def tool_call_seconds(tool: str) -> float:
    """Return one tool call's total budget: join's fixed bound, else the valid override or the default."""
    if tool == "board_join":
        return _MCP_JOIN_SECONDS
    raw = os.environ.get(_MCP_TOOL_SECONDS_ENV, "")
    if _SECONDS_TEXT.fullmatch(raw) and _MCP_TOOL_SECONDS_MIN <= float(raw) <= _MCP_TOOL_SECONDS_MAX:
        return float(raw)
    return _MCP_TOOL_SECONDS


@contextmanager
def call_deadline(deadline: float) -> Iterator[None]:
    """Bound every board request made on this thread inside the block by one monotonic deadline."""
    token = _CALL_DEADLINE.set(deadline)
    try:
        with whole_deadline(deadline):
            yield
    finally:
        _CALL_DEADLINE.reset(token)


def _deadline_why(path: str, fields: dict[str, object]) -> str:
    """Pick the fixed text: a join may have created an agent, a resume may have replaced a session."""
    if path != "/join":
        return "deadline_exceeded"
    return "resume_deadline_exceeded" if "resume" in fields else "join_deadline_exceeded"


def deadline_exceeded(why: str = "deadline_exceeded") -> Busy:
    """The fixed refusal for a tool call that ran out of time; a write, or a join, may still have been applied."""
    return Busy(reason="deadline_exceeded", why=why)


def _past(deadline: float | None) -> bool:
    return deadline is not None and monotonic() >= deadline


@contextmanager
def _within(deadline: float | None, why: str = "deadline_exceeded") -> Iterator[None]:
    """Report a timeout or retry exhaustion that ends past the call deadline as the deadline refusal.

    A board refusal with a reason, and a socket that is refused or absent (the board is down),
    keep their own error whatever time is left.
    """
    try:
        yield
    except (Busy, Unreachable) as error:
        if error.details.get("reason") is not None or error.details.get("socket_refused") or error.details.get("socket_absent"):
            raise
        if _past(deadline):
            raise deadline_exceeded(why) from None
        raise


class StdioClient:
    """One lazily opened board connection shared by the stdio worker threads."""

    def __init__(self, paths: Paths, window_env: Mapping[str, str] | None = None) -> None:
        self._paths = paths
        self._window_env = window_env
        self._proof: str | None = None
        # Read once: a later upgrade replaces the package, not the tools this chat already started.
        self._version = installed_version()
        self._closed = False
        self._lock = RLock()

    def _acquire(self, deadline: float | None) -> bool:
        """Take the connection lock, waiting no later than the call deadline when there is one."""
        if deadline is None:
            return self._lock.acquire()
        return not _past(deadline) and self._lock.acquire(timeout=max(0.0, deadline - monotonic()))

    def _connection(self, *, why: str = "deadline_exceeded") -> str:
        deadline = _CALL_DEADLINE.get()
        if not self._acquire(deadline):
            raise deadline_exceeded(why)
        try:
            if self._closed:
                raise InvalidInput(reason="connection_unknown")
            if self._proof is None:
                with _within(deadline, why):
                    opened = Client(self._paths.socket, tools_version=self._version).open_connection()
                if self._closed:
                    # Close began during the open and could not wait for it: release this one here.
                    self._release(opened)
                    raise InvalidInput(reason="connection_unknown")
                self._proof = opened
            return self._proof
        finally:
            self._lock.release()

    def connection_id(self) -> str:
        return self._connection().partition(".")[0]

    def request(self, session: Session | None, method: str, path: str, fields: dict[str, object],
                *, op_key: str | None = None) -> dict[str, object]:
        """Send a board request; resend it once on a fresh connection within the call deadline.

        The board checks the connection proof before it runs an attempt, so ``connection_unknown``
        means the refused attempt did not run. An earlier transport attempt may have landed and lost
        its reply. The operation key (generated or supplied) survives the reconnect, allowing the
        board to recognise a repeat of that write.
        """
        try:
            return self._send(session, method, path, fields, op_key)
        except InvalidInput as error:
            if error.details.get("reason") != "connection_unknown":
                raise
        return self._send(session, method, path, fields, op_key)

    def _send(self, session: Session | None, method: str, path: str, fields: dict[str, object],
              op_key: str | None) -> dict[str, object]:
        call_end = _CALL_DEADLINE.get()
        # Inside a tool call its one deadline bounds every request; join's call budget is set per tool.
        deadline = call_end if call_end is not None else monotonic() + _MCP_JOIN_SECONDS if path == "/join" else None
        if op_key is not None:
            fields = {**fields, "op_key": op_key}
        why = _deadline_why(path, fields)
        proof = self._connection(why=why)
        client = Client(self._paths.socket, session, connection=proof, tools_version=self._version)
        try:
            with _within(call_end, why):
                return client.request(method, path, deadline=deadline, **fields)
        except InvalidInput as error:
            # Out of time for the lock: keep the proof; the next call's refusal clears it.
            if error.details.get("reason") == "connection_unknown" and self._acquire(call_end):
                try:
                    # A slow refusal must not clear a connection another worker already reopened.
                    if self._proof == proof:
                        self._proof = None
                finally:
                    self._lock.release()
            raise

    def load(self, name: str, handle: str) -> Session:
        return self._paths.read_session(f"{name}@{handle}")

    def save(self, session: Session) -> None:
        self._paths.save_session(session)

    def rebind(self, old: str, new: Session, codex_thread: str | None) -> None:
        """Move the host window's saved entry to a resumed session; a skip is logged with its code.

        ``codex_thread`` is the thread the Codex host reported for this call, since the server
        process has no such marker of its own. OpenCode's chat is known from the start. Other hosts
        put theirs in the environment.
        """
        env = {"CODEX_THREAD_ID": codex_thread} if codex_thread is not None else self._window_env or os.environ
        cli_identity.rebind_window(env, self._paths, old, new)

    def _release(self, proof: str) -> None:
        # The call is refused either way; a row this misses is deleted by the board after an hour idle.
        with suppress(BoardError, OSError):
            Client(self._paths.socket, connection=proof, tools_version=self._version).request(
                "POST", "/connections/close", deadline=monotonic() + _MCP_CLOSE_SECONDS)

    def close(self) -> None:
        """Stop opening connections and attempt once to release the current slot, within one budget.

        Marks the client closed first, so it never waits past the budget for an open in flight:
        that opener sees the mark and releases its own connection. A failed close is not repeated.
        """
        if self._closed:
            return
        self._closed = True
        end = monotonic() + _MCP_CLOSE_SECONDS
        if not self._lock.acquire(timeout=_MCP_CLOSE_SECONDS):
            return
        try:
            proof, self._proof = self._proof, None
        finally:
            self._lock.release()
        if proof is not None:
            Client(self._paths.socket, connection=proof, tools_version=self._version).request("POST", "/connections/close", deadline=end)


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
    # The OpenCode chat this context belongs to, as the host named it, and the one the process inherited.
    opencode_chat: str | None = field(default=None, kw_only=True, repr=False)
    inherited_chat: str | None = field(default=None, kw_only=True, repr=False)
    bindings: dict[str, Binding] = field(default_factory=dict, init=False)
    enrollment: RLock = field(default_factory=RLock, init=False)

    map_lock: RLock = field(default_factory=RLock, init=False)
    _pinned_codex_thread: str | None = field(default=None, init=False, repr=False)
    _operation_namespace: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # A stdio process keeps one context. Its HTTP connection proof can change independently.
        if isinstance(self.connection_id, str):
            if not re.fullmatch(r"c-[0-9a-f]{12}", self.connection_id):
                raise InvalidInput()
            self._operation_namespace = self.connection_id
        else:
            self._operation_namespace = "c-" + secrets.token_hex(6)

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
        return f"{self._operation_namespace}:{key}"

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
