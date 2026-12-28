"""Resolve acting selectors and publish local selections for ordinary joins."""

from collections.abc import Mapping
import logging
from time import monotonic
from typing import cast

from . import window_files
from .agent_kinds import canonical_kind, safe_suggestion
from .cli_presence import project_who
from .client import Client, InvalidResponse
from .errors import BoardError, IdentityConflict, InvalidInput
from .paths import LocalFiles, Paths
from .store_identity import Session
from .window import detect_window
from .window_files import board_entry_owner, bind_primary, boards_for, owner_key, selected_for

_LOG = logging.getLogger(__name__)
_MAX_JOIN_WHO_PAGES = 3
_REBIND_CHECK_SECONDS = 2.0


class NoWindow(BoardError):
    """An acting command has no explicit selector and no eligible window binding."""

    code = "no_window"


class ExplicitIdentity(BoardError):
    """The host was detected, and this checkout never acts as it implicitly."""

    code = "explicit_identity"


class PickBoard(BoardError):
    """An eligible window is bound to more than one board and none was named."""

    code = "pick_board"


def resolve_acting(
    env: Mapping[str, str], paths: Paths, selected: str | None, *, board: str | None,
) -> str:
    """Return the selector an acting command must use.

    An explicit selector is never resolved through window discovery. A detected key
    refuses a selector owned by a different key. Implicit selection requires the
    production allow-list, one marker, and one complete primary binding.
    """
    info = detect_window(env)
    if selected is not None:
        if info.key is not None:
            owner = owner_key(paths, selected)
            if owner is not None and owner != info.key:
                raise IdentityConflict(reason="other_window")
        return selected
    if info.ambiguous or (info.kind is not None and not info.eligible):
        raise ExplicitIdentity()
    if info.key is None or not info.eligible:
        raise NoWindow()
    if board is not None:
        found = selected_for(paths, info.key, board)
        if found is None:
            raise NoWindow()
        return found
    names = boards_for(paths, info.key)
    if len(names) > 1:
        raise PickBoard()
    if len(names) != 1:
        raise NoWindow()
    found = selected_for(paths, info.key, names[0])
    if found is None:
        raise NoWindow()
    return found


def preflight_join_board(paths: Paths, key: str, board: str) -> str | None:
    """Refuse a foreign owner or return a stable skip code for malformed local metadata."""
    try:
        owner = board_entry_owner(paths, key, board)
    except InvalidInput:
        # Legacy names are acceptable on the wire and are checked after authentication.
        return None
    except (IdentityConflict, LocalFiles) as error:
        return error.code
    if owner is not None and owner != key:
        raise IdentityConflict(reason="other_window")
    return None


def bind_ordinary_join(paths: Paths, key: str, session: Session, *, eligible: bool) -> None:
    """Verify the new session's single board, then publish a fresh selection if possible."""
    identity = Client(paths.socket, session).request("GET", "/whoami")
    channels = identity.get("channels")
    if (
        identity.get("name") != session.name or identity.get("handle") != session.handle
        or not isinstance(channels, list) or len(channels) != 1
        or not isinstance(board := channels[0], str) or not board
    ):
        raise InvalidResponse()

    try:
        prior_owner = board_entry_owner(paths, key, board)
    except InvalidInput:
        return  # The authenticated board has a legacy name and stays explicit-only.
    if prior_owner is None:
        bind_primary(paths, key, board, f"{session.name}@{session.handle}")
    elif prior_owner != key or eligible:
        raise IdentityConflict()
    else:
        selected_for(paths, key, board)  # Validate the existing ineligible window's entry.


def has_join_twin(paths: Paths, session: Session, kind: str) -> bool:
    """Check whether a numbered ordinary join has its original base in the channel."""
    base, _, suffix = session.name.rpartition("-")
    if not suffix.isascii() or not suffix.isdecimal() or suffix.startswith("0") or suffix == "1":
        return False
    if safe_suggestion(base) is None or base.split("-")[1] == "helper":
        return False
    kind = canonical_kind(kind)
    client = Client(paths.socket, session)
    deadline = monotonic() + 1.0
    before: str | None = None
    try:
        for _ in range(_MAX_JOIN_WHO_PAGES):
            page = project_who(client.request("GET", "/who", deadline=deadline, all="1", before=before))
            for agent in cast(list[dict[str, object]], page["agents"]):
                if agent["name"] == base:
                    return agent["kind"] == kind and agent["helper_of"] is None
            cursor = page["next_before"]
            if not isinstance(cursor, str) or not cursor or (before is not None and cursor >= before):
                return False
            before = cursor
    except BoardError:
        return False  # The registration and receipt already succeeded.
    return False


def recover_selector(env: Mapping[str, str], paths: Paths, name: str, kind: str | None) -> str:
    """Find the selector ``join NAME --resume`` without a handle resumes, from local files only.

    Needs one host marker with a window id: a host without one (Cursor, Grok Build, unknown or
    nested hosts) refuses with ``no_window`` before any local state is read. The window must hold
    exactly one primary entry for ``name``. The server still checks the proof, helpers and recent use.
    """
    info = detect_window(env, kind)
    if info.key is None:
        raise NoWindow()
    found = window_files.selector_for_name(paths, info.key, name)
    if found is None:
        raise NoWindow(reason="no_binding")
    return found


def _catch_up(paths: Paths, key: str, new: Session) -> None:
    """Move this window's stale entry for the agent, once the board confirms ``new`` is the live session.

    Without that check, a delayed update from an older resume would undo a newer one.
    """
    selector = f"{new.name}@{new.handle}"
    current = window_files.selector_for_name(paths, key, new.name)
    if current is None or current == selector:
        return
    identity = Client(paths.socket, new).request("GET", "/whoami", deadline=monotonic() + _REBIND_CHECK_SECONDS)
    if (identity.get("name"), identity.get("handle")) != (new.name, new.handle):
        raise InvalidResponse()
    window_files.rebind(paths, key, current, selector)


def rebind_window(env: Mapping[str, str], paths: Paths, old: str, new: Session) -> str | None:
    """Move this window's entry for the agent to ``new`` after a resume or a reclaim replaced ``old``.

    An entry left behind by an earlier replacement catches up too. Returns None when moved or when
    this window has no entry for the agent, else a stable skip code for the caller to warn with.
    The new session is already live, so this never raises a board error.
    """
    key = detect_window(env).key
    if key is None:
        return None
    try:
        selector = f"{new.name}@{new.handle}"
        # A chat with a live wake gets its own session back: nothing was replaced, but an older entry may remain.
        if old == selector or not window_files.rebind(paths, key, old, selector):
            _catch_up(paths, key, new)
    except BoardError as error:
        code = error.code
    except (OSError, UnicodeError):
        code = LocalFiles.code
    else:
        return None
    _LOG.warning("window_rebind_skipped %s", code)
    return code
