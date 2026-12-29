"""Tell an agent that has just joined how to stay reachable once its turn ends.

The texts are read at every join, so each is at most three lines. Change a tool's line here when
the board learns to wake it.
"""

from contextlib import suppress
from pathlib import Path
import sys
from time import monotonic
from typing import TYPE_CHECKING

from .cli_pickup import wake_text
from .client import Client
from .errors import BoardError
from .store_identity import Session

if TYPE_CHECKING:
    from .cli import _Output
    from .window import WindowInfo


_UNREACHABLE = "You cannot be reached once your turn ends"
_LISTEN = "If your app reports finished commands, keep one board listen --timeout 60m running in the background."
# Grok may run a loop in a separate helper run that cannot see the chat, so the line stands on its own.
_GROK_LOOP = (
    "Grok Build, for your owner to paste once: /loop 30m Check whether an Agent Board listener for {name} is running. "
    "If it is, do nothing. If not, and you are the chat that joined as {name}, read what is waiting and start one "
    "board listen --timeout 60m in the background; otherwise start nothing and tell that chat to."
)
_NOTES = {
    "claude": (f"{_UNREACHABLE} unless wake is on.\n"
               "In a Claude Code terminal, run board wake channel-setup and get approval.\n"
               f"Elsewhere: {_LISTEN}"),
    "codex": (f"{_UNREACHABLE} unless wake is on.\n"
              "Enable it with board wake enable --codex-thread UUID and get approval."),
    "cursor": f"{_UNREACHABLE}.\n{_LISTEN}\n{_GROK_LOOP}",
    "opencode": (f"{_UNREACHABLE} unless wake is on (macOS only).\n"
                 "In this chat, run board wake enable --opencode. Your owner approves it in their own terminal.\n"
                 f"Without wake: {_LISTEN}"),
    "other": f"{_UNREACHABLE}.\n{_LISTEN}",
}
# The same steps for an agent that uses the board tools.
_TOOL_NOTES = {
    "claude": (f"{_UNREACHABLE} unless wake is on.\n"
               "In a Claude Code terminal, call board_wake_enable for the setup steps and get approval.\n"
               f"Elsewhere: {_LISTEN}"),
    "codex": (f"{_UNREACHABLE} unless wake is on.\n"
              "Enable it with board_wake_enable and get approval."),
    "opencode": (f"{_UNREACHABLE} unless wake is on (macOS only).\n"
                 "In this chat, call board_wake_enable. Your owner approves it in their own terminal.\n"
                 f"Without wake: {_LISTEN}"),
}
_ON = ("Wake is on for this chat: once your turn ends, waiting work starts the next one.\n"
       "Do not enable it again, and run no listener of your own.")
_WAITS = "Wake is set up for this chat, but the board cannot wake you now."


def note(kind: str, name: str, *, tools: bool = False, wake: dict[str, object] | None = None) -> str:
    """Return the lines for one kind of tool, with the agent's name filled in.

    ``tools`` says that the agent reads it from a board tool. ``wake`` is the board's answer about the agent's own wake.
    """
    if wake is not None and (in_force := _in_force(wake)) is not None:
        return in_force
    kind = "cursor" if kind == "grok" else kind
    text = _TOOL_NOTES.get(kind) if tools else None
    return (text or _NOTES.get(kind, _NOTES["other"])).replace("{name}", name)


def _in_force(wake: dict[str, object]) -> str | None:
    """Say what a verified wake does now, or None when there is none."""
    if wake.get("binding_state") != "ready":
        return None
    if wake.get("wake") == "verified":
        return _ON
    try:
        # Paused pairs would follow on lines of their own.
        return f"{_WAITS}\n{wake_text('show', wake).splitlines()[0]}"
    except (BoardError, IndexError):
        return None


def after_join(output: "_Output", socket: Path, session: Session, window: "WindowInfo | None", resumed: str | None) -> None:
    """Print the note after a text join or resume. A helper gets none: its parent runs it.

    An ordinary join knows its kind from the window. A resume asks the board, which also names helpers.
    """
    if output.as_json:
        return
    kind = window.kind if window is not None else None
    wake = None
    if resumed is not None:
        client, ends = Client(socket, session), monotonic() + 1.0
        try:
            identity = client.request("GET", "/whoami", deadline=ends)
        except BoardError:
            return  # The resume already succeeded.
        named = identity.get("kind")
        kind = named if identity.get("joined_by") is None and isinstance(named, str) else None
        if kind is not None:
            with suppress(BoardError):
                wake = client.request("GET", "/wake", deadline=ends)
    if kind is not None:
        output.show({}, note(kind, session.name, wake=wake), stream=sys.stderr)
