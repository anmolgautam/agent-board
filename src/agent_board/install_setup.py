"""Finish ``board init``: per-app state, one tools question, and a single Next line."""

from argparse import Namespace
from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
from shutil import which
import stat
import tomllib

from . import cli_lifecycle, install_mcp, release
from .errors import NotGitRoot
from .install import InitResult, init_repository
from .paths import Paths
from .store_repo import git

_MAX_CONFIG_BYTES = 4096

_LABELS = {"claude": "Claude Code", "codex": "Codex", "cursor": "Grok Build", "opencode": "OpenCode"}
_MCP_APP = {"claude": "claude", "codex": "codex", "cursor": "grok"}
_ORDER = ("claude", "codex", "cursor", "opencode")
_GATE_FILES = {
    "gate.conf": ".board/gate.conf",
    "gate.sh": "skills/agent-board/scripts/gate.sh",
    "agent-board-gate.yml": ".github/workflows/agent-board-gate.yml",
}
_CONFIGURED = "Board tools configured. Reopen this app's chat to load them."
_RESTART = "Restart the board when no agent is in the middle of work: board down, then board up."
_OPENCODE = "OpenCode: It uses the board in its shell. Nothing to add."
_Ask = Callable[[str], str]


def finish_setup(
    args: Namespace,
    paths: Paths,
    result: InitResult,
    binding: dict[str, object] | None,
    text: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    ask: _Ask | None = None,
) -> tuple[str, tuple[install_mcp.McpChange, ...]]:
    """Render the setup screens and apply only the settings the owner accepted."""
    if getattr(result, "blocked", False):
        return text, ()
    home = home or Path.home()
    env = env or os.environ
    dry_run = bool(args.dry_run)
    terminal = cli_lifecycle.owner_terminal() and not bool(getattr(args, "json", False))
    direct = tuple(dict.fromkeys(install_mcp._ALIASES.get(app, app) for app in (getattr(args, "mcp", None) or ())))
    if not hasattr(result, "changes"):
        stub_mcp = install_mcp.configure(
            direct, home=home, record=install_mcp.record_path(paths.home),
            project=_project(), dry_run=dry_run, env=env,
        ) if direct else ()
        lines = [text] if text else []
        lines.extend(change.text() for change in stub_mcp)
        lines.append("Next: board init" if dry_run else "Next: board up")
        return "\n".join(line for line in lines if line), tuple(stub_mcp)
    found = _found(result, home)
    lines = _gate_lines(result)
    lines.extend(change.note for change in result.changes if change.note and change.note not in lines)
    shown = 0

    def flush() -> None:
        nonlocal shown
        if not terminal or dry_run:
            return
        while shown < len(lines):
            if lines[shown]:
                print(lines[shown], flush=True)
            shown += 1
    mcp: list[install_mcp.McpChange] = []
    asked = False
    states: list[tuple[str, bool, bool]] = []

    for tool in _ORDER:
        if tool not in found:
            continue
        if tool == "opencode":
            lines.append(_OPENCODE)
            continue
        app = _MCP_APP[tool]
        skill_on = _skill_on(tool, result, home)
        tools_on, foreign, config = _tools_state(app, home, env)
        label = _LABELS[tool]
        grok_missing = tool == "cursor" and not (home / ".cursor").is_dir()
        question = _question(label, grok_missing)
        want = app in direct

        if dry_run:
            preview = f"{label}: skill {'on' if skill_on else 'off'}, board tools {'on' if tools_on else 'off'}."
            if not skill_on:
                preview += " Would link the skill."
            if want and not tools_on and not foreign:
                preview_mcp = install_mcp.configure(
                    (app,), home=home, record=install_mcp.record_path(paths.home),
                    project=_project(), dry_run=True, env=env,
                )
                mcp.extend(preview_mcp)
            elif not tools_on and not foreign:
                preview += f" Would ask: {question}"
                asked = True
            lines.append(preview)
            if grok_missing:
                lines.append("Grok Build uses Cursor's skill and tools files. ~/.cursor is missing. Cursor will see the tools too.")
            states.append((tool, skill_on, tools_on))
            continue

        if foreign:
            lines.append(f"{label}: skill {'on' if skill_on else 'off'}, board tools off.")
            lines.append(
                f"{install_mcp._tilde(config, home)} already has an agent-board entry. "
                f"That entry was left as it is. Remove or rename it yourself, then run board init --mcp {app}."
            )
            states.append((tool, skill_on, False))
            continue

        if tools_on:
            lines.append(f"{label}: skill {'on' if skill_on else 'off'}, board tools on.")
            states.append((tool, skill_on, True))
            continue

        lines.append(f"{label}: skill {'on' if skill_on else 'off'}, board tools off.")
        if grok_missing:
            lines.append("Grok Build uses Cursor's skill and tools files. ~/.cursor is missing. Cursor will see the tools too.")

        accept = want
        if not want and terminal:
            asked = True
            flush()
            accept = _accepted(question, ask)
            lines.append(question)
        elif not want:
            lines.append(f"To add the board tools: board init --mcp {app}")

        if accept:
            if grok_missing:
                (home / ".cursor").mkdir(parents=True, exist_ok=True)
                _link_cursor_skill(args, home)
                skill_on = True
            added = install_mcp.configure(
                (app,), home=home, record=install_mcp.record_path(paths.home),
                project=_project(), dry_run=False, env=env,
            )
            mcp.extend(added)
            if added and added[0].backup:
                lines.append(f"Kept a copy of the old file at {added[0].backup}")
            if added and added[0].action == "added":
                tools_on = True
                lines.append(f"{label}: skill {'on' if skill_on else 'off'}, board tools on.")
                lines.append(_CONFIGURED)
            elif added:
                lines.append(added[0].text())
        elif terminal and not want:
            lines.append(f"Board tools for {label} stay off. Run board init --mcp {app} when you want them.")
        states.append((tool, skill_on, tools_on))

    handled = {_MCP_APP[tool] for tool in found if tool in _MCP_APP}
    leftover = tuple(app for app in direct if app not in handled)
    if leftover:
        more = install_mcp.configure(
            leftover, home=home, record=install_mcp.record_path(paths.home),
            project=_project(), dry_run=dry_run, env=env,
        )
        mcp.extend(more)
        for change in more:
            if change.backup:
                lines.append(f"Kept a copy of the old file at {change.backup}")

    wake_ready = _codex_wake(args, paths, home, lines, dry_run=dry_run, terminal=terminal, ask=ask)

    if not terminal and not dry_run and not direct:
        lines.append("No app settings were changed.")
    if dry_run:
        lines.append("Nothing was asked or changed.")

    everything = bool(states) and all(skill and tools for _, skill, tools in states) and wake_ready in {"ready", "absent"}
    if everything and not asked and not dry_run:
        lines.insert(0, "Everything is set up.")
        lines.insert(1, "")

    if binding is not None:
        lines.extend(_attach_lines(binding, found, home))

    if direct:
        extra = [change.text() for change in mcp]
        if extra:
            lines.extend(extra)

    lines.append(_next_line(
        paths, binding, found, home, dry_run=dry_run, everything=everything, pending=_pending_gate(result),
    ))
    return "\n".join(line for line in lines if line is not None), tuple(mcp)


def _found(result: InitResult, home: Path) -> tuple[str, ...]:
    names = []
    for row in result.tools:
        if row.evidence or (row.tool == "cursor" and (home / ".grok").is_dir()):
            names.append(row.tool)
    if "cursor" not in names and ((home / ".grok").is_dir() or (home / ".cursor").is_dir()):
        names.append("cursor")
    return tuple(tool for tool in _ORDER if tool in names)


def _gate_lines(result: InitResult) -> list[str]:
    destinations = {row.destination for row in result.tools}
    return [change.text() for change in result.changes if change.path not in destinations]


def _skill_on(tool: str, result: InitResult, home: Path) -> bool:
    source = release.packaged_skill()
    for row in result.tools:
        if row.tool == tool:
            return release.matches_skill(row.destination, source) or row.action in {"already correct", "linked", "created parent and linked"}
    path = {"claude": home / ".claude/skills/agent-board", "codex": home / ".codex/skills/agent-board",
            "cursor": home / ".cursor/skills/agent-board", "opencode": home / ".config/opencode/skills/agent-board"}[tool]
    return release.matches_skill(path, source)


def _tools_state(app: str, home: Path, env: Mapping[str, str]) -> tuple[bool, bool, Path]:
    path, refusal = install_mcp._user_config(app, home, env)
    if refusal or not path.is_file():
        return False, False, path
    try:
        data = tomllib.loads(path.read_text()) if app == "codex" else json.loads(path.read_text() or "{}")
    except (OSError, ValueError):
        return False, False, path
    if not isinstance(data, dict):
        return False, False, path
    servers = data.get("mcp_servers" if app == "codex" else "mcpServers", {})
    if not isinstance(servers, dict) or install_mcp.SERVER_NAME not in servers:
        return False, False, path
    expected = install_mcp._TOML_ENTRY if app == "codex" else install_mcp._JSON_ENTRY[app]
    entry = servers[install_mcp.SERVER_NAME]
    if entry == expected:
        return True, False, path
    return False, True, path


def _question(label: str, grok_missing: bool) -> str:
    if grok_missing:
        return "Create ~/.cursor and add the board tools to Grok Build? [y/N]"
    if label == "Grok Build":
        return "Add the board tools to Grok Build? Cursor will see the tools too. [y/N]"
    return f"Add the board tools to {label}? [y/N]"


def _accepted(question: str, ask: _Ask | None) -> bool:
    reader = ask or input
    try:
        answer = reader(question + " ")
    except (EOFError, OSError):
        return False
    return answer.strip().lower() in {"y", "yes"}


def _pending_gate(result: InitResult) -> tuple[str, ...]:
    found: list[str] = []
    for change in result.changes:
        relative = _GATE_FILES.get(change.path.name)
        if relative and change.action in {"created", "updated", "would create", "would update"}:
            found.append(relative)
    return tuple(found)


def _link_cursor_skill(args: Namespace, home: Path) -> None:
    init_repository(
        Path.cwd(), install_ci=not args.no_ci, dry_run=False, dev=args.dev, force=args.force,
        home=home, link_skills=("cursor",),
    )


def _project() -> Path | None:
    try:
        return Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve(strict=True)
    except NotGitRoot:
        return Path.cwd()


def _codex_wake(
    args: Namespace, paths: Paths, home: Path, lines: list[str], *, dry_run: bool, terminal: bool, ask: _Ask | None,
) -> str:
    found = which("codex")
    current = _configured_path(paths.codex_path_file)
    if current is not None:
        if not dry_run:
            lines.append("Codex wake: path already set.")
        return "ready"
    if not found:
        return "absent"
    lines.append(f"Codex found at {found}")
    question = f"Use {found} to deliver wakes to individually approved Codex chats? [y/N]"
    if dry_run:
        lines.append(f"Would ask: {question}")
        return "ask"
    if not terminal:
        lines.append("To allow Codex wake: run board init in your own terminal.")
        return "ask"
    print(f"Codex found at {found}", flush=True)
    lines.append(question)
    if _accepted(question, ask):
        _write_codex_path(paths, found)
        lines.append(f"Wrote the Codex path. {_RESTART}")
        return "wrote"
    return "ask"


def _configured_path(path_file: Path) -> Path | None:
    try:
        fd = os.open(path_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                return None
            with os.fdopen(fd, "rb", closefd=False) as config:
                raw = config.read(_MAX_CONFIG_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > _MAX_CONFIG_BYTES:
            return None
        path = raw.decode("utf-8").removesuffix("\n")
    except (OSError, ValueError):
        return None
    if not Path(path).is_absolute() or any(character in path for character in "\0\r\n"):
        return None
    return Path(path)


def _write_codex_path(paths: Paths, executable: str) -> None:
    paths.home.mkdir(parents=True, exist_ok=True)
    target = paths.codex_path_file
    flags = os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW
    descriptor = os.open(target, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(executable + "\n")
    os.chmod(target, 0o600)
    info = target.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise OSError("codex path file is not private")


def _attach_lines(binding: Mapping[str, object], found: Sequence[str], home: Path) -> list[str]:
    from .install_attach import _binding_text

    lines = [_binding_text(dict(binding))]
    action = str(binding.get("action"))
    if action not in {"created", "kept", "create"}:
        return lines
    channel = str(binding["channel"])
    folder = _folder(Path(str(binding["checkout"])), home)
    lead_held = bool(binding.get("lead"))
    invited = False
    for tool in (item for item in _ORDER if item in found):
        role = "builder" if lead_held or invited else "lead"
        invited = True
        label = _LABELS[tool]
        lines.append("")
        lines.append(f"Open {label} in {folder} and paste:")
        lines.append(f"Use the Agent Board skill in {folder}. Join channel {channel} as {role}.")
    if invited:
        lines.append("")
        lines.append("Every agent can build and review. The lead decides for each task.")
    return lines


def _folder(path: Path, home: Path) -> str:
    try:
        return "~/" + path.resolve().relative_to(home.resolve()).as_posix()
    except ValueError:
        return str(path)


def _next_line(
    paths: Paths,
    binding: Mapping[str, object] | None,
    found: Sequence[str],
    home: Path,
    *,
    dry_run: bool,
    everything: bool,
    pending: tuple[str, ...] = (),
) -> str:
    if dry_run:
        return "Next: board init"
    if pending:
        joined = " ".join(pending)
        return (
            f'Next: git add -f {joined} && git commit --only -m "Add the Agent Board gate" -- {joined}'
        )
    if binding is not None and str(binding.get("action")) in {"created", "kept", "create"}:
        if binding.get("lead"):
            return "Next: board open" if paths.socket.exists() else "Next: board up"
        channel = str(binding["channel"])
        folder = _folder(Path(str(binding["checkout"])), home)
        first = next((_LABELS[tool] for tool in _ORDER if tool in found), "Claude Code")
        paste = f"Use the Agent Board skill in {folder}. Join channel {channel} as lead."
        return f"Next: open {first} in {folder} and paste: {paste}"
    if everything:
        return "Next: board open" if paths.socket.exists() else "Next: board up"
    return "Next: board open" if paths.socket.exists() else "Next: board up"
