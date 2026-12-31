"""Find a host program that only the owner of this computer can have put there.

A refusal is ``None``. ``NoRoom`` is no answer at all, and the program must not run then either.
"""

import errno
import os
from pathlib import Path
import stat

_MAX_CONFIG_BYTES = 4096
NO_ROOM = frozenset({errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE})
_NOT_THERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


class NoRoom(Exception):
    """The computer was short of memory or open files just now, which says nothing about the program."""


def _pass_on_no_room(error: Exception) -> None:
    if isinstance(error, OSError) and error.errno in NO_ROOM:
        raise NoRoom from error


def is_named(path_file: Path) -> bool:
    """Whether the owner's path file is there, in whatever state. Only a clear "no" is one.

    A file that cannot be reached counts as there, so that no other program takes the place of the owner's choice.
    """
    return _is_there(path_file, follow=False)


def is_present(place: Path) -> bool:
    """Whether a program is in this place, also behind a link. One that cannot be reached counts as there."""
    return _is_there(place, follow=True)


def _is_there(path: Path, *, follow: bool) -> bool:
    try:
        os.stat(path) if follow else os.lstat(path)
    except OSError as error:
        _pass_on_no_room(error)
        return error.errno not in _NOT_THERE
    return True


def configured_path(path_file: Path) -> Path | None:
    """Read one absolute path from the owner's private path file, or None when the file cannot be trusted.

    Raise ``NoRoom`` when the computer could not look.
    """
    try:
        fd = os.open(path_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                return None
            with os.fdopen(fd, "rb", closefd=False) as config:
                raw = config.read(_MAX_CONFIG_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > _MAX_CONFIG_BYTES:
            return None
        path = raw.decode("utf-8").removesuffix("\n")
    except (OSError, ValueError) as error:
        _pass_on_no_room(error)
        return None
    if not Path(path).is_absolute() or any(character in path for character in "\0\r\n"):
        return None
    return Path(path)


def trusted_executable(path: Path) -> Path | None:
    """Resolve a program that only root or this user can change, or None when it does not qualify.

    Raise ``NoRoom`` when the computer could not look.
    """
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
        directory = resolved.parent.stat()
    except (OSError, RuntimeError, ValueError) as error:
        _pass_on_no_room(error)
        return None
    trusted_owners = {0, os.getuid()}
    if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK):
        return None
    if any(item.st_uid not in trusted_owners or item.st_mode & 0o022 for item in (info, directory)):
        return None
    return resolved
