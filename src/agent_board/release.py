"""Detect the package, agent skill links, and the running server build."""

from dataclasses import dataclass
from http.client import HTTPException
from importlib.resources import files
import os
from pathlib import Path
from shutil import which
import re
import stat

from . import BUILD_HEADER, build_id
from .errors import BoardError
from .paths import Paths

RESTART_COMMAND = "board down && board up"
TOOLS = ("claude", "codex", "opencode", "cursor")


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


def _skill_parents(home: Path | None) -> tuple[tuple[str, Path], ...]:
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", "")) if home is None else Path()
    home = home or Path.home()
    if not xdg.is_absolute():
        xdg = home / ".config"
    return (
        ("claude", home / ".claude/skills"), ("codex", home / ".codex/skills"),
        ("opencode", xdg / "opencode/skills"), ("cursor", home / ".cursor/skills"),
    )


def skill_locations(
    *,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
    link: tuple[str, ...] = (),
) -> tuple[Path, ...]:
    """Find agent skill destinations, with optional explicit skill parent directories.

    Claude and Codex count when their command is on PATH or their skills directory exists;
    a bare config directory does not. OpenCode and Cursor need their skills directory.
    A tool named in ``link`` counts whether or not it is detected.
    """
    if tool_dirs is not None:
        return tuple(directory / "agent-board" for directory in tool_dirs)
    locations = [
        skills for name, skills in _skill_parents(home)
        if name in link or skills.is_dir() or (name in ("claude", "codex") and which(name))
    ]
    return tuple(location / "agent-board" for location in locations)


def undetected_tools(*, home: Path | None = None, link: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Name tools whose config directory exists but whose skill link detection skips."""
    selected = set(skill_locations(home=home, link=link))
    return tuple(
        name for name, skills in _skill_parents(home)
        if skills.parent.is_dir() and skills / "agent-board" not in selected
    )


def all_skill_locations(*, home: Path | None = None, tool_dirs: tuple[Path, ...] | None = None) -> tuple[Path, ...]:
    """List every place a skill link could have been installed, whether or not the tool is present."""
    if tool_dirs is not None:
        return tuple(directory / "agent-board" for directory in tool_dirs)
    return tuple(skills / "agent-board" for _, skills in _skill_parents(home))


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
    for path in skill_locations(home=home, tool_dirs=tool_dirs):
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
