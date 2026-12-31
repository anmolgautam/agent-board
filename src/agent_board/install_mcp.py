"""Write and remove the ``agent-board`` MCP server entry in each app's user config.

Edits are textual so every byte outside the entry is kept. An entry is only ever
added when no ``agent-board`` key exists, and only entries listed in the ownership
record are removed. Every proposed file is parsed and compared with the original
before it is written, and a file that changed in the meantime is never replaced.

``CLAUDE_CONFIG_DIR`` and ``CODEX_HOME`` move the file those tools read, so a set
variable chooses the target, and one that names no existing folder refuses that app.

Known limits: ownership is judged by the file's bytes alone, so a byte-for-byte backup restored over a
file the board edited looks like the board's own write. The last path and byte checks sit just before
the rename, but no portable call makes them atomic with it, so a change in that instant is not seen.
"""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from copy import deepcopy
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from shutil import which
import stat
import sys
import tempfile
from time import monotonic, sleep
import tomllib
from typing import Literal

from .errors import InvalidInput
from .paths import Paths

APPS = ("claude", "codex", "grok")
_ALIASES = {"cursor": "grok"}
CHOICES = (*APPS, *_ALIASES)
SERVER_NAME = "agent-board"
HOSTS = ("codex", "opencode")
_COMMAND = "board"
_ARGS = ["mcp"]
_JSON_ENTRY = {
    "claude": {"type": "stdio", "command": _COMMAND, "args": _ARGS},
    "grok": {"command": _COMMAND, "args": _ARGS},
}
# The words after "board" in Codex's entry. The entry, its text and the help for an inline table all come from here.
_CODEX_ARGS = ["mcp"]
_TOML_ENTRY = {"command": _COMMAND, "args": _CODEX_ARGS}
_TOML_BLOCK = f'[mcp_servers.{SERVER_NAME}]\ncommand = "{_COMMAND}"\nargs = {json.dumps(_CODEX_ARGS)}\n'
_INLINE_SERVERS = re.compile(r"(?m)^[ \t]*mcp_servers[ \t]*=")
_USER_CONFIG = {"claude": ".claude.json", "codex": ".codex/config.toml", "grok": ".cursor/mcp.json"}
# The variable that moves a tool's config folder, and the file's name inside it. Cursor documents none.
_CONFIG_DIRS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude.json"), "codex": ("CODEX_HOME", "config.toml")}
_PROJECT_CONFIG = {"claude": ".mcp.json", "codex": ".codex/config.toml", "grok": ".cursor/mcp.json"}
_HINTS = {
    "claude": "Claude Code asks you to approve the agent-board server on first use; to skip per-call prompts allow mcp__agent-board in its permissions.",
    "codex": "Codex asks before running tools from a new server; approve agent-board, and expect the same prompt in headless runs.",
    "grok": "Approve the agent-board server in Grok Build or Cursor (Settings, MCP) and allow its tool calls.",
}
_Action = Literal["added", "would add", "kept", "skipped", "removed", "would remove"]
# Whether the app has the board tools. "foreign" is an entry with our name that starts something else.
_State = Literal["on", "off", "foreign", "unknown"]
_WHITESPACE = " \t\r\n"
_LOCK_SECONDS = 10.0
_MAX_BACKUPS = 100


def canonical(app: str) -> str:
    """Return the app's own name for a name that is accepted for it."""
    return _ALIASES.get(app, app)


def printable(name: str) -> str:
    """Show a name from a settings file without what could steer the terminal."""
    return "".join(character if character.isprintable() else "?" for character in name)[:80]


def _tilde(path: Path, home: Path | None) -> str:
    if home is not None:
        try:
            return "~/" + path.relative_to(home).as_posix()
        except ValueError:
            pass
    return str(path)


@dataclass(frozen=True)
class McpChange:
    """The outcome for one app's config file."""

    app: str
    path: Path
    action: _Action
    note: str = ""
    preview: str = ""
    hint: str = ""
    home: Path | None = None
    code: str = ""
    backup: str = ""
    state: _State = "unknown"
    entry: str = SERVER_NAME
    # What a foreign entry does instead, and the places that hide the user's entry. Both are ready to show.
    foreign: str = ""
    hidden: tuple[str, ...] = ()
    # What happened to the file, where the action and the path alone would say something else.
    told: str = ""

    @property
    def shown(self) -> str:
        """The path with the home directory shortened to ``~``."""
        return _tilde(self.path, self.home)

    def text(self) -> str:
        """Render the action, the note and the preview or approval step."""
        suffix = f". {self.note}" if self.note else ""
        lines = [f"MCP {self.app}: {self.told or f'{self.action.capitalize()} {self.shown}{suffix}'}"]
        if self.action in ("would add", "skipped") and self.preview:
            lines.append(self.preview)
        if self.action in ("added", "would add") and self.hint:
            lines.append(self.hint)
        return "\n".join(lines)

    def json(self) -> dict[str, object]:
        """Render the same facts for ``--json``."""
        return {
            "app": self.app, "path": self.shown, "action": self.action, "note": self.note, "hint": self.hint,
            "code": self.code, "backup": self.backup, "state": self.state,
        }


class _Unsafe(Exception):
    """The file cannot be edited without risking its content; ``code`` names the refusal when it has one."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


_NOT_REGULAR = "The path is not a regular file, so it was left untouched."
_MOVED = "config_moved"
_UNSETTLED = "intent_unsettled"


@dataclass(frozen=True)
class _Snapshot:
    path: str
    resolved: str
    raw: bytes | None

    @property
    def text(self) -> str:
        if self.raw is None:
            return ""
        try:
            return self.raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise _Unsafe("The file is not UTF-8, so it was left untouched.") from error


def _read_regular(path: str) -> bytes | None:
    """Read a regular file through one non-blocking open; ``None`` when it does not exist.

    The type is checked by ``stat`` before the open (a FIFO or device is never opened) and again on the open
    descriptor, so one swapped in between is never read either (a read of a FIFO can block forever while the
    installer lock is held). The descriptor is closed on every refusal.
    """
    try:
        kind = os.stat(path).st_mode
    except FileNotFoundError:
        return None
    _check_kind(kind)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ENXIO:
            raise _Unsafe(_NOT_REGULAR) from error
        raise
    try:
        _check_kind(os.fstat(descriptor).st_mode)
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read()


def _check_kind(kind: int) -> None:
    """Refuse anything that is not a regular file; a directory keeps its own error."""
    if stat.S_ISDIR(kind):
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR))
    if not stat.S_ISREG(kind):
        raise _Unsafe(_NOT_REGULAR)


def _snapshot(path: Path) -> _Snapshot:
    resolved = os.path.realpath(path)
    return _Snapshot(str(path), resolved, _read_regular(resolved))


def _digest(raw: bytes | None) -> str:
    return "none" if raw is None else hashlib.sha256(raw).hexdigest()


def _write_checked(before: _Snapshot, data: bytes) -> None:
    """Write ``data`` to the verified referent, unless the file differs from ``before`` just before the swap.

    The temporary file is written and synced first so the checks sit right next to the rename. The path
    must still resolve to the referent that was read (a link repointed or replaced meanwhile is refused),
    and the referent must still hold the bytes that were read.
    """
    target = Path(before.resolved)
    mode = stat.S_IMODE(target.stat().st_mode) if before.raw is not None else 0o600
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        if os.path.realpath(before.path) != before.resolved:
            raise _Unsafe("The path now points to a different file than the board read, so nothing was changed.", _MOVED)
        if _read_regular(before.resolved) != before.raw:
            raise _Unsafe("The file changed while the board was working, so it was left untouched.")
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _delete_checked(before: _Snapshot) -> None:
    """Delete the referent, unless the path or its bytes differ from ``before`` just before the unlink."""
    if os.path.realpath(before.path) != before.resolved:
        raise _Unsafe("The path now points to a different file than the board read, so nothing was changed.", _MOVED)
    if _read_regular(before.resolved) != before.raw:
        raise _Unsafe("The file changed while the board was working, so it was left untouched.")
    Path(before.resolved).unlink()


def digest(path: Path) -> str:
    """Return a mark of the file's content, without the content. A missing file has a mark of its own."""
    try:
        return _digest(_read_regular(os.path.realpath(path)))
    except _Unsafe as error:
        return str(error)


def copies(path: Path) -> list[Path]:
    """List the copies of old settings beside this file."""
    return [copy for number in range(1, _MAX_BACKUPS + 1) if os.path.lexists(copy := _copy_name(path, number))]


def _copy_name(path: Path, number: int) -> Path:
    return path.with_name(f"{path.name}.agent-board-backup{'' if number == 1 else f'.{number}'}")


def _keep_backup(path: Path, raw: bytes) -> Path:
    """Copy the old settings into a new private file beside ``path`` and return that file.

    An earlier copy is never touched. The copy is complete and on the disk when this returns; a failure leaves none.
    """
    for number in range(1, _MAX_BACKUPS + 1):
        copy = _copy_name(path, number)
        try:
            descriptor = os.open(copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        try:
            with os.fdopen(descriptor, "wb", buffering=0) as stream:
                os.fchmod(descriptor, 0o600)
                rest = memoryview(raw)
                while rest:
                    written = stream.write(rest)
                    if not written:
                        raise OSError(errno.EIO, "the copy could not be written")
                    rest = rest[written:]
                os.fsync(descriptor)
                if os.fstat(descriptor).st_size != len(raw):
                    raise OSError(errno.EIO, "the copy is not complete")
        except BaseException:
            copy.unlink(missing_ok=True)
            raise
        return copy
    raise OSError(errno.EEXIST, f"there are already {_MAX_BACKUPS} copies")


@contextmanager
def _locked(record: Path) -> Iterator[None]:
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (record.parent / (record.name + ".lock")).open("a") as lock:
        deadline = monotonic() + _LOCK_SECONDS
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if monotonic() >= deadline:
                    raise _Unsafe("Another board command is changing these files; try again.") from None
                sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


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


def _render(key: str, value: object, inner: str, unit: str, newline: str) -> str:
    body = json.dumps(value, indent=unit).replace("\n", newline + inner)
    return f"{json.dumps(key)}: {body}"


def _insert_member(text: str, start: int, key: str, value: object) -> tuple[str, str]:
    """Insert a member; return the new text and the interior whitespace of an object that was empty."""
    members, close = _members(text, start)
    outer = _line_indent(text, start)
    newline = "\r\n" if "\r\n" in text else "\n"
    if members and "\n" not in text[start:close]:
        end = members[-1][3]
        return f"{text[:end]}, {json.dumps(key)}: {json.dumps(value)}{text[end:]}", ""
    inner, unit = outer + "  ", "  "
    if members:
        inner = _line_indent(text, members[0][1])
        unit = inner[len(outer):] if inner.startswith(outer) and inner != outer else "  "
        end = members[-1][3]
        return f"{text[:end]},{newline}{inner}{_render(key, value, inner, unit, newline)}{text[end:]}", ""
    pad = text[start + 1:close]
    fragment = f"{newline}{inner}{_render(key, value, inner, unit, newline)}"
    if "\n" not in pad:
        fragment += f"{newline}{outer}"
    return f"{text[:start + 1]}{fragment}{pad}{text[close:]}", pad


def _with_json_entry(text: str, entry: Mapping[str, object]) -> tuple[str, dict[str, object]]:
    """Insert the entry; the second value records how to undo it byte for byte."""
    if text and not text.strip():
        raise _Unsafe("The config holds only whitespace, so it was left untouched; delete it or add the entry by hand.")
    if not text:
        return json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2) + "\n", {"created": True}
    top = _skip(text, 0)
    members = {key: value_start for key, _, value_start, _ in _members(text, top)[0]}
    if "mcpServers" in members:
        new, pad = _insert_member(text, members["mcpServers"], SERVER_NAME, entry)
        return new, {"pad": pad}
    new, top_pad = _insert_member(text, top, "mcpServers", {SERVER_NAME: entry})
    return new, {"created": True, "top_pad": top_pad}


def _cut_member(text: str, start: int, key: str, pad: str) -> tuple[str, bool]:
    """Remove the last member named ``key`` from the object at ``start``; also say whether it left the object empty."""
    entries, close = _members(text, start)
    index = [i for i, member in enumerate(entries) if member[0] == key][-1]
    if len(entries) == 1:
        keep = pad if pad and text[:close].endswith(pad) else ""
        return text[: start + 1] + keep + text[close:], True
    if index == len(entries) - 1:
        return text[: entries[index - 1][3]] + text[entries[index][3]:], False
    return text[: entries[index][1]] + text[entries[index + 1][1]:], False


def _without_json_entry(text: str, item: dict[str, object]) -> str:
    top = _skip(text, 0)
    members, _ = _members(text, top)
    servers = [value_start for key, _, value_start, _ in members if key == "mcpServers"][-1]
    new, emptied = _cut_member(text, servers, SERVER_NAME, str(item.get("pad") or ""))
    if emptied and item.get("created"):
        return _cut_member(new, top, "mcpServers", str(item.get("top_pad") or ""))[0]
    return new


def _toml_block(text: str) -> tuple[str, str]:
    newline = "\r\n" if "\r\n" in text else "\n"
    block = _TOML_BLOCK.replace("\n", newline)
    if not text:
        return block, block
    gap = "" if text.endswith(newline * 2) else (newline if text.endswith("\n") else newline * 2)
    return text + gap + block, gap + block


def _key(app: str) -> str:
    return "mcp_servers" if app == "codex" else "mcpServers"


def _servers(app: str, data: dict[str, object]) -> dict[str, object]:
    servers = data.get(_key(app), {})
    return servers if isinstance(servers, dict) else {}


def _parse(app: str, text: str) -> dict[str, object]:
    try:
        data = tomllib.loads(text) if app == "codex" else (json.loads(text) if text.strip() else {})
    except (ValueError, RecursionError) as error:
        raise _Unsafe("The file could not be parsed, so it was left untouched.") from error
    if not isinstance(data, dict) or not isinstance(data.get(_key(app), {}), dict):
        raise _Unsafe("The file does not have the expected MCP server table, so it was left untouched.")
    return data


def _canon(app: str, data: dict[str, object], *, drop: bool = False) -> dict[str, object]:
    """Copy ``data``, optionally without our entry, treating an empty servers table as absent."""
    try:
        copy = deepcopy(data)
    except RecursionError as error:
        raise _Unsafe("The file is nested too deeply to check safely, so it was left untouched.") from error
    servers = copy.get(_key(app))
    if isinstance(servers, dict):
        if drop:
            servers.pop(SERVER_NAME, None)
        if not servers:
            del copy[_key(app)]
    return copy


def _load_record(record: Path) -> list[dict[str, object]]:
    """Read the ownership record; a record that exists but cannot be read fails closed."""
    try:
        data = _read_regular(str(record))
        if data is None:
            return []
        raw = data.decode("utf-8")
    except (OSError, _Unsafe, UnicodeDecodeError) as error:
        raise _Unsafe("The ownership record could not be read; nothing was changed.") from error
    try:
        entries = json.loads(raw)["entries"]
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise _Unsafe("The ownership record is unreadable; nothing was changed.") from error
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise _Unsafe("The ownership record is unreadable; nothing was changed.")
    return entries


def _save_record(record: Path, entries: list[dict[str, object]]) -> None:
    if entries:
        try:
            body = json.dumps({"version": 1, "entries": entries}, indent=2)
        except (RecursionError, ValueError) as error:
            raise _Unsafe("The ownership record could not be written; nothing was changed.") from error
        _write_checked(_snapshot(record), (body + "\n").encode())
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
            if isinstance(value, dict) and isinstance(value.get("mcpServers"), dict) and _in_the_way(value["mcpServers"])
        )
        if count:
            notes.append(f"{count} per-project entry named {SERVER_NAME} in the Claude config would shadow the user entry")
    if project is not None:
        relative = _PROJECT_CONFIG[app]
        try:
            other = _parse(app, _snapshot(project / relative).text)
        except (_Unsafe, OSError):
            return notes
        if _in_the_way(_servers(app, other)):
            notes.append(f"{relative} in this project names {SERVER_NAME} and would shadow the user entry")
            if app == "codex":
                notes.append("Codex reads project config only in a trusted folder")
    return notes


def _is_this_board(command: str) -> bool:
    """Whether a command is ``board`` as the app finds it, or the full path of the program that runs now."""
    if command == _COMMAND:
        return True
    if not os.path.isabs(command):
        return False
    for program in (which(_COMMAND), sys.argv[0]):
        with suppress(OSError, ValueError):
            if program and os.path.samefile(command, program):
                return True
    return False


def _serves_tools(args: object) -> bool:
    """Whether the program serves the board tools with these arguments. Its own parser decides."""
    # The parser takes its choices from this module.
    from .cli_parser import serves_tools

    return isinstance(args, list) and all(isinstance(arg, str) and "\0" not in arg for arg in args) and serves_tools(args)


def _reaches_this_board(env: Mapping[str, str]) -> bool:
    """Whether the program finds the board of this process when an entry adds these variables. The program's own paths decide."""
    try:
        return Paths().same_places(Paths({**os.environ, **env}))
    except (TypeError, ValueError):
        # A value that is no text, or that no path can hold.
        return False


def _instead(entry: object) -> str:
    """Say what an entry does instead of serving the tools of this board, or "" when it serves them.

    The words name a program by the first word of its command only. Arguments, addresses and variables can hold secrets.
    """
    command = entry.get("command") if isinstance(entry, dict) else None
    if not isinstance(entry, dict) or not isinstance(command, str) or not command.split():
        return "It starts no program."
    env = entry.get("env")
    env = env if isinstance(env, dict) else {}
    if command == _COMMAND and "PATH" in env and not _is_this_board(which(_COMMAND, path=str(env["PATH"])) or ""):
        return "Its PATH does not lead to this board."
    if not _is_this_board(command):
        return f"It starts {printable(command.split()[0])[:60]}."
    if not _serves_tools(entry.get("args")):
        return "It starts board, but not the board tools."
    if not _reaches_this_board(env):
        return "It uses the board of another folder."
    return "It is switched off." if entry.get("enabled") is False or entry.get("disabled") is True else ""


def _in_the_way(servers: Mapping[str, object]) -> bool:
    """Whether settings that come before the user's own name our entry and make it do something else."""
    return SERVER_NAME in servers and bool(_instead(servers[SERVER_NAME]))


def _present(servers: Mapping[str, object]) -> tuple[_State, str, str]:
    """Say whether the board tools are there already, the name of the entry that decides it, and what it does instead."""
    if SERVER_NAME in servers:
        instead = _instead(servers[SERVER_NAME])
        return ("foreign" if instead else "on"), SERVER_NAME, instead
    return next((("on", name, "") for name, entry in servers.items() if not _instead(entry)), ("off", SERVER_NAME, ""))


def _existing_note(app: str, existing: object, owned: dict[str, object] | None, target: str) -> str:
    expected = _TOML_ENTRY if app == "codex" else _JSON_ENTRY[app]
    if owned is not None and owned.get("target") == target and existing == expected:
        return "Already installed by the board."
    args = existing.get("args") if isinstance(existing, dict) else None
    if isinstance(args, list) and "wake" in args:
        return (
            "An entry named agent-board is the wake channel entry, not written by the board; it was left alone. "
            "It carries no board tools. Rename or remove it, then run init again to add the tool server."
        )
    return "An entry named agent-board exists that was not written by the board; it was left alone."


def _manual_entry(app: str) -> str:
    """The entry a person can paste by hand into the app's config."""
    if app == "codex":
        return _TOML_BLOCK
    return json.dumps({"mcpServers": {SERVER_NAME: _JSON_ENTRY[app]}}, indent=2)


_INLINE_HELP = (
    "mcp_servers is an inline table here, so the board did not edit it. Add "
    f'{SERVER_NAME} = {{ command = "{_COMMAND}", args = {json.dumps(_CODEX_ARGS)} }} inside it by hand.'
)


def _propose_add(app: str, snap: _Snapshot, data: dict[str, object]) -> tuple[str, dict[str, object], str]:
    """Build the new text, the record fields and the preview; refuse anything that does not verify."""
    text = snap.text
    if app == "codex":
        new, written = _toml_block(text)
        fields: dict[str, object] = {"text": written}
        entry: Mapping[str, object] = _TOML_ENTRY
        preview = _TOML_BLOCK
    else:
        entry = _JSON_ENTRY[app]
        new, undo = _with_json_entry(text, entry)
        fields = {"entry": entry, **undo}
        wrapped = "mcpServers" not in data
        preview = json.dumps({"mcpServers": {SERVER_NAME: entry}} if wrapped else {SERVER_NAME: entry}, indent=2)
    try:
        proposed = _parse(app, new)
        if _servers(app, proposed).get(SERVER_NAME) != entry or _canon(app, proposed, drop=True) != _canon(app, data):
            raise _Unsafe("The entry could not be added safely, so the file was left untouched.")
    except _Unsafe:
        if app == "codex" and _INLINE_SERVERS.search(text):
            raise _Unsafe(_INLINE_HELP) from None
        raise
    return new, fields, preview


class _Ledger:
    """The ownership rows, saved one transition at a time so a crash leaves a row that can be reconciled."""

    def __init__(self, record: Path, entries: list[dict[str, object]]) -> None:
        self.record = record
        self.entries = entries

    def row(self, app: str, path: Path) -> dict[str, object] | None:
        return _owned(self.entries, app, path)

    def commit(self, app: str, path: Path, item: dict[str, object] | None) -> None:
        """Replace or drop the row for ``app`` and ``path``; memory changes only if the save succeeds."""
        others = [i for i in self.entries if not (i.get("app") == app and i.get("path") == str(path))]
        updated = [*others, item] if item is not None else others
        _save_record(self.record, updated)
        self.entries = updated


def _reconcile(ledger: _Ledger, *, dry_run: bool) -> None:
    """Settle rows left pending or removing by a crash or a failed save, by comparing the target's bytes."""
    updated: list[dict[str, object]] = []
    for item in ledger.entries:
        state = item.get("state", "installed")
        if state == "installed":
            updated.append(item)
            continue
        try:
            current = _digest(_snapshot(Path(str(item.get("target")))).raw)
        except (OSError, _Unsafe):
            updated.append(item)
            continue
        if current == (item.get("new_sha") if state == "pending" else item.get("old_sha")):
            updated.append({**item, "state": "installed"})
    if updated != ledger.entries:
        if not dry_run:
            _save_record(ledger.record, updated)
        ledger.entries = updated


def _record_failure(error: Exception, done: str) -> str:
    if isinstance(error, _Unsafe):
        return str(error)
    return f"Could not use the ownership record ({error.strerror or 'I/O error'}); {done}."  # type: ignore[attr-defined]


def _user_config(app: str, home: Path, env: Mapping[str, str]) -> tuple[Path, str]:
    """The user config file for ``app``, and why it must not be written (empty when it may be)."""
    variable, name = _CONFIG_DIRS.get(app, ("", ""))
    value = env.get(variable)
    if value is None:
        return home / _USER_CONFIG[app], ""
    if not value:
        problem = "is set but empty"
    elif not os.path.isabs(value):
        problem = "is not an absolute path"
    elif not os.path.isdir(value):
        problem = "is not an existing folder"
    else:
        return Path(value) / name, ""
    return Path(value) / name, (
        f"{variable} {problem}, so nothing was written. Point it at an existing folder or unset it, then run init again."
    )


def _add(
    app: str, home: Path, target: tuple[Path, str], project: Path | None, dry_run: bool, ledger: _Ledger,
) -> McpChange:
    path, refusal = target
    instead = ""
    hidden: tuple[str, ...] = ()

    def change(
        action: _Action, note: str = "", preview: str = "", code: str = "", *, state: _State = "unknown", entry: str = SERVER_NAME, backup: str = "",
    ) -> McpChange:
        preview = preview or (_manual_entry(app) if action == "skipped" else "")
        return McpChange(app, path, action, note, preview, _HINTS[app], home, code, backup, state, entry, instead, hidden)

    if refusal:
        return change("skipped", refusal, state="off")
    try:
        if path.parent != home and not path.parent.is_dir():
            found = "is not a folder" if os.path.lexists(path.parent) else "is missing"
            return change(
                "skipped",
                f"{app} does not look installed ({_tilde(path.parent, home)} {found}), so no config was created. "
                "Run the app once, then run init again.",
                state="off",
            )
        snap = _snapshot(path)
        data = _parse(app, snap.text)
        notes = _shadows(app, data, project)
        hidden = tuple(notes)
        servers = _servers(app, data)
        state, name, instead = _present(servers)
        if state != "off":
            notes.insert(0, _existing_note(app, servers[name], ledger.row(app, path), snap.resolved) if name == SERVER_NAME
                         else "The board tools are there already, under another name.")
            return change("kept", " ".join(notes), state=state, entry=name)
        new, fields, preview = _propose_add(app, snap, data)
        if dry_run:
            return change("would add", " ".join(notes), preview, state="off")
        payload = new.encode()
        item: dict[str, object] = {
            "app": app, "path": str(path), "target": snap.resolved, "state": "pending",
            "old_sha": _digest(snap.raw), "new_sha": _digest(payload), **fields,
        }
        try:
            ledger.commit(app, path, item)
        except (_Unsafe, OSError) as error:
            return change("skipped", _record_failure(error, "nothing was changed"))
        backup: Path | None = None
        if snap.raw is not None:
            try:
                backup = _keep_backup(path, snap.raw)
            except OSError as error:
                _settle(ledger, app, path, None)
                return change("skipped", f"Could not keep a private copy of the old file ({error.strerror or 'I/O error'}); nothing was changed.")
        try:
            _write_checked(snap, payload)
        except BaseException as error:
            # After an interruption the new settings can be in place already. Then the copy stays. The next run settles the row.
            if backup is not None and not _holds(snap.resolved, payload):
                backup.unlink(missing_ok=True)
            if isinstance(error, (_Unsafe, OSError)):
                _settle(ledger, app, path, None)
            raise
        try:
            ledger.commit(app, path, {**item, "state": "installed"})
        except (_Unsafe, OSError):
            notes.append("The entry is in place, but the ownership record could not be finalized; the next board init or uninstall will finish it.")
    except _Unsafe as error:
        return change("skipped", str(error), code=error.code)
    except OSError as error:
        return change("skipped", f"Could not access the file ({error.strerror or 'I/O error'}); nothing was changed.")
    return change("added", " ".join(notes), preview, state="on", backup="" if backup is None else _tilde(backup, home))


def _holds(path: str, data: bytes) -> bool:
    with suppress(_Unsafe, OSError):
        return _read_regular(path) == data
    return False


def _settle(ledger: _Ledger, app: str, path: Path, item: dict[str, object] | None) -> None:
    """Best effort: put a row back after a failed config write; a row left behind is reconciled later."""
    # On failure the row stays pending or removing; the next run compares the target's bytes and settles it.
    with suppress(_Unsafe, OSError):
        ledger.commit(app, path, item)


def _guard(record: Path, dry_run: bool) -> AbstractContextManager[object]:
    return nullcontext() if dry_run else _locked(record)


def configure(
    apps: Sequence[str], *, home: Path, record: Path, project: Path | None = None, dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> tuple[McpChange, ...]:
    """Add the entry to each chosen app's user config, never replacing an existing one.

    ``env`` supplies the config-folder variables; without it every file is under ``home``.
    """
    for app in apps:
        if app not in CHOICES:
            raise InvalidInput(f"unknown app {app!r}")
    unique = tuple(dict.fromkeys(canonical(app) for app in apps))
    targets = {app: _user_config(app, home, env or {}) for app in unique}
    try:
        with _guard(record, dry_run):
            ledger = _Ledger(record, _load_record(record))
            _reconcile(ledger, dry_run=dry_run)
            return tuple(_add(app, home, targets[app], project, dry_run, ledger) for app in unique)
    except (_Unsafe, OSError) as error:
        note = str(error) if isinstance(error, _Unsafe) else "The board's ownership files could not be used; nothing was changed."
        code = error.code if isinstance(error, _Unsafe) else ""
        return tuple(
            McpChange(app, path, "skipped", refusal or note, _manual_entry(app), home=home, code=code)
            for app, (path, refusal) in targets.items()
        )


def _toml_without(text: str, block: str, expected: dict[str, object]) -> str:
    index = text.index(block)
    before, after = text[:index], text[index + len(block):]
    candidates = [before + after]
    if before and not before.endswith("\n"):
        candidates.append(before + ("\r\n" if "\r\n" in text else "\n") + after)
    for candidate in candidates:
        try:
            if _canon("codex", tomllib.loads(candidate)) == expected:
                return candidate
        except ValueError:
            continue
    raise _Unsafe("Removing the entry would change other settings, so the file was left untouched.")


def _written(block: str) -> object:
    try:
        return _servers("codex", tomllib.loads(block)).get(SERVER_NAME)
    except ValueError:
        return None


def _drop(app: str, text: str, item: dict[str, object]) -> tuple[str | None, str]:
    """Return the text without the recorded entry, or ``None`` and the reason it is not ours to remove."""
    data = _parse(app, text)
    servers = _servers(app, data)
    if SERVER_NAME not in servers:
        return None, "The entry is already gone."
    block = item.get("text")
    changed = "The entry was changed since the board wrote it, so it was left alone."
    expected = _canon(app, data, drop=True)
    if app == "codex":
        # What was written then counts, also when the board writes other words today.
        if not isinstance(block, str) or text.count(block) != 1 or servers[SERVER_NAME] != _written(block):
            return None, changed
        return _toml_without(text, block, expected), ""
    if servers[SERVER_NAME] != item.get("entry"):
        return None, changed
    new = _without_json_entry(text, item)
    if _canon(app, _parse(app, new)) != expected:
        raise _Unsafe("Removing the entry would change other settings, so the file was left untouched.")
    return new, ""


def _restored(app: str, new: str, item: dict[str, object]) -> bytes | None:
    """The bytes to leave after removal: no file, or an empty one, when the board created it and nothing else is in it."""
    nothing_left = new.strip(_WHITESPACE) == "" or (app != "codex" and new.strip(_WHITESPACE) == "{}")
    if not nothing_left:
        return new.encode()
    if item.get("old_sha") == _digest(None):
        return None
    if item.get("old_sha") == _digest(b""):
        return b""
    return new.encode()


def _remove_one(item: dict[str, object], home: Path | None, dry_run: bool, ledger: _Ledger) -> McpChange:
    """Remove one recorded entry, moving its row through ``removing`` so a failure can be reconciled.

    Only a settled ``installed`` row whose path still resolves to its recorded target is acted on.
    """
    app, path = str(item.get("app")), Path(str(item.get("path")))

    shown = _tilde(path, home)

    def change(action: _Action, note: str = "", code: str = "", told: str = "") -> McpChange:
        return McpChange(app, path, action, note, home=home, code=code, told=told)

    def forget(note: str, told: str = "") -> McpChange:
        if not dry_run:
            _settle(ledger, app, path, None)
        return change("kept", note, told=told)

    if app not in APPS:
        return change("kept", "Unknown app in the ownership record.")
    if item.get("state", "installed") != "installed":
        # A row still pending or removing could not be settled (its file could not be read); it never authorizes removal.
        return change("kept", "The board could not confirm it owns this entry yet; nothing was removed, try again later.", _UNSETTLED)
    try:
        snap = _snapshot(path)
        if snap.resolved != item.get("target"):
            return change("kept", "The config now resolves to a different file than the board edited, so it was left alone.", _MOVED)
        if snap.raw is None:
            return forget("The config file is gone; nothing to remove.", f"{shown} is gone already. Nothing to remove.")
        new, reason = _drop(app, snap.text, item)
        if new is None:
            return forget(reason)
        payload = _restored(app, new, item)
        if dry_run:
            if payload is None:
                return change("would remove", "The file will be deleted, because the board created it.",
                              told=f"Would delete {shown}. The board created it, and nothing else is in it.")
            return change("would remove", told=f"Would take the board tools out of {shown}. The rest of the file would stay as it is.")
        removing = {**item, "state": "removing", "old_sha": _digest(snap.raw), "new_sha": _digest(payload)}
        try:
            ledger.commit(app, path, removing)
        except (_Unsafe, OSError) as error:
            return change("kept", _record_failure(error, "nothing was removed"))
        try:
            if payload is None:
                _delete_checked(snap)
            else:
                _write_checked(snap, payload)
        except (_Unsafe, OSError) as error:
            _settle(ledger, app, path, item)
            raise error
        told = (f"Deleted {shown}. The board created it, and nothing else was in it." if payload is None
                else f"Took the board tools out of {shown}. The rest of the file is unchanged.")
        try:
            ledger.commit(app, path, None)
        except (_Unsafe, OSError):
            note = "The entry is gone, but the ownership record could not be updated; the next run will settle it."
            return change("removed", note, told=f"{told} {note}")
    except _Unsafe as error:
        return change("kept", str(error), error.code)
    except OSError as error:
        return change("kept", f"Could not access the file ({error.strerror or 'I/O error'}); ownership was kept for a retry.")
    return change("removed", told=told)


def remove(*, record: Path, home: Path | None = None, dry_run: bool = False) -> tuple[McpChange, ...]:
    """Remove the entries the ownership record lists, if they are still exactly as written."""
    if not record.exists():
        return ()
    try:
        with _guard(record, dry_run):
            ledger = _Ledger(record, _load_record(record))
            _reconcile(ledger, dry_run=dry_run)
            return tuple(_remove_one(item, home, dry_run, ledger) for item in list(ledger.entries))
    except (_Unsafe, OSError) as error:
        note = str(error) if isinstance(error, _Unsafe) else "The board's ownership files could not be used; nothing was removed."
        return (McpChange("all", record, "kept", note, home=home, code=error.code if isinstance(error, _Unsafe) else ""),)


def record_path(board_home: Path) -> Path:
    """Where the ownership record lives inside the board's own data directory."""
    return board_home / "mcp-entries.json"
