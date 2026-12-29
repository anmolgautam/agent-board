"""One tool process for all chats of an OpenCode project: which chat calls, and which agents are its own.

OpenCode starts one ``board mcp`` for a project and names the calling chat with every tool call. The
model neither sees nor sets that name. Each chat therefore gets its own context here, with its own
agents and its own board connection. A sub-agent is another chat.
"""

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from time import monotonic

from . import cli_opencode
from .errors import BoardError, Busy, IdentityConflict, NotGitRoot
from .mcp_context import StdioClient, ToolContext
from .mcp_tools import call_tool, refuse
from .paths import Paths
from .store_repo import Repository
from .wake_methods import OPENCODE_CHAT

_CHAT_KEY = "ai.opencode/sessionID"
MAX_CHATS = 64
# The board has ended the connection of a chat that was silent for so long, so forgetting it loses little.
SILENT_SECONDS = 3600.0
_ENDED = frozenset({"session_replaced", "session_lost", "no_session"})
Opened = tuple[ToolContext, Callable[[], None]]


@dataclass
class _Chat:
    context: ToolContext
    close: Callable[[], None]
    last_call: float


class ChatContexts:
    """The chats that have joined through this process."""

    def __init__(self, open_chat: Callable[[str], Opened], *, clock: Callable[[], float] = monotonic) -> None:
        self._open_chat = open_chat
        self._clock = clock
        self._chats: dict[str, _Chat] = {}
        self._lock = RLock()
        self._joining = RLock()

    def call(self, name: str, args: dict[str, object], metadata: object, *, budget: int) -> dict[str, object]:
        """Run one tool for the chat that OpenCode names. Without a chat, nothing of any agent is read or shown."""
        chat = metadata.get(_CHAT_KEY) if isinstance(metadata, dict) else None
        if not isinstance(chat, str) or not OPENCODE_CHAT.fullmatch(chat):
            return refuse(IdentityConflict(chat="missing"), "opencode")
        if name == "board_join":
            with self._joining:
                return self._join(chat, args, budget)
        with self._lock:
            known = self._chats.get(chat)
            if known is not None:
                known.last_call = self._clock()
        # A chat that has not joined has no agents. Its context is not kept.
        return call_tool(known.context if known is not None else self._open_chat(chat)[0], name, args, budget=budget)

    def close(self) -> None:
        """Release the board connection of every chat."""
        with self._lock:
            chats = list(self._chats.values())
            self._chats.clear()
        for known in chats:
            _end(known)

    def _join(self, chat: str, args: dict[str, object], budget: int) -> dict[str, object]:
        try:
            context = self._keep(chat)
        except Busy as error:
            return refuse(error, "opencode")
        if args.get("mode") == "resume":
            _drop_ended(context, args.get("name"), args.get("handle"))
        with context.map_lock:
            before = dict(context.bindings)
        # The board alone decides whether the agent belongs to this chat. What was remembered here never does.
        reply = call_tool(context, "board_join", args, budget=budget)
        with context.map_lock:
            joined = [name for name, binding in context.bindings.items() if before.get(name) is not binding]
        self._drop_from_others(chat, joined)
        return reply

    def _keep(self, chat: str) -> ToolContext:
        """Return the chat's context. It stays after a failed join, so that a repeat finds its operation key."""
        now, silent = self._clock(), None
        with self._lock:
            if chat not in self._chats:
                if len(self._chats) >= MAX_CHATS:
                    oldest = min(self._chats, key=lambda other: self._chats[other].last_call)
                    if now - self._chats[oldest].last_call < SILENT_SECONDS:
                        raise Busy(reason="limit_reached")
                    silent = self._chats.pop(oldest)
                self._chats[chat] = _Chat(*self._open_chat(chat), now)
            known = self._chats[chat]
            known.last_call = now
        if silent is not None:
            _end(silent)
        return known.context

    def _drop_from_others(self, chat: str, names: list[str]) -> None:
        """Forget these agents in every other chat. The board has just given them to this one."""
        with self._lock:
            others = [known.context for other, known in self._chats.items() if other != chat]
        for context in others:
            with context.map_lock:
                for name in names:
                    context.bindings.pop(name, None)


def _drop_ended(context: ToolContext, name: object, handle: object) -> None:
    """Forget this chat's older session of the agent once the board has replaced it, so that a newer one can be bound."""
    with context.map_lock:
        binding = context.bindings.get(name) if isinstance(name, str) else None
    if binding is None or binding.session.handle == handle:
        return
    try:
        context.client.request(binding.session, "GET", "/whoami", {})
    except BoardError as error:
        if error.code in _ENDED:
            with context.map_lock:
                if context.bindings.get(binding.session.name) is binding:
                    del context.bindings[binding.session.name]
    except OSError:
        return  # The join itself says what is wrong.


def _end(known: _Chat) -> None:
    # The board forgets a connection by itself when this does not reach it.
    with suppress(BoardError, OSError):
        known.close()


def open_contexts(paths: Paths, env: Mapping[str, str]) -> ChatContexts:
    """Prepare for the chats of the project in the working directory."""
    cwd = str(Path.cwd())
    try:
        repo = Repository.inspect(cwd)
        root, git_dir = repo.root, repo.git_dir
    except NotGitRoot:
        root = git_dir = ""
    inherited = cli_opencode.chat_id(env)

    def open_chat(chat: str) -> Opened:
        client = StdioClient(paths, {cli_opencode.CHAT_VARIABLE: chat})
        context = ToolContext(client, cwd, root, git_dir, "opencode", connection_id=client.connection_id,
                              opencode_chat=chat, inherited_chat=inherited)
        return context, client.close

    return ChatContexts(open_chat)
