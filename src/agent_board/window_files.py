"""Local window selection metadata. The caller validates live membership before binding."""

from collections.abc import Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, LOCK_NB, flock
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import monotonic, sleep

from .errors import Busy, IdentityConflict, InvalidInput, NotAllowed
from .paths import LocalFiles, Paths, _private_directory
from .store_identity import canonical_name, window

_KEY = re.compile(r"[0-9a-f]{32}")
_BOARD = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_MAX_BYTES = 66  # 32-character name, separator, 32-character handle, newline
_SCAN_LIMIT = 256
_VISIT_LIMIT = 4096
_LOCK_SECONDS = 5.0


def _match(value: str, rule: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not rule.fullmatch(value):
        raise InvalidInput()
    return value


def _selector(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidInput()
    try:
        name, handle = window(value)
    except NotAllowed:
        raise InvalidInput() from None
    if value != f"{name}@{handle}":
        raise InvalidInput()
    return value


def _directory(paths: Paths, key: str) -> Path:
    return paths.state / "windows" / _match(key, _KEY)


def _reverse(paths: Paths, selector: str) -> Path:
    return paths.sessions / f"{_selector(selector)}.window"


def _marker(paths: Paths, selector: str) -> Path:
    return paths.sessions / f"{_selector(selector)}.handoff"


def _intent(paths: Paths, selector: str) -> Path:
    return paths.sessions / f"{_selector(selector)}.intent"


@contextmanager
def _io() -> Iterator[None]:
    try:
        yield
    except OSError:
        raise LocalFiles() from None


def _exists(paths: Paths, directory: Path) -> bool:
    current = paths.state
    for part in ("", *directory.relative_to(current).parts):
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(mode) or mode & 0o077:
            raise LocalFiles()
    return True


def _read(paths: Paths, path: Path) -> str | None:
    if not _exists(paths, path.parent):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise LocalFiles()
        data = os.read(fd, _MAX_BYTES + 1)
    finally:
        os.close(fd)
    if not 2 <= len(data) <= _MAX_BYTES or not data.endswith(b"\n") or not data.isascii():
        raise IdentityConflict()
    return data[:-1].decode("ascii")


@contextmanager
def _staged(path: Path, value: str) -> Iterator[Path]:
    """Write a private, synced temporary file beside ``path``; it is always removed afterwards."""
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".board-", delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write((value + "\n").encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _publish(path: Path, value: str) -> bool:
    with _staged(path, value) as temporary:
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
        return True


def _replace(path: Path, value: str) -> None:
    """Atomically swap a file's contents; only callers holding the directory lock may use it."""
    with _staged(path, value) as temporary:
        os.replace(temporary, path)


@contextmanager
def _lock(paths: Paths, directory: Path) -> Iterator[None]:
    for part in (paths.state, paths.sessions, directory.parent, directory):
        _private_directory(part)
    with _lock_file(directory / ".lock", create=True):
        yield


@contextmanager
def _lock_file(path: Path, *, create: bool = False) -> Iterator[None]:
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise LocalFiles()
        if create:
            os.fchmod(fd, 0o600)
        deadline = monotonic() + _LOCK_SECONDS
        while True:
            try:
                flock(fd, LOCK_EX | LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise Busy() from None
                sleep(min(0.02, remaining))
        yield
    finally:
        os.close(fd)


def owner_key(paths: Paths, selector: str) -> str | None:
    """Return the owning key, or None for a selector without a reverse entry."""
    with _io():
        value = _read(paths, _reverse(paths, selector))
        if value is not None and not _KEY.fullmatch(value):
            raise IdentityConflict()
        return value


def _read_selector(paths: Paths, target: Path) -> str | None:
    value = _read(paths, target)
    if value is None:
        return None
    try:
        return _selector(value)
    except InvalidInput:
        raise IdentityConflict() from None


def board_entry_owner(paths: Paths, key: str, board: str) -> str | None:
    """Read the reverse owner of one board entry, raising on malformed metadata."""
    target = _directory(paths, key) / _match(board, _BOARD)
    with _io():
        selector = _read_selector(paths, target)
        if selector is None:
            return None
        owner = owner_key(paths, selector)
        if owner is None:
            raise IdentityConflict()
        return owner


def selected_for(paths: Paths, key: str, board: str) -> str | None:
    """Return a complete primary selection only after publication has finished."""
    target = _directory(paths, key) / _match(board, _BOARD)
    with _io():
        selector = _read_selector(paths, target)
        if selector is None:
            return None
        if owner_key(paths, selector) != key:
            raise IdentityConflict()
        intent = _read(paths, _intent(paths, selector))
        if intent not in (f"primary {board}", f"handoff {board}"):
            raise IdentityConflict()
        invitation = _read(paths, _marker(paths, selector))
        if invitation is not None and (invitation != board or intent != f"handoff {board}"):
            raise IdentityConflict()
        return selector


def _entries(paths: Paths, key: str, directory: Path) -> Iterator[tuple[str, str]]:
    """Yield each complete board entry of a window; any malformed or excess entry refuses."""
    if not _exists(paths, directory):
        return
    scanned = 0
    with os.scandir(directory) as entries:
        for number, entry in enumerate(entries):
            if number >= _VISIT_LIMIT:
                raise IdentityConflict()
            board = entry.name
            if board == ".lock" or board.startswith(".board-"):
                continue
            scanned += 1
            if scanned > _SCAN_LIMIT:
                raise IdentityConflict()
            selector = selected_for(paths, key, board) if _BOARD.fullmatch(board) else None
            if selector is None:
                raise IdentityConflict()
            yield board, selector


def boards_for(paths: Paths, key: str) -> tuple[str, ...]:
    """Return up to two complete board entries to distinguish unique and ambiguous selection."""
    directory = _directory(paths, key)
    boards: list[str] = []
    with _io():
        for board, _ in _entries(paths, key, directory):
            boards.append(board)
            if len(boards) == 2:
                break
    return tuple(sorted(boards))


def selector_for_name(paths: Paths, key: str, name: str) -> str | None:
    """Return this window's one primary entry for ``name``, or None when it has none.

    Every entry of the window is validated, so any malformed one refuses. Two entries for the
    name refuse with ``many_bindings`` and an adopted helper's entry with ``helper``.
    """
    directory = _directory(paths, key)
    wanted = canonical_name(name)
    with _io():
        found = [(board, selector) for board, selector in _entries(paths, key, directory)
                 if window(selector)[0] == wanted]
        if len(found) > 1:
            raise IdentityConflict(reason="many_bindings")
        if not found:
            return None
        board, selector = found[0]
        if _read(paths, _intent(paths, selector)) != f"primary {board}":
            raise NotAllowed(reason="helper")
        return selector


def _owned(paths: Paths, key: str, selector: str) -> bool:
    owner = owner_key(paths, selector)
    if owner is not None and owner != key:
        raise IdentityConflict(reason="other_window")
    return owner == key


def _claim(paths: Paths, key: str, selector: str) -> None:
    if not _owned(paths, key, selector):
        if not _publish(_reverse(paths, selector), key) and not _owned(paths, key, selector):
            raise IdentityConflict()


def _ensure_intent(paths: Paths, selector: str, value: str, *, create: bool) -> None:
    path = _intent(paths, selector)
    current = _read(paths, path)
    if current is None and create:
        if _publish(path, value):
            return
        current = _read(paths, path)
    if current != value:
        raise IdentityConflict()


def _bind(paths: Paths, key: str, board: str, selector: str, *, adopting: bool) -> None:
    directory = _directory(paths, key)
    target = directory / _match(board, _BOARD)
    marker = _marker(paths, selector)
    with _io(), _lock(paths, directory):
        current = _read(paths, target)
        if current is not None and current != selector:
            raise IdentityConflict()
        invitation = _read(paths, marker)
        owned = _owned(paths, key, selector)
        if current is not None and not owned:
            raise IdentityConflict()
        if adopting:
            _ensure_intent(paths, selector, f"handoff {board}", create=False)
            if invitation is None and owned and current == selector:
                return
            if invitation != board:
                raise IdentityConflict()
        else:
            if invitation is not None:
                raise IdentityConflict()
            _ensure_intent(paths, selector, f"primary {board}", create=not owned)
        _claim(paths, key, selector)
        if current is None and not _publish(target, selector):
            raise IdentityConflict()
        if adopting:
            marker.unlink()


def bind_primary(paths: Paths, key: str, board: str, selector: str) -> None:
    """Publish a primary binding without replacing any other selection."""
    _bind(paths, key, board, selector, adopting=False)


def bind_helper(paths: Paths, key: str, selector: str) -> None:
    """Record only the reverse binding, preserving the window's primary selection."""
    directory = _directory(paths, key)
    marker = _marker(paths, selector)
    with _io(), _lock(paths, directory):
        if _read(paths, marker) is not None:
            raise IdentityConflict()
        _ensure_intent(paths, selector, "helper", create=not _owned(paths, key, selector))
        _claim(paths, key, selector)


def mark_handoff(paths: Paths, board: str, selector: str) -> None:
    """Mark a freshly created unbound helper before handing its selector to its window."""
    marker = _marker(paths, selector)
    _match(board, _BOARD)
    with _io():
        _private_directory(paths.state)
        _private_directory(paths.sessions)
        if owner_key(paths, selector) is not None:
            raise IdentityConflict()
        _ensure_intent(paths, selector, f"handoff {board}", create=True)
        # Serialize same-intent retries so a delayed creator cannot recreate a consumed marker.
        with _lock_file(_intent(paths, selector)):
            invitation = _read(paths, marker)
            if owner_key(paths, selector) is not None:
                raise IdentityConflict()
            if invitation == board:
                return
            if invitation is not None or not _publish(marker, board):
                raise IdentityConflict()


def adopt_handoff(paths: Paths, key: str, board: str, selector: str) -> None:
    """Finish a deliberate helper binding after the caller verifies live membership."""
    _bind(paths, key, board, selector, adopting=True)


def rebind(paths: Paths, key: str, old: str, new: str) -> bool:
    """Point this window's primary entry for ``old`` at ``new``, the same agent's next session.

    Returns False, writing nothing, when ``old`` has no board entry in this window. A retry after
    an interrupted or finished rebind completes it. Any other shape refuses before a write.
    """
    directory = _directory(paths, key)
    old_name, _ = window(_selector(old))
    if window(_selector(new))[0] != old_name or new == old:
        raise InvalidInput()
    with _io():
        owners = (owner_key(paths, old), owner_key(paths, new))
        if any(owner not in (None, key) for owner in owners):
            raise IdentityConflict(reason="other_window")
        if key not in owners:
            return False
        with _lock(paths, directory):
            return _move(paths, directory, key, old, new)


def _move(paths: Paths, directory: Path, key: str, old: str, new: str) -> bool:
    old_owned, new_owned = (_owned(paths, key, selector) for selector in (old, new))
    intent = _read(paths, _intent(paths, old if old_owned else new))
    if old_owned and not new_owned and intent == "helper":
        return False  # A helper's reverse-only binding names no board entry to move.
    board = intent.removeprefix("primary ") if intent is not None else ""
    if not intent or intent == board or not _BOARD.fullmatch(board):
        raise IdentityConflict()
    if _read(paths, _marker(paths, old)) is not None or _read(paths, _marker(paths, new)) is not None:
        raise IdentityConflict()
    target = directory / board
    current = _read(paths, target)
    if current == old and old_owned:
        _ensure_intent(paths, new, intent, create=True)
        _claim(paths, key, new)
        _replace(target, new)
    elif current != new or not new_owned or _read(paths, _intent(paths, new)) != intent:
        raise IdentityConflict()
    if old_owned:
        _reverse(paths, old).unlink(missing_ok=True)
    if _read(paths, _intent(paths, old)) == intent:
        _intent(paths, old).unlink()
    return True
