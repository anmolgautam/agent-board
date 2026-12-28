"""Find a host program that only the owner of this computer can have put there."""

import os
from pathlib import Path
import stat

_MAX_CONFIG_BYTES = 4096


def configured_path(path_file: Path) -> Path | None:
    """Read one absolute path from the owner's private path file, or None when the file cannot be trusted."""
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
    except (OSError, ValueError):
        return None
    if not Path(path).is_absolute() or any(character in path for character in "\0\r\n"):
        return None
    return Path(path)


def trusted_executable(path: Path) -> Path | None:
    """Resolve a program that only root or this user can change, or None when it does not qualify."""
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
        directory = resolved.parent.stat()
    except (OSError, RuntimeError, ValueError):
        return None
    trusted_owners = {0, os.getuid()}
    if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK):
        return None
    if any(item.st_uid not in trusted_owners or item.st_mode & 0o022 for item in (info, directory)):
        return None
    return resolved
