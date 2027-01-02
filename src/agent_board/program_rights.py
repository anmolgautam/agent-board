"""What the owner can do about a program that the board refuses because others can change it.

The check itself is in `trusted_program`. Nothing here changes a right: the owner reads the words and decides. They can hold
a path and a command, so only the owner's own terminal shows them.
"""

import os
from pathlib import Path
import pwd
import shlex
import stat

from . import wake_opencode
from .paths import Paths
from .trusted_program import NoRoom, configured_path, is_named, is_present, trusted_executable

_OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH
_ON_PURPOSE = "Others may have this right on purpose, so decide yourself: take it away, or install the program in a folder that only you can change"
_FIRST = "If other people use this computer, install the program again first: they could have changed it."
_UNTRUSTED = "Others could have changed the file {}, so do not trust what it names. "


def program_advice(program: Path, *, setup: bool = False) -> str | None:
    """Say how to repair this program, or None when its rights are not what is wrong or it is not this user's.

    ``setup`` adds that setup must run again. The words about a saved program name another next step.
    """
    try:
        places = _to_change(program)
        if not places:
            return None
        if any(_may_be_on_purpose(place) for place in places):
            return f"{_ON_PURPOSE}{', then run board init again' if setup else ''}."
    except (NoRoom, OSError, RuntimeError, ValueError):
        return None
    words = [str(place) for place in places]
    if not all(word.isprintable() for word in words):
        return None  # The owner could not read what the command would change.
    return f"{_FIRST} To repair it, run{' this, then run board init again' if setup else ''}: {shlex.join(['chmod', 'go-w', *words])}"


def codex_advice(paths: Paths) -> str | None:
    """Say how to repair the program named in codex-path. A file that others could have changed is chosen again."""
    remove = _untrusted(paths.codex_path_file)
    if remove is None:
        return _named_advice(paths.codex_path_file)
    # Setup replaces a plain file of the owner, and asks for the removal of anything else.
    again = "Remove it, then choose" if remove else "Choose"
    return f"{_UNTRUSTED.format('codex-path')}{again} the program again: run board init with Codex on your PATH."


def opencode_advice(paths: Paths) -> str | None:
    """Say how to repair the OpenCode program that the board would use."""
    if _untrusted(paths.opencode_path_file) is not None:
        return (f"{_UNTRUSTED.format('opencode-path')}Remove it, then write the program's full path in it again, "
                "so that only you can change the file.")
    try:
        if is_named(paths.opencode_path_file):
            return _named_advice(paths.opencode_path_file)
        found = next((place for place in wake_opencode._PLACES if is_present(place)), None)
    except NoRoom:
        return None
    return None if found is None else program_advice(found)


def _untrusted(path_file: Path) -> bool | None:
    """Say whether setup cannot replace a path file that others could have changed, or None for a good or missing one."""
    try:
        info = path_file.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return True
    return False if info.st_mode & _OTHERS_WRITE else None


def _named_advice(path_file: Path) -> str | None:
    try:
        program = configured_path(path_file)
    except NoRoom:
        return None
    return None if program is None else program_advice(program)


def _to_change(program: Path) -> list[Path]:
    """Return the real program and its folder, as far as others can change them. Raise ``ValueError`` when that would not repair it."""
    if trusted_executable(program) is not None:
        return []
    real = program.resolve(strict=True)
    file, folder = real.stat(), real.parent.stat()
    if not stat.S_ISREG(file.st_mode) or not os.access(real, os.X_OK) or {file.st_uid, folder.st_uid} != {os.getuid()}:
        raise ValueError
    return [place for place, info in ((real, file), (real.parent, folder)) if info.st_mode & _OTHERS_WRITE]


def _may_be_on_purpose(place: Path) -> bool:
    """Whether somebody may count on this right, or used it already. What is unclear counts as yes."""
    info = place.stat()
    try:
        account = pwd.getpwuid(os.getuid())
    except KeyError:
        return True
    homes = (Path.home().resolve(), Path(account.pw_dir).resolve())
    return bool(info.st_mode & (stat.S_IWOTH | stat.S_ISVTX)) or info.st_gid != account.pw_gid or any(home.is_relative_to(place) for home in homes)
