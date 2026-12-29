"""``board wake move`` in the owner's terminal: show both chats, ask, then move the agent."""

import argparse

from . import cli_owner
from .cli_pickup import OwnerStopped, _field, _line, _record, _text
from .errors import NotFound
from .paths import Paths


class _MoveNotConfirmed(OwnerStopped):
    """The owner did not type the agent's name."""

    code = "wake_move_not_confirmed"
    hint = "Nothing was moved. To move it, run the command again and type the agent's name exactly as shown."


class _MoveUnknown(OwnerStopped):
    """The board has no agent of that name."""

    code = "wake_move_unknown"
    hint = "No agent has that name. Check it with board who."


def _chat(shown: object) -> list[str]:
    """Describe one chat in one or two lines."""
    if shown is None:
        return ["no chat yet"]
    chat = _record(shown)
    thread = _line(_text(chat, "thread"))
    if "unread" in chat:
        return [f"a chat that {'no longer exists' if chat['unread'] == 'opencode_gone' else 'cannot be read now'} ({thread})"]
    title = _line(_text(chat, "title")).replace('"', "'")  # Only the real end of the title looks like one.
    return [f'"{title}" ({thread})', f"        Folder: {_line(_text(chat, 'folder'))}"]


def _question(shown: dict[str, object]) -> str:
    agent = _line(_text(shown, "agent"))
    old, new = _chat(_field(shown, "from")), _chat(_field(shown, "to"))
    return "\n".join([
        f"Move {agent} to another OpenCode chat",
        f"  From: {old[0]}", *old[1:],
        f"  To:   {new[0]}", *new[1:],
        "Check that the new chat is the one you mean.",
        "Wake for this agent ends. If the new chat should be woken, it must ask again and you must approve it again.",
        "A turn that was already sent to the old chat can still finish.",
        "The old chat can still act for the agent until the new chat resumes it.",
        "Open tasks stay with the agent.",
        f"Type {agent} to move it: ",
    ])


def move_as_owner(args: argparse.Namespace, paths: Paths, selected: str | None) -> tuple[dict[str, object], str]:
    """Show the agent's chat and the new one, and move the agent once the owner types its name."""
    def send(request: str | None = None) -> dict[str, object]:
        return cli_owner.owner_operation(paths, selected, lambda client: client.request(
            "POST", "/owner/wake/move", agent=args.name, to=args.to, request=request,
        ))

    try:
        shown = send()
    except NotFound:
        raise _MoveUnknown() from None
    if cli_owner.typed_answer(_question(shown)) != _text(shown, "agent"):
        raise _MoveNotConfirmed()
    result = send(_text(shown, "request"))
    agent, thread = _line(_text(result, "agent")), _line(_text(result, "thread"))
    return result, f"{agent} moved to OpenCode chat {thread}. Its wake is off. Now resume it in that chat, as it tried before."
