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

NOT_FOUND = "The OpenCode program was not found."
# The board gives one reason for a program that is missing and for one that it refuses. The command line can tell them apart.
REFUSED = "It is there, but other users of this computer can change it, its folder or opencode-path."
# Why wake waits for this chat now, and what ends that. The reasons come from the board's last look.
WAITS = {
    "opencode_stopped": "OpenCode is not running. Open it and the wake is sent.",
    "opencode_missing": f"{NOT_FOUND} Write its path in BOARD_HOME/opencode-path.",
    "opencode_guard": "This computer cannot stop the OpenCode command from starting OpenCode. Wake is off for it.",
    "opencode_version": "This OpenCode version is not supported.",
    "opencode_not_local": "OpenCode accepts connections from other computers. Set it back to this computer only.",
    "opencode_unclear": "The board could not read this chat or its project folder. It looks again in a few minutes.",
    "opencode_busy": "The board still waited for OpenCode, so the confirmation was not sent. Enable wake again in the chat.",
    "opencode_archived": "That chat is archived. Restore it to wake it.",
    "opencode_moved": "That chat now works in another project. Move it back or enable wake again.",
    "opencode_gone": "That chat no longer exists. Enable wake again.",
    "interrupted": "The chat was interrupted. Write in it to let wakes through.",
    "interrupted_running": "The chat runs again. The wake goes out when this turn ends.",
    "interrupted_asks": "The chat waits for an answer or a permission in OpenCode. Give it there, and the wake goes out when that turn ends.",
    "interrupted_unconfirmed": "The chat ran again, so the confirmation was not sent. When that turn has ended, enable wake again in the chat.",
    "revert": "Finish or undo the revert in OpenCode.",
    "notice_unknown": "The last wake cannot be found in the chat. Write in the chat, or enable wake again.",
}
# Nothing repeats a confirmation that was not sent, so there the words say how to get another one.
_NOT_CONFIRMED = {
    "opencode_stopped": "OpenCode is not running, so the confirmation was not sent. Open it, then enable wake again in the chat.",
    "opencode_missing": f"{NOT_FOUND} Write its path in BOARD_HOME/opencode-path, then enable wake again in the chat.",
    "opencode_version": "This OpenCode version is not supported. Update OpenCode, then enable wake again in the chat.",
    "opencode_not_local": "OpenCode accepts connections from other computers. Set it back to this computer only, then enable wake again "
                          "in the chat.",
    "opencode_unclear": "The board could not read this chat or its project folder, so the confirmation was not sent. "
                        "Enable wake again in the chat.",
    "opencode_archived": "That chat is archived. Restore it, and enable wake again in the chat.",
    "opencode_moved": "That chat now works in another project. Move it back, then enable wake again in the chat.",
    "interrupted": "The chat was interrupted. Write in it. When that turn has ended, enable wake again in the chat.",
    "revert": "Finish or undo the revert in OpenCode, and enable wake again in the chat.",
}
_UNSENT = "unsent_"
_WORDS = WAITS | {_UNSENT + reason: words for reason, words in _NOT_CONFIRMED.items()}


def not_confirmed(reason: str) -> str:
    """Return the code of `waits` for a reason that kept a confirmation back."""
    return _UNSENT + reason if reason in _NOT_CONFIRMED else reason


def waits(code: str | None) -> str | None:
    """Say why wake waits for a chat and what ends that, or nothing for a code that is not about OpenCode."""
    return _WORDS.get(code or "")


def chat_id(env: Mapping[str, str]) -> str | None:
    """Return the chat id that OpenCode set for this shell, if it has the right form."""
    value = env.get(CHAT_VARIABLE, "")
    return value if OPENCODE_CHAT.fullmatch(value) else None


def chat_for(kind: object, env: Mapping[str, str]) -> str | None:
    """Return the chat to name for an agent of this kind. An agent of another tool never names one."""
    return chat_id(env) if kind == "opencode" else None


def required_chat_id(env: Mapping[str, str]) -> str:
    """Return this shell's chat id, or refuse."""
    chat = chat_id(env)
    if chat is None:
        raise InvalidTransition(reason="opencode_no_chat")
    return chat


def not_its_chat(agent: object, chat: str | None) -> str | None:
    """Say how an agent of another chat gets here. ``chat`` is the caller's own, whole, because the owner must type it."""
    if not isinstance(agent, str) or chat is None:
        return None
    return (f"identity_conflict: {agent} does not belong to this OpenCode chat, so nothing changed. "
            f"Fix: To move it here, show your owner this line: board wake move {agent} --to {chat}")


def family_chat(details: Mapping[str, object]) -> str | None:
    """Name both agents when the owner chose the chat of the agent's own parent or helper."""
    agent, other = details.get("name"), details.get("other")
    if not isinstance(agent, str) or not isinstance(other, str):
        return None
    return (f"invalid_transition: {agent} cannot move to that chat, because it is the chat of {other}. A helper and its parent "
            "each need a chat of their own. Fix: Choose another chat and run this again.")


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
