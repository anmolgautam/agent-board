"""The owner's request to move an OpenCode agent to another chat.

OpenCode answers slowly, so it is asked while no lock and no transaction is held. The write then
checks that the agent still belongs to the chat the owner saw, and that no move came in between.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
import json
import secrets
from threading import Lock

from . import store_chat_owner
from .api import _Fields
from .api_wake_chat import FOLDER_LENGTH, TITLE_LENGTH, Chats
from .errors import InvalidInput, InvalidTransition, NotAllowed
from .store import Store
from .store_identity import canonical_name
from .wake_opencode import ChatLook, HostUnavailable, is_chat_id, plain


class Moves:
    """Mark each agent's moves in this server process, so that an agent that left and came back is not mistaken for one that stayed.

    Only this process moves agents, so nothing is stored. A new process has other marks and takes no
    older confirmation. The count exists only for agents that have moved.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._start = secrets.token_hex(16)
        self._counts: dict[str, int] = {}

    def mark(self, agent: str) -> str:
        """Return the agent's present mark. A move that is being written is waited for."""
        with self._lock:
            return self._mark(agent)

    @contextmanager
    def moving(self, agent: str) -> Iterator[str]:
        """Hold off every other move and give the present mark. It changes when the block, with its commit, has succeeded."""
        with self._lock:
            yield self._mark(agent)
            self._counts[agent] = self._counts.get(agent, 0) + 1

    def _mark(self, agent: str) -> str:
        return f"{self._start}-{self._counts.get(agent, 0)}"


def owner_move(store: Store, actor: str, values: dict[str, object], chats: Chats, moves: Moves) -> dict[str, object]:
    """Show the owner both chats, or move the agent when the reference they were shown comes back."""
    if actor != "owner":
        raise NotAllowed()
    fields = _Fields(values, required=("agent", "to"), optional=("request",))
    agent, target, request = canonical_name(fields.text("agent")), fields.text("to"), fields.optional("request")
    if not is_chat_id(target) or ("request" in values and request is None):
        raise InvalidInput()
    mark = moves.mark(agent)  # Before the chat is read: a move in between then ends this question.
    with store._read():
        current = store_chat_owner.movable(store._db, agent)
        if current == target:
            raise InvalidTransition(reason="opencode_same_chat")
        store_chat_owner.check_apart(store._db, agent, target)  # The write asks this again.
    look = _target_look(chats, target)
    reference = sha256(json.dumps([mark, agent, current, target, look.title, look.folder]).encode()).hexdigest()
    if request is None:
        return {"agent": agent, "from": None if current is None else _current(chats, current), "to": _shown(target, look), "request": reference}
    if request != reference:
        raise InvalidTransition(reason="opencode_move_changed")
    with moves.moving(agent) as now, store._write():
        if now != mark:
            raise InvalidTransition(reason="opencode_move_changed")
        store_chat_owner.move(store._db, agent, current, target)
    return {"agent": agent, "thread": _short(target), "state": "moved"}


def _target_look(chats: Chats, chat: str) -> ChatLook:
    try:
        look = chats.look(chat)
    except HostUnavailable as error:
        raise InvalidTransition(reason="opencode_move_gone" if error.reason == "opencode_gone" else error.reason) from None
    if look.is_sub_agent:
        raise InvalidTransition(reason="opencode_move_sub_agent")
    if look.is_archived:
        raise InvalidTransition(reason="opencode_archived")
    return look


def _current(chats: Chats, chat: str) -> dict[str, object]:
    """Describe the chat the agent leaves. It may be gone, and that does not stop the move."""
    try:
        return _shown(chat, chats.look(chat))
    except HostUnavailable as error:
        return {"thread": _short(chat), "unread": error.reason}


def _shown(chat: str, look: ChatLook) -> dict[str, object]:
    return {"thread": _short(chat), "title": plain(look.title, TITLE_LENGTH), "folder": plain(look.folder, FOLDER_LENGTH)}


def _short(chat: str) -> str:
    return f"…{chat[-4:]}"
