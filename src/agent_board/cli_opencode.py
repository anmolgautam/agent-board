"""What an OpenCode agent's shell says about its own chat, and the texts that only this chat needs."""

from collections.abc import Mapping
import os
import subprocess

from .errors import InvalidTransition
from .wake_methods import OPENCODE_CHAT

CHAT_VARIABLE = "OPENCODE_SESSION_ID"
_MAX_PIDS = 8
_WARNING = (
    "Check that this is the chat you mean.",
    "Notices appear in it labelled Agent Board. Each one can start a paid model turn,",
    "also when no OpenCode window is open.",
    "WARNING: OpenCode runs every command without asking, unless you set its permissions.",
    "A woken chat then works alone with full rights on this Mac.",
)


def chat_id(env: Mapping[str, str]) -> str | None:
    """Return the chat id that OpenCode set for this shell, if it has the right form."""
    value = env.get(CHAT_VARIABLE, "")
    return value if OPENCODE_CHAT.fullmatch(value) else None


def required_chat_id(env: Mapping[str, str]) -> str:
    """Return this shell's chat id, or refuse."""
    chat = chat_id(env)
    if chat is None:
        raise InvalidTransition(reason="opencode_no_chat")
    return chat


def process_ids() -> list[int]:
    """Return the programs above this command, nearest first. A chat's own OpenCode service is one of them."""
    parent = os.getppid()
    try:
        listed = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=5, check=True).stdout
        parents = {int(pid): int(above) for pid, above in (line.split() for line in listed.splitlines())}
    except (OSError, ValueError, subprocess.SubprocessError):
        return [parent]
    found = [parent]
    while len(found) < _MAX_PIDS and (above := parents.get(found[-1], 0)) > 1 and above not in found:
        found.append(above)
    return found


def show_owner(agent: str, thread: str) -> str:
    """Tell the agent what to show its owner. ``thread`` is the shortened chat id."""
    return f"\nThis chat ends in {thread[-4:]}. Show your owner these four characters.\n{owner_command(agent)}"


def owner_command(agent: str) -> str:
    """Name the one way to approve this request."""
    return f"The owner runs board wake approve {agent} in their own terminal."


def question(title: str, thread: str, folder: str) -> tuple[list[str], list[str]]:
    """Return the lines that name the chat, and the warning below them."""
    quoted = title.replace('"', "'")  # Only the real end of the title looks like one.
    return [f'  Wakes: OpenCode chat "{quoted}" ({thread})', f"  Folder: {folder}"], list(_WARNING)
