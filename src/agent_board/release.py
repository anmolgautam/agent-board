"""Detect the package, agent skill links, and the running server build."""

from collections.abc import Iterator
from dataclasses import dataclass
from http.client import HTTPException
from importlib.metadata import PackageNotFoundError, version
from importlib.resources import files
import os
from pathlib import Path
from shutil import which
import re
import stat
import sys
import tomllib

from . import BUILD_HEADER, build_id
from .errors import BoardError
from .paths import Paths

RESTART_COMMAND = "board down && board up"
_SYSTEM_APPS = Path("/Applications")
_PACKAGE = Path(__file__).resolve().parent
_DISTRIBUTIONS = ("agent-board-cli", "agent-board")
_VERSION = re.compile(r"[0-9A-Za-z.+!_-]{1,64}")
# Configs are relative to HOME, except OpenCode which follows XDG_CONFIG_HOME.
_TOOL_CONFIGS = (
    ("claude", ".claude", ("claude",), ("Claude.app",)),
    ("codex", ".codex", ("codex",), ("Codex.app", "ChatGPT.app")),
    ("opencode", "opencode", ("opencode",), ("OpenCode.app",)),
    ("cursor", ".cursor", ("cursor", "cursor-agent"), ("Cursor.app", "Grok Build.app")),
)
TOOLS = tuple(tool for tool, *_ in _TOOL_CONFIGS)


def installed_version() -> str | None:
    """Return the version of the running package, or None when it cannot be known.

    An install from a checkout keeps the metadata of its first day, so the checkout's own project file comes first.
    """
    if _PACKAGE.parent.name == "src":
        try:
            project = tomllib.loads((_PACKAGE.parent.parent / "pyproject.toml").read_text(encoding="utf-8")).get("project")
        except FileNotFoundError:
            project = None
        except (OSError, ValueError):
            return None
        if isinstance(project, dict) and project.get("name") in _DISTRIBUTIONS:
            return _version(project.get("version"))
    for name in _DISTRIBUTIONS:
        try:
            return _version(version(name))
        except PackageNotFoundError:
            continue
    return None


def _version(value: object) -> str | None:
    """Accept a plain version only. It goes to a terminal and into a request header."""
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


@dataclass(frozen=True)
class ToolLocation:
    """One configured skill destination and the observed installation signals."""

    tool: str
    path: Path
    evidence: tuple[str, ...]


class MissingSkillPackage(BoardError):
    """The CLI installation has no filesystem skill resources."""

    code = "missing_skill_package"


def packaged_skill() -> Path:
    """Locate the package's skill directory, preserving its editable alias."""
    resource = files("agent_board").joinpath("skill")
    if not isinstance(resource, Path):
        raise MissingSkillPackage()
    return resource.absolute()


def is_dev_skill(source: Path) -> bool:
    """Identify the resource symlinks used by editable checkouts."""
    return source.is_symlink() or (source / "SKILL.md").is_symlink()


def _tool_paths(home: Path | None) -> Iterator[tuple[str, Path, tuple[str, ...], tuple[str, ...]]]:
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", "")) if home is None else Path()
    home = home or Path.home()
    if not xdg.is_absolute():
        xdg = home / ".config"
    for tool, folder, commands, bundles in _TOOL_CONFIGS:
        config = (xdg if tool == "opencode" else home) / folder
        yield tool, config / "skills", commands, bundles


def discover_tools(*, home: Path | None = None) -> tuple[ToolLocation, ...]:
    """Observe every supported tool without running it or changing its configuration."""
    locations = []
    for tool, skills, commands, bundles in _tool_paths(home):
        evidence = [f"command {command}" for command in commands if which(command)]
        if skills.parent.is_dir():
            evidence.append(f"config {skills.parent}")
        if tool == "cursor":
            grok_home = (home or Path.home()) / ".grok"
            if grok_home.is_dir():
                evidence.append(f"config {grok_home}")
        if sys.platform == "darwin":
            for root in (_SYSTEM_APPS, (home or Path.home()) / "Applications"):
                evidence.extend(f"app {root / bundle}" for bundle in bundles if (root / bundle).is_dir())
        locations.append(ToolLocation(tool, skills / "agent-board", tuple(evidence)))
    return tuple(locations)


def all_skill_locations(*, home: Path | None = None, tool_dirs: tuple[Path, ...] | None = None) -> tuple[Path, ...]:
    """List every place a skill link could have been installed, whether or not the tool is present."""
    if tool_dirs is not None:
        return tuple(directory / "agent-board" for directory in tool_dirs)
    return tuple(skills / "agent-board" for _, skills, _, _ in _tool_paths(home))


def skill_target_matches(target: Path, info: os.stat_result, source: Path) -> bool:
    """Check the target's filesystem identity, preserving the explicit editable alias rule."""
    if is_dev_skill(source):
        return target == source and stat.S_ISDIR(info.st_mode)
    # samestat is the identity comparison used by samefile, also usable with dir_fd lookups.
    return os.path.samestat(info, source.stat())


def matches_skill(path: Path, source: Path) -> bool:
    """Match the active package path, including an explicit editable skill link."""
    try:
        if path.is_symlink():
            return skill_target_matches(path.readlink(), path.stat(), source)
        return not is_dev_skill(source) and path.samefile(source)
    except (OSError, RuntimeError):
        return False


def response_build(value: str | None) -> str:
    """Classify a missing header or an unrecognized server build fingerprint."""
    if value is None:
        return "legacy"
    if re.fullmatch(r"[0-9a-f]{16}", value):
        return value
    return "unknown"


@dataclass(frozen=True)
class ReleaseStatus:
    """Build comparison for reporting without changing a board or skill."""

    cli: str
    server: str | None
    stale_skills: tuple[Path, ...]
    dev_skills: tuple[Path, ...]

    @property
    def restart_required(self) -> bool:
        """Return whether a reachable server reports a different build."""
        return self.cli != "unknown" and self.server not in (None, "unknown", self.cli)

    def warning(self) -> str | None:
        """Render a single diagnostic for an invocation's first server reply."""
        issues = []
        if self.restart_required:
            issues.append("The server and CLI builds differ.")
        if self.stale_skills:
            paths = ", ".join(str(path) for path in self.stale_skills)
            issues.append(f"Agent Board skill paths differ from this CLI ({paths}).")
        if issues:
            issues.append("Run board upgrade.")
        if self.restart_required:
            issues.append(f"Restart in the owner terminal with `{RESTART_COMMAND}`.")
        if self.dev_skills:
            issues.append("Agent Board skill: dev checkout. The skill follows the working tree.")
        return " ".join(issues) or None


def check_release(
    server: str | None,
    *,
    cli: str | None = None,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> ReleaseStatus:
    """Compare a discovered server build and installed skills with this CLI."""
    source = packaged_skill()
    stale = []
    dev = []
    for path in all_skill_locations(home=home, tool_dirs=tool_dirs):
        if not path.is_symlink() and not path.exists():
            continue
        if not matches_skill(path, source):
            stale.append(path)
        elif is_dev_skill(source):
            dev.append(path)
    return ReleaseStatus(cli or build_id(), server, tuple(stale), tuple(dev))


def probe_server_build(paths: Paths) -> str | None:
    """Read the private Unix API's build header through an unauthenticated GET."""
    from .client import InvalidResponse, UnixConnection, Unreachable

    connection = UnixConnection(paths.socket, timeout=1.0)
    try:
        connection.request("GET", "/whoami")
        with connection.getresponse() as reply:
            if reply.status not in (200, 401):
                raise InvalidResponse()
            return response_build(reply.getheader(BUILD_HEADER))
    except (FileNotFoundError, ConnectionRefusedError):
        return None
    except OSError:
        raise Unreachable() from None
    except (HTTPException, ValueError):
        raise InvalidResponse() from None
    finally:
        connection.close()
