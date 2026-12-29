"""Wake requests that name an OpenCode chat.

OpenCode and Git answer slowly, so they are asked while no lock and no transaction is held. Each
request therefore has two parts. The first reads what the board knows. The second asks OpenCode,
then compares everything again in the transaction that writes.
"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Protocol

from . import store_chat_owner, store_wake
from .api import _Fields
from .errors import InvalidInput, InvalidTransition, NotAllowed
from .store import Store
from .store_wake_delivery import HandshakeReservation, offer_handshake
from .wake_methods import capabilities
from .wake_opencode import ChatLook, HostUnavailable, in_project, is_chat_id, plain

METHOD = "opencode_session"
Reply = tuple[dict[str, object], HandshakeReservation | None]
_MAX_PIDS = 8
TITLE_LENGTH, FOLDER_LENGTH = 80, 200


class Chats(Protocol):
    """Read one chat from its host, or raise ``HostUnavailable``."""

    def look(self, chat_id: str) -> ChatLook: ...


@dataclass(frozen=True, slots=True)
class ChatStep:
    """The second part of a request. Run it after the authentication lock is released."""

    run: Callable[[Chats], Reply]


def _look(chats: Chats, chat: str) -> ChatLook:
    try:
        look = chats.look(chat)
    except HostUnavailable as error:
        raise InvalidTransition(reason=error.reason) from None
    if look.is_archived:
        raise InvalidTransition(reason="opencode_archived")
    return look


def _works_in(look: ChatLook, git_dir: str) -> bool:
    try:
        return in_project(look.folder, git_dir)
    except HostUnavailable as error:
        raise InvalidTransition(reason=error.reason) from None


def _bound_look(chats: Chats, bound: store_wake.BoundChat) -> ChatLook:
    """Read a bound chat, which must still work in the bound project."""
    if bound.git_dir is None:
        raise InvalidTransition(reason="opencode_no_project")
    look = _look(chats, bound.chat)
    if not _works_in(look, bound.git_dir):
        raise InvalidTransition(reason="opencode_moved")
    return look


def _process_ids(value: object) -> list[int]:
    if not isinstance(value, list) or not 1 <= len(value) <= _MAX_PIDS or any(type(pid) is not int or pid <= 0 for pid in value):
        raise InvalidInput()
    return value


def enable(store: Store, actor: str, handle: str, values: dict[str, object]) -> ChatStep:
    """Check the agent's claim about its own chat, then store the request."""
    pids = _process_ids(values.get("opencode_pids"))
    chat = _Fields({key: value for key, value in values.items() if key != "opencode_pids"}, required=("opencode_session",)).text("opencode_session")
    if not is_chat_id(chat):
        raise InvalidInput()
    db, kind = store._db, capabilities(METHOD).kind
    with store._read():
        project = store_wake.chat_project(db, actor, handle, METHOD)
        store_chat_owner.require(db, actor, kind, chat)
        before = store_wake.request_reference(db, actor)

    def run(chats: Chats) -> Reply:
        look = _look(chats, chat)
        if look.service_pid not in pids:
            raise InvalidTransition(reason="opencode_private")
        if look.is_sub_agent:
            raise InvalidTransition(reason="opencode_sub_agent")
        if not _works_in(look, project[2]):
            raise InvalidTransition(reason="opencode_other_project")
        with store._write() as now:
            store_chat_owner.require(db, actor, kind, chat)
            if store_wake.chat_project(db, actor, handle, METHOD) != project or store_wake.request_reference(db, actor) != before:
                raise InvalidTransition(reason="opencode_changed")
            state = store_wake.enable(db, actor, handle, chat, now, method=METHOD)
            sent, job = offer_handshake(db, actor, now) if state == "approved" else ({"handshake": None}, None)
        return {"agent": actor, "state": state, **sent, "method": METHOD, "thread": f"…{chat[-4:]}"}, job

    return ChatStep(run)


def approve(store: Store, actor: str, shown: dict[str, object], bound: store_wake.BoundChat, request: str | None) -> ChatStep:
    """Show the owner which chat asks, or approve the one they were shown.

    The title and the folder are part of the reference. They go into this one answer and are stored nowhere.
    """
    if not capabilities(METHOD).sends:
        raise InvalidTransition(reason="opencode_not_sending")
    agent, stored = str(shown["agent"]), str(shown["request"])

    def run(chats: Chats) -> Reply:
        look = _bound_look(chats, bound)
        reference = sha256(json.dumps([stored, look.title, look.folder]).encode()).hexdigest()
        if request is None:
            return {**shown, "request": reference, "title": plain(look.title, TITLE_LENGTH), "folder": plain(look.folder, FOLDER_LENGTH)}, None
        if request != reference:
            raise NotAllowed()
        with store._write() as now:
            store_wake.approve_request(store._db, actor, agent, stored, now)
            sent, job = offer_handshake(store._db, agent, now)
        return {"agent": agent, "state": "approved", **sent}, job

    return ChatStep(run)


def confirm(
    store: Store, actor: str, handle: str, nonce: str, claimed: str | None, bound: store_wake.BoundChat,
) -> ChatStep:
    """Verify a binding from inside its chat. Another chat burns the confirmation."""
    if claimed is None:
        raise InvalidTransition(reason="opencode_no_chat")
    if not is_chat_id(claimed):
        raise InvalidInput()

    def run(chats: Chats) -> Reply:
        if claimed == bound.chat:
            _bound_look(chats, bound)
        with store._write() as now:
            if store_wake.confirming_chat(store._db, actor, nonce) != bound:
                raise InvalidTransition(reason="opencode_changed")
            if claimed != bound.chat:
                state = store_wake.fail_confirmation(store._db, actor)
            else:
                state = store_wake.confirm(store._db, actor, handle, nonce, now)
        return {"agent": actor, "state": state}, None

    return ChatStep(run)
