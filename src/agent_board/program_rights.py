"""The command that takes write rights away from others, for a program that the board refuses because of them.

The check itself is in `trusted_program`. Nothing here changes a right: the owner reads the command and runs it.
"""

import os
from pathlib import Path
import shlex
import stat

from . import wake_opencode
from .paths import Paths
from .trusted_program import NoRoom, is_named, is_present, trusted_executable

_OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH
_MAX_PATH_BYTES = 4096


def program_repair(program: Path) -> str | None:
    """Return the command for this program and its folder, or None when it would not help or is not this user's to run."""
    try:
        return _command(_to_change(program))
    except (NoRoom, OSError, RuntimeError, ValueError):
        return None


def codex_repair(paths: Paths) -> str | None:
    """Return the command for the program named in codex-path, and for that file itself if others can change it."""
    return _named_repair(paths.codex_path_file)


def opencode_repair(paths: Paths) -> str | None:
    """Return the command for the OpenCode program that the board would use."""
    try:
        if is_named(paths.opencode_path_file):
            return _named_repair(paths.opencode_path_file)
        found = next((place for place in wake_opencode._PLACES if is_present(place)), None)
    except NoRoom:
        return None
    return None if found is None else program_repair(found)


def _named_repair(path_file: Path) -> str | None:
    try:
        info = path_file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > _MAX_PATH_BYTES:
            return None
        program = Path(path_file.read_text(encoding="utf-8").removesuffix("\n"))
        if not program.is_absolute():
            return None
        return _command([*_to_change(program), *([Path(os.path.abspath(path_file))] if info.st_mode & _OTHERS_WRITE else [])])
    except (NoRoom, OSError, RuntimeError, ValueError):
        return None


def _to_change(program: Path) -> list[Path]:
    """Return the real program and its folder, or nothing for a good one. Raise ``ValueError`` when rights are not what is wrong."""
    if trusted_executable(program) is not None:
        return []
    real = program.resolve(strict=True)
    file, folder = real.stat(), real.parent.stat()
    if not stat.S_ISREG(file.st_mode) or not os.access(real, os.X_OK) or {file.st_uid, folder.st_uid} != {os.getuid()}:
        raise ValueError
    return [real, real.parent]


def _command(places: list[Path]) -> str | None:
    """Write one line for a shell. A path with characters that cannot be shown gets none: the owner could not read it."""
    words = [str(place) for place in places]
    return shlex.join(["chmod", "go-w", *words]) if words and all(word.isprintable() for word in words) else None
