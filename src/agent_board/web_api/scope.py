"""Shared board visibility predicates for public read resources."""

import json
import sqlite3

from ..store_threads import AllBoards, BoardScope, Boards
from .errors import ApiError


def board_scope_clause(
    scope: BoardScope, column: str, board: str | None = None, *, parameter: str = "?",
) -> tuple[str, tuple[str, ...]]:
    """Return a visibility predicate using a trusted column and bind placeholder."""
    if board is not None:
        if isinstance(scope, Boards) and board not in scope.channels:
            return "0", ()
        return f"{column}={parameter}", (board,)
    if isinstance(scope, AllBoards):
        return "1", ()
    if len(scope.channels) == 1:
        return f"{column}={parameter}", (next(iter(scope.channels)),)
    if not scope.channels:
        return "0", ()
    return f"{column} IN (SELECT value FROM json_each({parameter}))", (json.dumps(sorted(scope.channels)),)  # noqa: S608


def require_board(db: sqlite3.Connection, scope: BoardScope, board: str | None) -> None:
    """Check that an explicitly requested board exists and is visible in this snapshot."""
    if board is None:
        return
    visible, params = board_scope_clause(scope, "channel", board)
    if visible == "0" or db.execute(f"SELECT 1 FROM channels WHERE {visible}", params).fetchone() is None:  # noqa: S608
        raise ApiError("not_found")
