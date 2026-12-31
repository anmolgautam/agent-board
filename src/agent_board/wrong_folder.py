"""Tell a chat which folder it runs in, which folder its channel uses and the command to repeat there."""

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import shlex
import sqlite3

from .errors import WrongRepo

_MAX_NAME = 256
_MAX_PATH = 4096
_FLAGS = ("missing", "leads")
_PLAIN = ("wrong_repo: Use a checkout of the channel's repository. "
          "If the channel has no folder yet, ask its lead to link one.")


def refusal(db: sqlite3.Connection, channel: str, folder: str, *, caller: str | None = None) -> WrongRepo:
    """Name both folders, or no channel folder while the channel has none attached.

    ``missing`` says that the linked checkout is gone, ``leads`` that the known caller leads the channel.
    """
    row = db.execute("SELECT repo, git_dir, lead FROM channels WHERE channel=?", (channel,)).fetchone()
    if row is None or row["git_dir"] is None:
        leads = row is not None and caller is not None and row["lead"] == caller
        return WrongRepo(channel=channel, folder=folder, channel_folder=None, leads=leads)
    home = row["repo"] or row["git_dir"]
    # A refused chat that already stands in the linked folder found another repository there.
    missing = home == folder or _gone(Path(row["git_dir"])) or (bool(row["repo"]) and _gone(Path(home, ".git")))
    return WrongRepo(channel=channel, folder=folder, channel_folder=home, missing=missing)


def _gone(path: Path) -> bool:
    """Report only a proven absence. A folder that the board may not read can still be there."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def public(details: Mapping[str, object]) -> dict[str, object]:
    """Return the well formed fields: the channel, both folders and the flags that are set, otherwise nothing."""
    channel, folder, home = (details.get(key) for key in ("channel", "folder", "channel_folder"))
    if "channel_folder" not in details or not _text(channel, _MAX_NAME) or not _text(folder, _MAX_PATH):
        return {}
    if home is not None and not _text(home, _MAX_PATH):
        return {}
    flags = {key: True for key in _FLAGS if details.get(key) is True}
    return {"channel": channel, "folder": folder, "channel_folder": home, **flags}


def _text(value: object, limit: int) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        return False
    try:
        os.fsencode(value)
    except UnicodeEncodeError:
        return False
    return True


def _word(value: object) -> str:
    """Quote a value as one shell word on one printable line."""
    text = str(value)
    if text.isprintable():
        return shlex.quote(text)
    return "$'" + "".join(
        char if char.isprintable() and char not in "\\'" else "".join(f"\\{byte:03o}" for byte in os.fsencode(char))
        for char in text
    ) + "'"


def join_command(
    *, name: str | None = None, parent: str | None = None, helper: bool = False, kind: str | None = None,
    tool: str | None = None, role: str | None = None, focus: str | None = None, team: str | None = None,
    channels: Sequence[str] | None = None,
) -> str:
    """Write a new join again with the values it was given. A helper keeps its parent's selector."""
    words = ["board"] if helper else ["env", "-u", "BOARD_AS", "board"]
    if parent is not None:
        words += ["--as", _word(parent)]
    words.append("join")
    if name is not None:
        words.append(_word(name))
    if helper:
        words.append("--helper")
    options = [("kind", kind), ("tool", tool), ("role", role), ("focus", focus), ("team", team)]
    for option, value in (*options, *(("channel", channel) for channel in channels or ())):
        if value is not None:
            # A value that starts with a dash would read as another option.
            words += [f"--{option}={_word(value)}"] if value.startswith("-") else [f"--{option}", _word(value)]
    return " ".join(words)


def not_root(folder: str | Path) -> str:
    """Name the folder that was checked and is not the root of a checkout."""
    return (f"not_git_root {_word(os.path.realpath(folder))} is not the root of a Git checkout. "
            "Use the checkout's root folder: run the command there, or open the chat there.")


def line(details: Mapping[str, object], retry: str | None = None) -> str:
    """Say where the chat is, where the channel lives and what to run. ``retry`` is the join command to repeat."""
    fields = public(details)
    if not fields:
        return _PLAIN
    channel, folder = _word(fields["channel"]), _word(fields["folder"])
    again = f"retry: {retry}" if retry else "run the same command again."
    if fields["channel_folder"] is None:
        start = f"wrong_repo: This chat is in {folder}. Channel {channel} has no folder yet."
        if fields.get("leads"):
            return (f"{start} You lead it: ask the owner to run board --as LEAD@HANDLE repo attach --branch B "
                    f"--channel {channel} in the project folder, then {again}")
        return f"{start} Ask its lead to link one, then {again}"
    home = _word(fields["channel_folder"])
    if fields.get("missing"):
        return (f"wrong_repo: The linked checkout for {channel} is unavailable at {home}. "
                "Put the folder back there, or open an existing worktree of that repository.")
    return (f"wrong_repo: This chat is in {folder}. Channel {channel} uses {home}. "
            f"From a checkout of that repository, {again}")
