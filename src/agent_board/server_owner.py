"""Answer the listener routes that only the owner's terminal credential may use."""

from collections.abc import Callable
from email.message import Message
from typing import TYPE_CHECKING

from .api import dispatch
from .auth import Unauthorized
from .errors import InvalidInput

if TYPE_CHECKING:
    from .server import BoardService
    from .store import Agent


def owner_token(headers: Message) -> str:
    """Read the owner scheme's credential without checking it."""
    values = headers.get_all("Authorization", [])
    if len(values) != 1:
        raise Unauthorized()
    scheme, _, token = values[0].partition(" ")
    if scheme.lower() != "owner" or not token:
        raise Unauthorized()
    return token


def _open(board: "BoardService", token: str, values: dict[str, object]) -> dict[str, object]:
    rotate = values.get("rotate", False)
    if values.keys() - {"rotate"} or not isinstance(rotate, bool):
        raise InvalidInput()
    code = board.auth.open(token, rotate=rotate)
    opened: dict[str, object] = {
        "origin": board.origin, "code": code, "attachment_quota_bytes": board.store.attachment_quota_bytes,
    }
    # Many owners never set Codex wake up, and nothing is wrong for them.
    if (reason := board.pickup_runtime.codex_reason) not in (None, "codex_not_set_up"):
        opened["codex_wake"] = reason
    return opened


def _attach(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    from .store_repo import owner_attach

    return owner_attach(board.store, values)


def _slots_who(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    return dispatch(board.store, host, "GET", "/slots/who", values)


def _force_release(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    return dispatch(board.store, host, "POST", "/slots/release", values)


def _wake_resume(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    from .store_wake_resume import resume

    result = resume(board.store, host.name, values)
    board.pickup_runtime.signal_wake()
    return result


def _wake_approve(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    from . import api_wake

    runtime = board.pickup_runtime
    return api_wake.complete(board.store, api_wake.owner_approve(board.store, host.name, values, runtime.chats), runtime.enqueue_handshake)


def _wake_move(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    from . import api_chat_move

    return api_chat_move.owner_move(board.store, host.name, values, board.pickup_runtime.chats, board.chat_moves)


def _status(board: "BoardService", host: "Agent", values: dict[str, object]) -> dict[str, object]:
    from . import server_status

    return server_status.for_owner(board, host, values)


_CHECKED: dict[tuple[str, str], Callable[["BoardService", "Agent", dict[str, object]], dict[str, object]]] = {
    ("POST", "/owner/repo/attach"): _attach,
    ("POST", "/owner/wake/approve"): _wake_approve,
    ("POST", "/owner/wake/move"): _wake_move,
    ("POST", "/owner/wake/resume"): _wake_resume,
    ("POST", "/slots/force-release"): _force_release,
    ("GET", "/slots/who"): _slots_who,
    ("GET", "/owner/status"): _status,
}
# Sign-in checks the credential itself, in the same step that issues the code or rotates it.
_SELF_CHECKING: dict[tuple[str, str], Callable[["BoardService", str, dict[str, object]], dict[str, object]]] = {
    ("POST", "/owner/open"): _open,
}
ROUTES = (*_SELF_CHECKING, *_CHECKED)


def respond(
    board: "BoardService", headers: Message, method: str, path: str, values: dict[str, object],
) -> dict[str, object] | None:
    """Answer an owner route after checking the owner's credential; return None for any other request.

    An agent's bearer request for ``/slots/who`` is the agent's own route, so it is not answered here.
    """
    route = (method, path)
    if route not in ROUTES or (
        route == ("GET", "/slots/who") and headers.get("Authorization", "").partition(" ")[0].lower() == "bearer"
    ):
        return None
    token = owner_token(headers)
    if route in _SELF_CHECKING:
        return _SELF_CHECKING[route](board, token, values)
    host = board.auth.owner_for_proof(token)
    return _CHECKED[route](board, host, values)
