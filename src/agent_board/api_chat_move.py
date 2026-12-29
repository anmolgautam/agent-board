"""The owner's request to move an OpenCode agent to another chat.

OpenCode answers slowly, so it is asked while no lock and no transaction is held. The write then
checks that the agent still belongs to the chat the owner saw.
"""

from hashlib import sha256
import json

from . import store_chat_owner
from .api import _Fields
from .api_wake_chat import FOLDER_LENGTH, TITLE_LENGTH, Chats
from .errors import InvalidInput, InvalidTransition, NotAllowed
from .store import Store
from .store_identity import canonical_name
from .wake_opencode import ChatLook, HostUnavailable, is_chat_id, plain


def owner_move(store: Store, actor: str, values: dict[str, object], chats: Chats) -> dict[str, object]:
    """Show the owner both chats, or move the agent when the reference they were shown comes back."""
    if actor != "owner":
        raise NotAllowed()
    fields = _Fields(values, required=("agent", "to"), optional=("request",))
    agent, target, request = canonical_name(fields.text("agent")), fields.text("to"), fields.optional("request")
    if not is_chat_id(target) or ("request" in values and request is None):
        raise InvalidInput()
    with store._read():
        current = store_chat_owner.movable(store._db, agent)
    if current == target:
        raise InvalidTransition(reason="opencode_same_chat")
    look = _target_look(chats, target)
    reference = sha256(json.dumps([agent, current, target, look.title, look.folder]).encode()).hexdigest()
    if request is None:
        return {"agent": agent, "from": None if current is None else _current(chats, current), "to": _shown(target, look), "request": reference}
    if request != reference:
        raise InvalidTransition(reason="opencode_move_changed")
    with store._write():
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
