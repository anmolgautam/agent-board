"""Canonical board names, window credentials and transactional identity operations."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
from threading import RLock
from typing import TYPE_CHECKING

from .agent_kinds import KINDS, JoinName, canonical_kind, tool_slug, validate_tool
from .clock import Clock
from .errors import (
    AlreadyExists, Busy, IdentityConflict, InvalidInput, NameTaken, NoSession, NotAllowed, NotFound, SessionReplaced,
)
from . import store_chat_owner, store_roles, store_wake, wrong_folder
from .store_repo import Repository
from .store_wake_binding import owner_chat
from .store_common import _check_sequence, _translate_busy

if TYPE_CHECKING:
    from .store_presence import PresenceActivity, WhoPage

_KINDS = KINDS
# Published with the board tools too, so that a host refuses what the board refuses.
NAME_PATTERN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,30}[A-Za-z0-9])?"
HANDLE_PATTERN = r"[a-z0-9]{1,32}"
_NAME = re.compile(NAME_PATTERN)
_HANDLE = re.compile(HANDLE_PATTERN)
_SECRET = re.compile(r"[0-9a-f]{64}")
# Recovery without a handle refuses an identity seen within two minutes. The durable seen time
# lags live requests by up to the server's 30 s flush interval, so that lag is added on top.
RECOVER_QUIET_SECONDS = 120.0 + 30.0

# True while a terminal connector holds a live lease for this exact (agent, handle) window.
ChannelPin = Callable[[str, str], bool]

_LIVE_CODEX_PINS = """
    SELECT w.thread_uuid FROM wake_targets w
    JOIN sessions s ON s.name=w.agent AND s.handle=w.session_handle
    WHERE w.method='codex_queue' AND s.ended_at IS NULL
      AND ((w.state='approved' AND w.nonce_until>?) OR (w.state='verified' AND w.expires_at>?))
"""

IDENTITY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY NOT NULL CHECK (
        instr(name, char(0)) = 0 AND length(name) BETWEEN 1 AND 32 AND name NOT GLOB '*[^a-z0-9-]*'
        AND name NOT LIKE '-%' AND name NOT LIKE '%-' AND name != 'coordinator'
    ),
    kind TEXT NOT NULL CHECK (kind IN ('owner','claude','codex','cursor','opencode')
        AND (kind = 'owner') = (name = 'owner')),
    channels TEXT NOT NULL,
    joined_by TEXT REFERENCES agents(name),
    owner_hash TEXT CHECK ((name = 'owner') = (owner_hash IS NOT NULL))
)""",
    """CREATE TABLE IF NOT EXISTS sessions (
    name TEXT NOT NULL REFERENCES agents(name) CHECK (name != 'owner'),
    handle TEXT NOT NULL,
    secret_hash TEXT NOT NULL UNIQUE,
    ended_at REAL,
    end_reason TEXT,
    last_seen REAL,
    PRIMARY KEY(name, handle)
)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_live_session ON sessions(name) WHERE ended_at IS NULL""",
)


def ensure_channel(db: sqlite3.Connection, channel: str) -> None:
    """Create a channel and its single leads room within the caller's write transaction."""
    db.execute("INSERT INTO channels(channel) VALUES (?) ON CONFLICT(channel) DO NOTHING", (channel,))
    db.execute("""
        INSERT INTO threads(channel, kind, name)
        SELECT ?, 'room', 'leads' WHERE NOT EXISTS (
            SELECT 1 FROM threads WHERE channel=? AND name='leads'
        )
    """, (channel, channel))


def canonical_name(value: str) -> str:
    """Validate and lowercase a non-owner agent name."""
    if not _NAME.fullmatch(value):
        raise InvalidInput()
    name = value.lower()
    if name in {"owner", "coordinator"}:
        raise NotAllowed()
    return name


def window(value: str) -> tuple[str, str]:
    """Validate a window selector before it is used as a path or database key."""
    name, _, handle = value.partition("@")
    name = canonical_name(name)
    if not _HANDLE.fullmatch(handle):
        raise InvalidInput()
    return name, handle


@dataclass(frozen=True, slots=True)
class Session:
    """A window's public selector and private session secret."""

    name: str
    handle: str
    secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Agent:
    """An identity safe to include in a whoami response."""

    name: str
    kind: str
    channels: tuple[str, ...]
    joined_by: str | None
    handle: str | None = None
    tool_name: str | None = None

    @property
    def model(self) -> tuple[str, str | None]:
        """Identify the reviewer model independently of its agent name."""
        return self.kind, tool_slug(self.tool_name) if self.kind == "other" else None


class IdentityStore(ABC):
    """Identity operations sharing the task store's transaction and connection."""

    _db: sqlite3.Connection
    _lock: RLock
    _clock: Clock
    _channel_pin: ChannelPin | None = None

    @abstractmethod
    def _read(self) -> AbstractContextManager[float]: ...

    @abstractmethod
    def _write(self) -> AbstractContextManager[float]: ...

    @abstractmethod
    def _verify_resume_worktree(self, actor: str, cwd: str | Path | None, now: float) -> None: ...

    def who(
        self, actor: str, channel: str, *, before: str | None = None, limit: int = 50,
        activity: "PresenceActivity | None" = None, include_archived: bool = False,
    ) -> "WhoPage":
        """Read a bounded, member-authorized channel page."""
        from .store_presence import who

        with self._read() as now:
            return who(self._db, actor, channel, before=before, limit=limit, now=now, activity=activity,
                       include_archived=include_archived)

    def who_owner(
        self, channels: Sequence[str], *, per_channel: int = 30, activity: "PresenceActivity | None" = None,
    ) -> dict[str, "WhoPage"]:
        """Read a bounded channel batch for a caller that already authenticated the owner."""
        from .store_presence import who_owner

        with self._read() as now:
            return who_owner(self._db, channels, per_channel=per_channel, now=now, activity=activity)

    def _agent(self, name: str, handle: str | None = None) -> Agent:
        row = self._db.execute("SELECT * FROM agents WHERE name=?", (name,)).fetchone()
        if row is None:
            raise NotFound("Unknown agent")
        tool = row["tool_name"] if row["kind"] == "other" else None
        return Agent(name, row["kind"], tuple(json.loads(row["channels"])), row["joined_by"], handle, tool)

    def bootstrap_owner(self, kind: str = "owner", *, channels: Sequence[str] = ()) -> str:
        """Create the browser owner and return its local startup token once."""
        if kind not in ("owner", "claude", "codex"):
            raise InvalidInput()
        _check_sequence(channels)
        with self._write():
            if self._db.execute("SELECT 1 FROM agents WHERE name='owner'").fetchone():
                raise AlreadyExists()
            token = secrets.token_urlsafe(32)
            self._db.execute(
                "INSERT INTO agents(name,kind,channels,owner_hash) VALUES ('owner','owner',?,?)",
                (json.dumps(list(channels)), hashlib.sha256(token.encode()).hexdigest()),
            )
            return token

    def owner_for_token(self, token: str) -> Agent:
        """Validate the local browser startup credential."""
        with _translate_busy(), self._lock:
            if not token.isascii() or not self._db.execute(
                "SELECT 1 FROM agents WHERE name='owner' AND owner_hash=?",
                (hashlib.sha256(token.encode()).hexdigest(),),
            ).fetchone():
                raise NotAllowed()
            return self._agent("owner")

    def rotate_owner(self, token: str, replacement: str) -> None:
        """Commit a staged terminal credential while the old proof is current."""
        with self._write():
            self.owner_for_token(token)
            self._db.execute(
                "UPDATE agents SET owner_hash=? WHERE name='owner'",
                (hashlib.sha256(replacement.encode("ascii")).hexdigest(),),
            )

    def _issue(self, name: str) -> Session:
        for _ in range(8):
            session = Session(name, secrets.token_hex(6), secrets.token_hex(32))
            digest = hashlib.sha256(bytes.fromhex(session.secret)).hexdigest()
            inserted = self._db.execute(
                "INSERT OR IGNORE INTO sessions(name,handle,secret_hash,last_seen) VALUES (?,?,?,?)",
                (name, session.handle, digest, self._clock.now()),
            )
            if inserted.rowcount:
                return session
        raise Busy()

    def seen_snapshot(self, name: str, handle: str) -> tuple[float, float | None]:
        """Read the observation time and durable seen time for an authenticated window."""
        with _translate_busy(), self._lock:
            row = self._db.execute(
                "SELECT last_seen FROM sessions WHERE name=? AND handle=? AND ended_at IS NULL",
                (name, handle),
            ).fetchone()
            return self._clock.now(), row[0] if row is not None else None

    def touch_seen(self, name: str, handle: str, seen: float) -> bool:
        """Advance the durable seen timestamp only for this still-live window."""
        with self._write():
            updated = self._db.execute(
                """UPDATE sessions SET last_seen=?
                   WHERE name=? AND handle=? AND ended_at IS NULL AND (last_seen IS NULL OR last_seen < ?)""",
                (seen, name, handle, seen),
            )
            return updated.rowcount == 1

    def join(self, name: str | None, kind: str, *, channels: Sequence[str] | None = None,
             parent: Session | None = None, team: str | None = None, repository: Repository | None = None,
             tool: str | None = None, opencode_chat: str | None = None) -> Session:
        """Join one channel, enroll in its team and issue a window atomically."""
        with self._write():
            return self._join_locked(name, kind, channels=channels, parent=parent, team=team, repository=repository, tool=tool,
                                     opencode_chat=opencode_chat)

    def join_named(self, naming: JoinName, name: str | None, kind: str, *, channels: Sequence[str] | None = None,
                   parent: Session | None = None, team: str | None = None, repository: Repository | None = None,
                   tool: str | None = None, codex_thread: str | None = None, opencode_chat: str | None = None) -> Session:
        """Allocate a public agent name and register it in one transaction."""
        kind = canonical_kind(kind)
        with self._write() as now:
            self._match_wake_pin(kind, codex_thread, now)
            chosen = self._allocate_name_locked(naming, name, kind, tool)
            return self._join_locked(chosen, kind, channels=channels, parent=parent, team=team, repository=repository, tool=tool,
                                     opencode_chat=opencode_chat)

    def _allocate_name_locked(self, naming: JoinName, name: str | None, kind: str, tool: str | None) -> str:
        def taken(value: str) -> bool:
            return self._db.execute("SELECT 1 FROM agents WHERE name=?", (value,)).fetchone() is not None

        exists = name is not None and taken(name.lower())
        chosen = naming.base(name, kind, tool, exists=exists)
        if not exists and (name is not None or not taken(chosen)):
            return chosen
        # N occupied names exclude at most N of the first N+1 candidates.
        n = self._db.execute(
            """
            WITH candidates(n) AS (SELECT 2 UNION ALL SELECT 2+row_number() OVER () FROM agents)
            SELECT min(n) FROM candidates WHERE NOT EXISTS (SELECT 1 FROM agents WHERE name = ? || '-' || n)
        """,
            (chosen,),
        ).fetchone()[0]
        return naming.twin(chosen, n)

    def _join_locked(self, name: str | None, kind: str, *, channels: Sequence[str] | None = None,
             parent: Session | None = None, team: str | None = None, repository: Repository | None = None,
             tool: str | None = None, opencode_chat: str | None = None) -> Session:
        if name is not None:
            name = canonical_name(name)
            if name in {"lead", "leads", "team", "system"} or name.startswith("owner"):
                raise NotAllowed()
        kind = canonical_kind(kind)
        validate_tool(kind, tool)
        if channels is not None:
            _check_sequence(channels)
            if len(channels) != 1 or not channels[0]:
                raise InvalidInput("Join one channel per window")
        joined_by = None
        channel = channels[0] if channels is not None else "general"
        if parent is not None:
            joined_by = self.authenticate(parent).name
            memberships = self._db.execute(
                "SELECT channel,team FROM team_members WHERE agent=? AND (? IS NULL OR channel=?) LIMIT 2",
                (joined_by, channel if channels else None, channel),
            ).fetchall()
            if len(memberships) != 1 or (team is not None and team != memberships[0]["team"]):
                raise NotAllowed("Helpers inherit their parent's team and channel")
            channel, team = memberships[0]
        existing = self._db.execute("SELECT git_dir FROM channels WHERE channel=?", (channel,)).fetchone()
        if repository is not None and existing is not None and existing[0] != repository.git_dir:
            raise wrong_folder.refusal(self._db, channel, repository.root, caller=joined_by)
        store_chat_owner.check_new_agent(self._db, kind, opencode_chat, joined_by)
        ensure_channel(self._db, channel)
        if repository is not None and existing is None:
            self._db.execute("UPDATE channels SET git_dir=?,repo=? WHERE channel=?",
                             (repository.git_dir, repository.root, channel))
        if team is None:
            team = kind
            self._db.execute("INSERT INTO teams(channel,name) VALUES (?,?) ON CONFLICT DO NOTHING",
                             (channel, team))
        slot = store_roles.team_slot(self._db, channel, team)
        if name is None:
            # N occupied names can exclude at most N of the first N+1 candidates.
            name = str(self._db.execute("""
                WITH candidates(n) AS (SELECT 1 UNION ALL SELECT 1+row_number() OVER () FROM agents)
                SELECT ? || '-' || min(n) FROM candidates
                WHERE NOT EXISTS (SELECT 1 FROM agents WHERE name = ? || '-' || n)
            """, (kind, kind)).fetchone()[0])
        elif self._db.execute("SELECT 1 FROM agents WHERE name=?", (name,)).fetchone():
            raise NameTaken()
        identity = (name, kind, json.dumps([channel]), joined_by)
        if kind == "other":
            self._db.execute("INSERT INTO agents(name,kind,channels,joined_by,tool_name) VALUES (?,?,?,?,?)", (*identity, tool))
        elif kind == "opencode":
            self._db.execute("INSERT INTO agents(name,kind,channels,joined_by,opencode_chat) VALUES (?,?,?,?,?)", (*identity, opencode_chat))
        else:
            self._db.execute("INSERT INTO agents(name,kind,channels,joined_by) VALUES (?,?,?,?)", identity)
        self._db.execute("INSERT INTO team_members(channel,agent,team) VALUES(?,?,?)", (channel, name, team))
        if slot["holder"] is None:
            self._db.execute("UPDATE teams SET coordinator=?,generation=generation+1 WHERE channel=? AND name=?",
                             (name, channel, team))
            store_roles.handover(self._db, name, channel, team)
        return self._issue(name)

    def authenticate(self, session: Session) -> Agent:
        """Resolve a window only if its selector and private proof agree."""
        name, handle = window(f"{session.name}@{session.handle}")
        if not _SECRET.fullmatch(session.secret):
            raise NoSession()
        digest = hashlib.sha256(bytes.fromhex(session.secret)).hexdigest()
        with _translate_busy(), self._lock:
            row = self._db.execute(
                "SELECT ended_at FROM sessions WHERE name=? AND handle=? AND secret_hash=?",
                (name, handle, digest),
            ).fetchone()
            if row is None:
                raise NoSession()
            if row["ended_at"] is not None:
                raise SessionReplaced()
            return self._agent(name, handle)

    @contextmanager
    def authenticated(self, session: Session) -> Iterator[Agent]:
        """Order a short API operation and a concurrent resume on this server."""
        with self._lock:
            yield self.authenticate(session)

    def configure_channel_pin(self, holds: ChannelPin) -> None:
        """Let a live Claude terminal connector pin its window against resume and recovery.

        Reclaim is not pinned: it rotates and the old wake binding then reads expired. A store
        never given a callback (one opened without the server) skips the guard; with no server
        registry no connector can hold a lease, so nothing is lost.
        """
        with self._lock:
            self._channel_pin = holds

    def wake_pinned(self, name: str, now: float) -> bool:
        """Report, inside the caller's transaction, whether live wake keeps a new chat from resuming this agent."""
        row = self._db.execute(
            "SELECT s.handle,a.kind FROM sessions s JOIN agents a ON a.name=s.name WHERE s.name=? AND s.ended_at IS NULL", (name,),
        ).fetchone()
        if row is None:
            return False
        if row["kind"] == "claude":
            return self._channel_pin is not None and self._channel_pin(name, row["handle"])
        return self._db.execute(
            _LIVE_CODEX_PINS + " AND w.agent=? AND w.session_handle=?", (now, now, name, row["handle"]),
        ).fetchone() is not None

    def _refuse_live_channel(self, agent: Agent, session: Session) -> None:
        # Runs under the store lock that connector registration also takes, so no connector is
        # admitted between this check and the rotation's commit. A lapsed lease no longer pins.
        # The kind is the agent's own record, never the caller's argument.
        if agent.kind == "claude" and self._channel_pin is not None and self._channel_pin(session.name, session.handle):
            raise IdentityConflict(reason="pinned")

    def resume(self, session: Session, kind: str, *, cwd: str | Path | None = None, opencode_chat: str | None = None) -> Session:
        """Replace a live window without changing its agent or claims."""
        window(f"{session.name}@{session.handle}")
        with self._write() as now:
            return self._replace_session(session, kind, now, cwd, opencode_chat)

    def resume_join(
        self, session: Session, kind: str, *, cwd: str | Path, codex_thread: str | None,
        opencode_chat: str | None = None, recover: bool = False, observed: float | None = None,
    ) -> Session:
        """Return the live session to the chat that its wake names, or resume an ordinary authenticated join."""
        store_chat_owner.check_form(kind, opencode_chat)
        with self._write() as now:
            agent = self.authenticate(session)
            if agent.kind == kind:
                store_chat_owner.require(self._db, agent.name, kind, opencode_chat)
            if agent.kind == kind and self._match_wake_pin(kind, codex_thread, now, session):
                self._verify_resume_worktree(agent.name, cwd, now)
                return session
            if agent.kind == kind:
                # Before activity, a live connector is the clearer refusal; a mismatched kind never learns of it.
                self._refuse_live_channel(agent, session)
                if opencode_chat is not None and owner_chat(self._db, agent.name, session.handle, now) == opencode_chat:
                    # A new session would end the wake of the very chat that comes back.
                    self._verify_resume_worktree(agent.name, cwd, now)
                    return session
            if recover:
                self._require_quiet_window(agent, session, now, observed)
            if agent.kind != kind:
                raise InvalidInput()
            return self._rotate_session(session, kind, now, cwd)

    def _match_wake_pin(self, kind: str, codex_thread: str | None, now: float, session: Session | None = None) -> bool:
        if codex_thread is not None and (kind != "codex" or not store_wake._UUID.fullmatch(codex_thread)):
            raise InvalidInput()
        if kind != "codex":
            return False
        if session is not None:
            pin = self._db.execute(
                _LIVE_CODEX_PINS + " AND w.agent=? AND w.session_handle=?", (now, now, session.name, session.handle),
            ).fetchone()
            if pin is not None:
                if codex_thread is None or pin["thread_uuid"] != codex_thread:
                    raise IdentityConflict(reason="pinned")
                return True
        if codex_thread is not None and self._db.execute(
            _LIVE_CODEX_PINS + " AND w.thread_uuid=?", (now, now, codex_thread),
        ).fetchone() is not None:
            raise IdentityConflict(reason="pinned")
        return False

    def recover(
        self, session: Session, kind: str, *, cwd: str | Path | None = None, observed: float | None = None,
        opencode_chat: str | None = None,
    ) -> Session:
        """Replace a window found by its host key rather than a handle the agent named.

        On top of ``resume``, it refuses a helper identity (``helper``) and an identity seen within
        ``RECOVER_QUIET_SECONDS`` (``active_elsewhere``), using the newer of the durable seen time and
        ``observed``, a seen time the caller holds in memory. An unknown or future seen time refuses.
        """
        window(f"{session.name}@{session.handle}")
        with self._write() as now:
            agent = self.authenticate(session)
            self._require_quiet_window(agent, session, now, observed)
            return self._replace_session(session, kind, now, cwd, opencode_chat)

    def _require_quiet_window(self, agent: Agent, session: Session, now: float, observed: float | None) -> None:
        if agent.joined_by is not None:
            raise NotAllowed(reason="helper")
        row = self._db.execute(
            "SELECT last_seen FROM sessions WHERE name=? AND handle=? AND ended_at IS NULL",
            (agent.name, session.handle),
        ).fetchone()
        seen = row[0] if row is not None else None
        if seen is not None and observed is not None and not observed <= seen:
            seen = observed
        if seen is None or not now - seen >= RECOVER_QUIET_SECONDS:  # NaN and future times refuse too.
            raise IdentityConflict(reason="active_elsewhere")

    def _replace_session(
        self, session: Session, kind: str, now: float, cwd: str | Path | None, opencode_chat: str | None,
    ) -> Session:
        agent = self.authenticate(session)
        if agent.kind != kind:
            raise InvalidInput()
        store_chat_owner.require(self._db, agent.name, kind, opencode_chat)
        return self._rotate_session(session, kind, now, cwd)

    def _rotate_session(self, session: Session, kind: str, now: float, cwd: str | Path | None) -> Session:
        self._verify_resume_worktree(session.name, cwd, now)
        self._db.execute("UPDATE sessions SET ended_at=?, end_reason='replaced' WHERE name=? AND handle=?",
                         (now, session.name, session.handle))
        # The wake binding names the ended handle, so it must read expired, whichever host it wakes.
        store_wake.invalidate_session(self._db, session.name, now)
        return self._issue(session.name)
