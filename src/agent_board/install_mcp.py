"""Write and remove the ``agent-board`` MCP server entry in each app's user config.

Edits are textual so every byte outside the entry is kept. An entry is only ever
added when absent, and only entries listed in the ownership record are removed.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import tempfile
import tomllib
from typing import Literal

from .errors import InvalidInput

APPS = ("claude", "codex", "grok")
SERVER_NAME = "agent-board"
_COMMAND = "board"
_ARGS = ["mcp"]
_JSON_ENTRY = {
    "claude": {"type": "stdio", "command": _COMMAND, "args": _ARGS},
    "grok": {"command": _COMMAND, "args": _ARGS},
}
_TOML_ENTRY = {"command": _COMMAND, "args": _ARGS}
_TOML_BLOCK = f'[mcp_servers.{SERVER_NAME}]\ncommand = "{_COMMAND}"\nargs = ["mcp"]\n'
_USER_CONFIG = {"claude": ".claude.json", "codex": ".codex/config.toml", "grok": ".cursor/mcp.json"}
_PROJECT_CONFIG = {"claude": ".mcp.json", "codex": ".codex/config.toml", "grok": ".cursor/mcp.json"}
_HINTS = {
    "claude": "Claude Code asks you to approve the agent-board server on first use; to skip per-call prompts allow mcp__agent-board in its permissions.",
    "codex": "Codex asks before running tools from a new server; approve agent-board, and expect the same prompt in headless runs.",
    "grok": "Approve the agent-board server in Grok Build or Cursor (Settings, MCP) and allow its tool calls.",
}
_Action = Literal["added", "would add", "kept", "skipped", "removed", "would remove"]
_WHITESPACE = " \t\r\n"


@dataclass(frozen=True)
class McpChange:
    """The outcome for one app's config file."""

    app: str
    path: Path
    action: _Action
    note: str = ""
    preview: str = ""
    hint: str = ""

    def text(self) -> str:
        """Render the action, the note and the preview or approval step."""
        suffix = f". {self.note}" if self.note else ""
        lines = [f"MCP {self.app}: {self.action.capitalize()} {self.path}{suffix}"]
        if self.action == "would add" and self.preview:
            lines.append(self.preview)
        if self.action in ("added", "would add") and self.hint:
            lines.append(self.hint)
        return "\n".join(lines)

    def json(self) -> dict[str, object]:
        """Render the same facts for ``--json``."""
        return {"app": self.app, "path": str(self.path), "action": self.action, "note": self.note, "hint": self.hint}


class _Unsafe(Exception):
    """The file cannot be edited without risking its content."""


def _atomic_write(path: Path, data: bytes) -> None:
    target = Path(os.path.realpath(path))
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o600
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _skip(text: str, index: int) -> int:
    while index < len(text) and text[index] in _WHITESPACE:
        index += 1
    return index


def _members(text: str, start: int) -> tuple[list[tuple[str, int, int, int]], int]:
    """List ``(key, key_start, value_start, value_end)`` of the object at ``start`` and its closing index."""
    decoder = json.JSONDecoder()
    members: list[tuple[str, int, int, int]] = []
    index = _skip(text, start + 1)
    while text[index] != "}":
        key, after_key = decoder.raw_decode(text, index)
        colon = _skip(text, after_key)
        value_start = _skip(text, colon + 1)
        _, value_end = decoder.raw_decode(text, value_start)
        members.append((key, index, value_start, value_end))
        index = _skip(text, value_end)
        if text[index] == ",":
            index = _skip(text, index + 1)
    return members, index


def _line_indent(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    line = text[start:index]
    return line[: len(line) - len(line.lstrip(" \t"))]


def _render(key: str, value: object, inner: str, unit: str) -> str:
    body = json.dumps(value, indent=unit).replace("\n", "\n" + inner)
    return f"{json.dumps(key)}: {body}"


def _insert_member(text: str, start: int, key: str, value: object) -> str:
    members, close = _members(text, start)
    outer = _line_indent(text, start)
    multiline = "\n" in text[start:close]
    if members and not multiline:
        end = members[-1][3]
        return f"{text[:end]}, {json.dumps(key)}: {json.dumps(value)}{text[end:]}"
    inner, unit = outer + "  ", "  "
    if members:
        inner = _line_indent(text, members[0][1])
        unit = inner[len(outer):] if inner.startswith(outer) and inner != outer else "  "
        end = members[-1][3]
        return f"{text[:end]},\n{inner}{_render(key, value, inner, unit)}{text[end:]}"
    return f"{text[:start + 1]}\n{inner}{_render(key, value, inner, unit)}\n{outer}{text[close:]}"


def _with_json_entry(text: str, entry: Mapping[str, object]) -> str:
    if not text.strip():
        return json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2) + "\n"
    top = _skip(text, 0)
    members = {key: (value_start) for key, _, value_start, _ in _members(text, top)[0]}
    if "mcpServers" in members:
        return _insert_member(text, members["mcpServers"], SERVER_NAME, entry)
    return _insert_member(text, top, "mcpServers", {SERVER_NAME: entry})


def _without_json_entry(text: str) -> str:
    top = _skip(text, 0)
    members, _ = _members(text, top)
    servers = [value_start for key, _, value_start, _ in members if key == "mcpServers"][-1]
    entries, close = _members(text, servers)
    matches = [index for index, member in enumerate(entries) if member[0] == SERVER_NAME]
    index = matches[-1]
    if len(entries) == 1:
        return text[: servers + 1] + text[close:]
    if index == len(entries) - 1:
        return text[: entries[index - 1][3]] + text[entries[index][3]:]
    return text[: entries[index][1]] + text[entries[index + 1][1]:]


def _with_toml_entry(text: str) -> tuple[str, str]:
    if not text:
        return _TOML_BLOCK, _TOML_BLOCK
    gap = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + gap + _TOML_BLOCK, gap + _TOML_BLOCK


def _servers(app: str, data: dict[str, object]) -> object:
    return data.get("mcp_servers" if app == "codex" else "mcpServers", {})


def _parse(app: str, text: str) -> dict[str, object]:
    try:
        data = tomllib.loads(text) if app == "codex" else (json.loads(text) if text.strip() else {})
    except (ValueError, RecursionError) as error:
        raise _Unsafe("The file could not be parsed, so it was left untouched.") from error
    if not isinstance(data, dict) or not isinstance(_servers(app, data), dict):
        raise _Unsafe("The file does not have the expected MCP server table, so it was left untouched.")
    return data


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError as error:
        raise _Unsafe("The file is not UTF-8, so it was left untouched.") from error


def _load_record(record: Path) -> list[dict[str, object]]:
    try:
        entries = json.loads(record.read_text()).get("entries", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []


def _save_record(record: Path, entries: list[dict[str, object]]) -> None:
    if entries:
        _atomic_write(record, (json.dumps({"version": 1, "entries": entries}, indent=2) + "\n").encode())
    else:
        record.unlink(missing_ok=True)


def _owned(entries: list[dict[str, object]], app: str, path: Path) -> dict[str, object] | None:
    return next((item for item in entries if item.get("app") == app and item.get("path") == str(path)), None)


def _shadows(app: str, data: dict[str, object], project: Path | None) -> list[str]:
    notes = []
    if app == "claude":
        projects = data.get("projects")
        count = sum(
            1 for value in (projects.values() if isinstance(projects, dict) else ())
            if isinstance(value, dict) and isinstance(value.get("mcpServers"), dict) and SERVER_NAME in value["mcpServers"]
        )
        if count:
            notes.append(f"{count} per-project entry named {SERVER_NAME} in the Claude config would shadow the user entry")
    if project is not None:
        relative = _PROJECT_CONFIG[app]
        try:
            other = _parse(app, _read(project / relative))
        except _Unsafe:
            return notes
        if SERVER_NAME in _servers(app, other):  # type: ignore[operator]
            notes.append(f"{relative} in this project names {SERVER_NAME} and would shadow the user entry")
            if app == "codex":
                notes.append("Codex reads project config only in a trusted folder")
    return notes


def _existing_note(app: str, existing: object, owned: dict[str, object] | None) -> str:
    expected = _TOML_ENTRY if app == "codex" else _JSON_ENTRY[app]
    if owned is not None and existing == expected:
        return "Already installed by the board."
    args = existing.get("args") if isinstance(existing, dict) else None
    if isinstance(args, list) and "wake" in args:
        return "An entry with this name is the wake channel entry, not written by the board; it was left alone (the same name serves both once merged)."
    return "An entry named agent-board exists that was not written by the board; it was left alone."



def _json_preview() -> dict[str, str]:
    return {app: json.dumps({SERVER_NAME: entry}, indent=2) for app, entry in _JSON_ENTRY.items()}


def _add(app: str, home: Path, record: Path, project: Path | None, dry_run: bool) -> McpChange:
    path = home / _USER_CONFIG[app]
    hint = _HINTS[app]
    try:
        text = _read(path)
        data = _parse(app, text)
        notes = _shadows(app, data, project)
        existing = _servers(app, data).get(SERVER_NAME)  # type: ignore[attr-defined]
        entries = _load_record(record)
        if existing is not None:
            notes.insert(0, _existing_note(app, existing, _owned(entries, app, path)))
            return McpChange(app, path, "kept", " ".join(notes))
        if app == "codex":
            new, written = _with_toml_entry(text)
            record_item: dict[str, object] = {"app": app, "path": str(path), "text": written}
        else:
            new, written = _with_json_entry(text, _JSON_ENTRY[app]), ""
            record_item = {"app": app, "path": str(path), "entry": _JSON_ENTRY[app]}
        expected = _parse(app, new)
        if _servers(app, expected).get(SERVER_NAME) != (_TOML_ENTRY if app == "codex" else _JSON_ENTRY[app]):  # type: ignore[attr-defined]
            raise _Unsafe("The entry could not be added safely, so the file was left untouched.")
    except _Unsafe as error:
        return McpChange(app, path, "skipped", str(error))
    preview = _TOML_BLOCK if app == "codex" else _json_preview()[app]
    note = " ".join(notes)
    if dry_run:
        return McpChange(app, path, "would add", note, preview, hint)
    _save_record(record, [*entries, record_item])
    try:
        _atomic_write(path, new.encode())
    except BaseException:
        _save_record(record, entries)
        raise
    return McpChange(app, path, "added", note, preview, hint)


def configure(
    apps: Sequence[str], *, home: Path, record: Path, project: Path | None = None, dry_run: bool = False,
) -> tuple[McpChange, ...]:
    """Add the entry to each chosen app's user config, never replacing an existing one."""
    for app in apps:
        if app not in APPS:
            raise InvalidInput(f"unknown app {app!r}")
    return tuple(_add(app, home, record, project, dry_run) for app in dict.fromkeys(apps))


def _drop(app: str, text: str, item: dict[str, object]) -> str | None:
    """Return the text without the recorded entry, or ``None`` when it was changed since."""
    data = _parse(app, text)
    if app == "codex":
        block = item.get("text")
        if not isinstance(block, str) or text.count(block) != 1 or _servers(app, data).get(SERVER_NAME) != _TOML_ENTRY:  # type: ignore[attr-defined]
            return None
        return text.replace(block, "", 1)
    if _servers(app, data).get(SERVER_NAME) != item.get("entry"):  # type: ignore[attr-defined]
        return None
    return _without_json_entry(text)


def _remove_one(item: dict[str, object], dry_run: bool) -> McpChange:
    app, path = str(item.get("app")), Path(str(item.get("path")))
    if app not in APPS:
        return McpChange(app, path, "kept", "Unknown app in the ownership record.")
    try:
        text = _read(path)
        if not text:
            return McpChange(app, path, "kept", "The config file is gone or empty; nothing to remove.")
        new = _drop(app, text, item)
    except _Unsafe as error:
        return McpChange(app, path, "kept", str(error))
    if new is None:
        return McpChange(app, path, "kept", "The entry was changed since the board wrote it, so it was left alone.")
    if dry_run:
        return McpChange(app, path, "would remove")
    _atomic_write(path, new.encode())
    return McpChange(app, path, "removed")


def remove(*, record: Path, dry_run: bool = False) -> tuple[McpChange, ...]:
    """Remove the entries the ownership record lists, if they are still exactly as written."""
    entries = _load_record(record)
    changes = tuple(_remove_one(item, dry_run) for item in entries)
    if not dry_run and entries:
        _save_record(record, [])
    return changes


def record_path(board_home: Path) -> Path:
    """Where the ownership record lives inside the board's own data directory."""
    return board_home / "mcp-entries.json"
