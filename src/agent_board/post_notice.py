"""The words that tell the author of a post which mentioned agents are not listening."""

from collections.abc import Sequence


def _sentence(names: Sequence[str]) -> str:
    verb = "is" if len(names) == 1 else "are"
    return f"{', '.join(names)} {verb} not listening now. A post does not wake a chat; for a tracked request use"


def line(reply: dict[str, object]) -> str:
    """Return the notice for the CLI on its own line, or nothing."""
    from .cli import _line, _text
    from .client import InvalidResponse

    raw = reply.get("not_listening", [])
    if not isinstance(raw, list):
        raise InvalidResponse()
    if not raw:
        return ""
    names = [_line(name) for name in raw]
    target = "@" + (names[0] if len(names) == 1 else "NAME")
    return f"\n{_sentence(names)}: board ask {_line(_text(reply, 'task_id'))} {target} \"QUESTION\""


def tool_line(names: Sequence[str], task: str) -> str:
    """Return the same notice with the MCP tool that asks."""
    target = names[0] if len(names) == 1 else "NAME"
    return f"{_sentence(names)} board_ask with task {task} and target {target}."
