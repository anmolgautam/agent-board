"""Tell a chat which folder it runs in and which folder its channel belongs to."""

from collections.abc import Mapping
import sqlite3

from .errors import WrongRepo

_MAX_NAME = 256
_MAX_PATH = 4096


def refusal(db: sqlite3.Connection, channel: str, folder: str) -> WrongRepo:
    """Name both folders, or no channel folder while the channel has none attached."""
    row = db.execute("SELECT repo, git_dir FROM channels WHERE channel=?", (channel,)).fetchone()
    home = None if row is None or row["git_dir"] is None else row["repo"] or row["git_dir"]
    return WrongRepo(channel=channel, folder=folder, channel_folder=home)


def public(details: Mapping[str, object]) -> dict[str, object]:
    """Return the three fields when all of them are well formed, otherwise nothing."""
    channel, folder, home = (details.get(key) for key in ("channel", "folder", "channel_folder"))
    if "channel_folder" not in details or not _text(channel, _MAX_NAME) or not _text(folder, _MAX_PATH):
        return {}
    if home is not None and not _text(home, _MAX_PATH):
        return {}
    return {"channel": channel, "folder": folder, "channel_folder": home}


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit


def line(details: Mapping[str, object]) -> str | None:
    """Say where the chat is and where it belongs. Attaching helps only a channel without a folder."""
    from .cli import _line

    fields = public(details)
    if not fields:
        return None
    channel, folder, home = (_line(fields[key]) for key in ("channel", "folder", "channel_folder"))
    start = f"wrong_repo: This chat runs in {folder}. Channel {channel}"
    if fields["channel_folder"] is None:
        return (f"{start} has no folder yet. Fix: Ask the owner to run "
                "board --as LEAD@HANDLE repo attach --branch B in the project folder.")
    return f"{start} belongs to {home}. Fix: Open the chat in {home}."
