"""Resolve acting selectors and publish local selections for ordinary joins."""

from collections.abc import Mapping

from .client import Client, InvalidResponse
from .errors import BoardError, IdentityConflict, InvalidInput
from .paths import LocalFiles, Paths
from .store_identity import Session
from .window import detect_window
from .window_files import board_entry_owner, bind_primary, boards_for, owner_key, selected_for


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
