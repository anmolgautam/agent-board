"""Shared storage bounds, path validation and SQLite error handling."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3

from .errors import BlankText, Busy, InvalidInput, TooLarge


MAX_MESSAGE_BYTES = 16 * 1024
MAX_BRIEF_BYTES = 64 * 1024
MAX_PAGE_SIZE = 50
MAX_QUESTION_BYTES = 4 * 1024
REVIEW_COMMIT_SHA = re.compile(r"[0-9a-fA-F]{7,64}")

_MAX_ID = 2**63 - 1


def _id_number(value: str, prefix: str) -> int:
    digits = value.removeprefix(prefix)
    if (
        not value.startswith(prefix) or not 1 <= len(digits) <= 19
        or not digits.isascii() or not digits.isdecimal() or digits.startswith("0")
        or int(digits) > _MAX_ID
    ):
        raise InvalidInput("Invalid identifier", prefix=prefix, why="bad_id")
    return int(digits)


def _optional_event_id(number: int | None) -> str | None:
    return f"e-{number}" if number is not None else None


def _limit(requested: int) -> int:
    if requested < 1:
        raise InvalidInput("Page size must be positive")
    return min(requested, MAX_PAGE_SIZE)


def _new_id(cursor: sqlite3.Cursor) -> int:
    number = cursor.lastrowid
    if number is None:
        raise RuntimeError("Insert did not produce an identifier")
    return number


def _check_text(*values: str, limit: int = MAX_MESSAGE_BYTES) -> None:
    try:
        size = sum(len(value.encode("utf-8")) for value in values)
    except UnicodeEncodeError as error:
        raise InvalidInput("Text must be valid UTF-8") from error
    if size > limit:
        bound = f"{limit} bytes" if limit < 1024 else f"{limit // 1024} KB"
        raise TooLarge(f"Text exceeds {bound}", limit=limit)


def _check_message(*values: str, limit: int = MAX_MESSAGE_BYTES) -> None:
    _check_text(*values, limit=limit)
    if any(not value.strip() for value in values):
        raise BlankText()


def _check_sequence(values: Sequence[str]) -> None:
    if len(values) > MAX_PAGE_SIZE:
        raise TooLarge("Too many items", limit=MAX_PAGE_SIZE)
    _check_text(*values)


def _canonical(path: str | Path) -> str:
    try:
        return str(Path(path).resolve())
    except (OSError, ValueError, RuntimeError) as error:
        raise InvalidInput("Worktree path cannot be resolved") from error


def worktree_contains(worktree: str, cwd: Path) -> bool:
    """Check whether a directory is the checkout root or one of its descendants."""
    try:
        return any(directory.samefile(worktree) for directory in (cwd, *cwd.parents))
    except (OSError, ValueError):
        return False


@contextmanager
def _translate_busy() -> Iterator[None]:
    try:
        yield
    except sqlite3.OperationalError as error:
        # Extended result codes retain the primary SQLite code in the low byte.
        if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY:
            raise Busy() from error
        raise


# Task and room projections use the same static predicate on the "th" alias.
# D2 can extend REST presence separately when it can list document work.
TASK_ROOM_SCOPE = "th.kind IN ('task','room')"


_THREAD_PREFIXES = {"task": "T", "room": "R", "doc": "DOC-"}


def thread_subject(kind: str, number: int) -> str:
    """Format a persisted thread id in its own namespace."""
    return f"{_THREAD_PREFIXES[kind]}{number}"


def parse_subject(subject: str) -> tuple[str, int]:
    """Resolve a public subject to its kind and validated numeric id."""
    for kind, prefix in _THREAD_PREFIXES.items():
        if subject.startswith(prefix):
            return kind, _id_number(subject, prefix)
    raise InvalidInput("Invalid thread id")
