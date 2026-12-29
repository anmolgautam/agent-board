"""Local board credentials and session claim paths."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from errno import EROFS
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import sleep

from .errors import BoardError, BoardRunning, Busy, InvalidInput, NoSession, SandboxDenied, SocketPathTooLong
from .store_common import MAX_PAGE_SIZE
from .store_identity import Session, canonical_name, window

_TASK = re.compile(r"T[1-9][0-9]{0,18}")
_CLAIM = re.compile(r"c-[1-9][0-9]{0,18}")
_MAX_LOCAL_BYTES = 32 * 1024


class LocalFiles(BoardError):
    """The board could not access or validate a local runtime file."""

    code = "local_files"


class OwnerFilePermissions(LocalFiles):
    """The terminal credential file must be private to the owner."""

    code = "owner_file_permissions"


@dataclass(frozen=True, slots=True)
class SavedClaim:
    """The claim id and worktree remembered by this CLI session."""

    claim_id: str
    worktree: str


def _name(value: str, pattern: re.Pattern[str]) -> str:
    if not pattern.fullmatch(value):
        raise InvalidInput()
    return value


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise LocalFiles()
    path.chmod(0o700)


def _write_private(path: Path, text: str) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".board-", delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_private(path: Path, *, owner_only: bool = False) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise LocalFiles()
        if owner_only and mode & 0o077:
            raise OwnerFilePermissions()
        value = stream.read(_MAX_LOCAL_BYTES + 1)
    if len(value) > _MAX_LOCAL_BYTES:
        raise LocalFiles()
    return value


@contextmanager
def _session_access() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        if isinstance(error, PermissionError) or error.errno == EROFS:
            raise SandboxDenied() from None
        raise


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        for delay in (0.05, 0.1, None):
            try:
                flock(fd, LOCK_EX | LOCK_NB)
                break
            except BlockingIOError:
                if delay is None:
                    raise Busy() from None
                sleep(delay)
        yield
    finally:
        os.close(fd)


@contextmanager
def _exclusive(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            flock(fd, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            raise BoardRunning() from None
        yield
    finally:
        os.close(fd)


class Paths:
    """Locate board home and CLI state using their environment overrides.

    ``env`` stands in for the environment of the process, to learn where another program would find its board.
    """

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        env = os.environ if env is None else env
        # An empty HOME is the root folder, as it is for Path.home().
        home = Path(env["HOME"] or "/") if "HOME" in env else Path.home()
        self.home = Path(env.get("BOARD_HOME", home / ".agent-board"))
        self.db = self.home / "board.db"
        self.codex_path_file = self.home / "codex-path"
        self.opencode_path_file = self.home / "opencode-path"
        self._answers = self.home / "init-answers.json"
        self.state = Path(env.get("BOARD_STATE", home / ".local/state/agent-board"))
        self.claims = self.state / "claims"
        self.sessions = self.state / "sessions"
        self.socket = self.state / "board.sock"
        self.pidfile = self.state / "board.pid"
        self.logfile = self.state / "board.log"

    def same_places(self, other: "Paths") -> bool:
        """Whether both lead to the same files, compared place by place so that a new one counts by itself.

        Each program reads a relative path from its own folder, so such a path counts only when it is written the same.
        """
        places = [(value, vars(other)[name]) for name, value in vars(self).items()]
        return all(mine == there or (
            isinstance(mine, Path) and isinstance(there, Path) and mine.is_absolute() and there.is_absolute()
            and os.path.realpath(mine) == os.path.realpath(there)
        ) for mine, there in places)

    def served_before(self) -> bool:
        """Say whether a board service ever owned this state folder. Its lock file stays after it stops."""
        return (self.state / ".socket.lock").exists()

    @contextmanager
    def server_lock(self, db: Path) -> Iterator[None]:
        """Hold exclusive ownership of both the database and the socket namespace."""
        if len(os.fsencode(self.socket.absolute())) >= 104:
            raise SocketPathTooLong()
        _private_directory(self.state)
        with _exclusive(Path(str(db.resolve()) + ".lock")), _exclusive(self.state / ".socket.lock"):
            yield

    @contextmanager
    def detached_pid(self) -> Iterator[None]:
        """Write and clear the PID while the server owns its listener locks."""
        _write_private(self.pidfile, f"{os.getpid()}\n")
        try:
            yield
        finally:
            self.pidfile.unlink(missing_ok=True)

    @contextmanager
    def detached_log(self) -> Iterator[int]:
        """Open the private append-only destination for detached server output."""
        _private_directory(self.state)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.logfile, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise LocalFiles()
            os.fchmod(fd, 0o600)
            yield fd
        finally:
            os.close(fd)

    def prepare_home(self) -> None:
        """Create the private directory for the local database."""
        _private_directory(self.home)

    @contextmanager
    def _owner_files(self, *, write: bool = False) -> Iterator[Path]:
        directory = self.home / "tokens"
        try:
            _private_directory(directory)
            yield directory
            if write:
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except (OSError, UnicodeError):
            raise LocalFiles() from None

    def owner_token(self) -> str | None:
        """Read the private startup credential for owner terminal access."""
        if not (self.home / "tokens").exists():
            return None
        with self._owner_files() as directory:
            value = _read_private(directory / "owner", owner_only=True)
        return value.strip() if value is not None else None

    def save_owner_token(self, token: str) -> None:
        """Persist the private owner terminal credential."""
        with self._owner_files(write=True) as directory:
            _write_private(directory / "owner", token + "\n")

    def owner_cookies(self) -> str | None:
        """Read the private, bounded record of browser cookie digests."""
        if not (self.home / "tokens").exists():
            return None
        with self._owner_files() as directory:
            return _read_private(directory / "owner-cookies")

    def save_owner_cookies(self, record: str) -> None:
        """Publish the browser cookie digest record atomically."""
        with self._owner_files(write=True) as directory:
            _write_private(directory / "owner-cookies", record)

    def pending_owner(self) -> str | None:
        """Read a staged owner credential during rotation recovery."""
        if not (self.home / "tokens").exists():
            return None
        with self._owner_files() as directory:
            value = _read_private(directory / "owner-pending", owner_only=True)
        return value.strip() if value is not None else None

    def stage_owner(self, token: str) -> None:
        """Persist a replacement before its digest is committed to the store."""
        with self._owner_files(write=True) as directory:
            _write_private(directory / "owner-pending", token + "\n")

    def publish_pending_owner(self) -> None:
        """Publish a staged credential whose digest the store accepted."""
        with self._owner_files(write=True) as directory:
            (directory / "owner-pending").replace(directory / "owner")

    def discard_pending_owner(self) -> None:
        """Remove a staged credential after verifying the prior one is current."""
        with self._owner_files(write=True) as directory:
            (directory / "owner-pending").unlink(missing_ok=True)

    def declined(self) -> frozenset[str]:
        """Read what the owner said no to in ``board init``. A missing or damaged record means that nobody asked."""
        try:
            names = json.loads(_read_private(self._answers) or "null")["no"]
        except (LocalFiles, OSError, ValueError, TypeError, KeyError, RecursionError):
            return frozenset()
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            return frozenset()
        return frozenset(names)

    def save_declined(self, names: frozenset[str]) -> None:
        """Keep the owner's answers in a private file, or remove it when there is no ``no`` left."""
        if names:
            self.prepare_home()
            _write_private(self._answers, json.dumps({"no": sorted(names)}) + "\n")
        else:
            self._answers.unlink(missing_ok=True)

    def prepare_sessions(self) -> None:
        """Prepare private state before requesting a new credential."""
        with _session_access():
            _private_directory(self.state)
            _private_directory(self.sessions)

    def read_session(self, selector: str) -> Session:
        """Load the selected window's private credential."""
        name, handle = window(selector)
        with _session_access():
            if self.state.is_symlink() or self.sessions.is_symlink():
                raise LocalFiles()
            secret = _read_private(self.sessions / f"{name}@{handle}")
        if secret is None or not re.fullmatch(r"[0-9a-f]{64}\n?", secret):
            raise NoSession()
        return Session(name, handle, secret.strip())

    def save_session(self, session: Session) -> None:
        """Atomically persist the issued credential under its window selector."""
        name, handle = window(f"{session.name}@{session.handle}")
        self.prepare_sessions()
        with _session_access():
            _write_private(self.sessions / f"{name}@{handle}", session.secret + "\n")

    def read_claim(self, agent: str, task: str) -> SavedClaim | None:
        """Read the current session metadata for an agent and task."""
        path = self.claims / canonical_name(agent) / f"{_name(task, _TASK)}.json"
        try:
            saved = _read_private(path)
            if saved is None:
                return None
            data: object = json.loads(saved)
        except (ValueError, RecursionError):
            raise LocalFiles() from None
        if not isinstance(data, dict) or data.keys() != {"claim_id", "worktree"}:
            raise LocalFiles()
        claim_id, worktree = data["claim_id"], data["worktree"]
        if not isinstance(claim_id, str) or not _CLAIM.fullmatch(claim_id) or not isinstance(worktree, str):
            raise LocalFiles()
        return SavedClaim(claim_id, worktree)

    def save_claim(
        self, agent: str, task: str, claim: SavedClaim, *, is_live: Callable[[], bool],
    ) -> None:
        """Persist a claim, verifying it with the board when it conflicts with saved metadata."""
        directory = self.claims / canonical_name(agent)
        filename = f"{_name(task, _TASK)}.json"
        _name(claim.claim_id, _CLAIM)
        _private_directory(self.state)
        _private_directory(self.claims)
        _private_directory(directory)
        with _locked(directory / ".claims.lock"):
            previous = self.read_claim(agent, task)
            # A replay may be stale, and a different database may reuse smaller IDs.
            if previous is not None and previous != claim and not is_live():
                return
            _write_private(directory / filename, json.dumps(asdict(claim)) + "\n")

    def delete_claim(self, agent: str, task: str, claim_id: str) -> None:
        """Remove metadata only if it still belongs to the ended claim."""
        directory = self.claims / canonical_name(agent)
        filename = f"{_name(task, _TASK)}.json"
        if not directory.is_dir():
            return
        with _locked(directory / ".claims.lock"):
            saved = self.read_claim(agent, task)
            if saved is not None and saved.claim_id == claim_id:
                (directory / filename).unlink(missing_ok=True)

    def saved_tasks(self, agent: str) -> Iterator[str]:
        """Iterate over the task ids with local session metadata for the agent."""
        directory = self.claims / canonical_name(agent)
        try:
            count = 0
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.endswith(".json") and _TASK.fullmatch(task := entry.name[:-5]):
                        if count == MAX_PAGE_SIZE:
                            return
                        count += 1
                        yield task
        except FileNotFoundError:
            return
