"""Look at this computer and this project for `board init` and `board status`. Nothing here changes or prints anything."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
from shutil import which
import stat
from typing import cast

from . import install_mcp, release
from .cli_owner import owner_operation
from .client import Client, InvalidResponse, Unreachable
from .codex_check import reason_for
from .errors import BoardError, NotGitRoot
from .next_steps import CODEX_OFF
from .paths import Paths
from .store_repo import git
from .trusted_program import NoRoom, configured_path, is_named, trusted_executable
from .wake_codex import probe_codex_version

LABELS = {"claude": "Claude Code", "codex": "Codex", "cursor": "Grok Build", "opencode": "OpenCode"}
GATE_FILES = (".board/gate.conf", "skills/agent-board/scripts/gate.sh", ".github/workflows/agent-board-gate.yml")
_SETTINGS = {"claude": "claude", "codex": "codex", "cursor": "grok"}


@dataclass(frozen=True)
class App:
    """One app: whether it is on this computer, and whether it has the skill and the board tools."""

    tool: str
    found: bool
    skill_path: Path
    tools: install_mcp.McpChange | None

    @property
    def label(self) -> str:
        """The name its maker gives it."""
        return LABELS[self.tool]

    @property
    def config(self) -> Path:
        """The folder that the app itself creates on its first run."""
        return self.skill_path.parent.parent

    @property
    def moved(self) -> bool:
        """Whether a variable of the app moves its settings, so its usual folder may never appear."""
        return self.tools is not None and self.tools.path.parent not in (self.config, Path.home())

    @property
    def skill(self) -> bool:
        """Whether the skill link leads to this package. It is read again each time."""
        return release.matches_skill(self.skill_path, release.packaged_skill())

    @property
    def tools_on(self) -> bool | None:
        """Whether the board tools are there, or None when nobody can say."""
        if self.tools is None or self.tools.state == "unknown":
            return None
        return self.tools.state == "on"


def look_at_apps(paths: Paths, *, project: Path | None = None) -> list[App]:
    """Find every app the board works with, also those that are not here."""
    places = release.discover_tools()
    names = [_SETTINGS[place.tool] for place in places if place.tool in _SETTINGS]
    entries = {
        change.app: change for change in install_mcp.configure(
            names, home=Path.home(), record=install_mcp.record_path(paths.home), project=project, dry_run=True, env=os.environ,
        )
    }
    return [App(place.tool, bool(place.evidence), place.path, entries.get(_SETTINGS.get(place.tool, ""))) for place in places]


@dataclass(frozen=True)
class CodexProgram:
    """The Codex program for wakes: what is saved, and what could be saved.

    ``saved`` holds the words about a saved path that does not work, "" for one that works, and None when nothing is saved.
    ``offer`` is the path to ask about. ``refusal`` says why the program that was found cannot be used.
    """

    saved: str | None
    offer: Path | None = None
    refusal: tuple[str, ...] = ()

    @property
    def settled(self) -> bool:
        """Whether nothing is left to do: it works, or there is no Codex program at all."""
        return self.saved == "" or (self.saved is None and self.offer is None and not self.refusal)


def look_at_codex(paths: Paths, project: Path) -> CodexProgram:
    """Check the saved program as the running board does, then the one on PATH unless the saved one works."""
    try:
        return _codex(paths, project)
    except NoRoom:
        return CodexProgram(None, refusal=("The computer is short of memory or open files, so Codex could not be checked. Run board init again.",))


def _codex(paths: Paths, project: Path) -> CodexProgram:
    saved: str | None = None
    current: Path | None = None
    if is_named(paths.codex_path_file):
        if (blocked := _not_ours(paths.codex_path_file)) is not None:
            return CodexProgram(blocked)
        current = configured_path(paths.codex_path_file)
        if current is not None and _inside(current, project):
            saved = "The saved Codex program lies in this project, where agents can change it."
        elif (reason := reason_for(probe_codex_version(paths.codex_path_file, paths.home))) is None:
            return CodexProgram("")
        else:
            saved = CODEX_OFF[reason].for_owner
    found = which("codex")
    if found is None or (current is not None and Path(found) == current):
        return CodexProgram(saved)
    refusal = check_program(found, project)
    return CodexProgram(saved, refusal=refusal) if refusal else CodexProgram(saved, Path(found))


def check_program(found: str, project: Path) -> tuple[str, ...]:
    """Say why the board may not start this program, or nothing when it may."""
    if not found.isprintable():
        return ("Codex was found, but its path holds characters that cannot be shown, so the board does not use it.",)
    place = f"Codex found at {found}"
    if not os.path.isabs(found):
        return (place, "The board does not use it: PATH names it without its full path, so another folder can change what it means.")
    if _inside(Path(found), project):
        return (place, "The board does not use it: it lies in this project, where agents can change it.")
    if trusted_executable(Path(found)) is None:
        return (place, "The board does not use it: other users of this computer can change it or its folder.")
    return ()


def _not_ours(path_file: Path) -> str | None:
    try:
        info = path_file.lstat()
    except OSError:
        return "The file codex-path in the board's folder cannot be read. Repair or remove it, then run board init again."
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
        return None
    kind = "a link" if stat.S_ISLNK(info.st_mode) else "not a plain file of yours"
    return f"The file codex-path in the board's folder is {kind}, so the board does not use it. Remove it, then run board init again."


def _inside(path: Path, project: Path) -> bool:
    try:
        return any(place.is_relative_to(project) for place in (Path(os.path.abspath(path)), path.resolve()))
    except (OSError, RuntimeError):
        return False


def uncommitted_gate(root: Path) -> tuple[str, ...]:
    """Name the gate files that are here and that Git does not hold as they are."""
    present = [name for name in GATE_FILES if os.path.lexists(root / name)]
    if not present:
        return ()
    try:
        tracked = git(root, "ls-files", "-z", "--", *present).split("\0")
        changed = [line[3:] for line in git(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", *present).split("\0")]
    except NotGitRoot:
        return tuple(present)
    return tuple(name for name in present if name not in tracked or name in changed)


@dataclass(frozen=True)
class Attached:
    """A channel that this project is attached to."""

    channel: str
    checkout: str
    branch: str
    lead: str | None


@dataclass(frozen=True)
class Places:
    """The channels of this project. The ones with a lead come first; ``more`` counts what a long list leaves out."""

    items: tuple[Attached, ...]
    more: int = 0


def attach_request(paths: Paths, selected: str | None, **fields: str | bool | None) -> dict[str, object]:
    """Ask the board about this checkout from the owner's terminal."""
    def ask(client: Client) -> dict[str, object]:
        return client.request("POST", "/owner/repo/attach", deadline=None, **fields)

    return owner_operation(paths, selected, ask)


def look_at_attached(paths: Paths, root: Path) -> Places | None:
    """Ask the board which channels this project has. None when it does not run or cannot be asked from here."""
    try:
        reply = attach_request(paths, None, repo=str(root), dry_run=True)
    except BoardError:
        return None  # It is stopped, this is no terminal of the owner, or the board is older than the question.
    return Places(tuple(
        Attached(str(item["channel"]), str(item["checkout"]), str(item["branch"]), cast("str | None", item["lead"]))
        for item in cast(Sequence[Mapping[str, object]], reply.get("attached") or ())
    ), cast(int, reply.get("more", 0)))


def runs(paths: Paths) -> bool:
    """Whether a board answers on this computer."""
    try:
        return release.probe_server_build(paths) is not None
    except (Unreachable, InvalidResponse):
        return True


def harmless(text: str) -> str:
    """Replace what could steer the terminal. A folder may have any name."""
    return "".join(character if character.isprintable() or character == "\n" else "?" for character in text)


def short(path: Path | str, home: Path | None = None) -> str:
    """Write a path the way the owner reads it, with ``~`` for home."""
    try:
        return "~/" + Path(path).relative_to(home or Path.home()).as_posix()
    except ValueError:
        return str(path)
