"""Install repository gate assets and per-user agent skill links."""

from argparse import Namespace
from dataclasses import dataclass
from importlib.resources import files
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Protocol

from . import release
from .errors import BoardError, NotGitRoot
from .paths import Paths
from .store_repo import git

_GATE_CONFIG = ".board/gate.conf"
_GATE_WORKFLOW = ".github/workflows/agent-board-gate.yml"
_INVITATION = "Use the agent-board skill and join the Agent Board channel demo."
_DEV_WARNING = "Dev checkout: the skill links follow the working tree."
_WHEEL_HINT = "From an Agent Board checkout, run python -m pip install ., then run board upgrade, or pass --dev for this checkout."
_Action = Literal["created", "updated", "kept", "would create", "would update", "skipped", "conflict", "removed", "would remove"]
_LinkPolicy = Literal["preserve", "force", "upgrade"]


class UnsafeInstallPath(BoardError):
    """A project install destination leads outside the checkout."""

    code = "unsafe_install_path"


@dataclass(frozen=True)
class InstallChange:
    """Report the action at one filesystem destination."""

    path: Path
    action: _Action
    note: str = ""

    def text(self) -> str:
        """Render the action and any reason or follow-up."""
        suffix = f". {self.note}" if self.note else ""
        return f"{self.action.capitalize()} {self.path}{suffix}"


@dataclass(frozen=True)
class InitResult:
    """Repository and skill install outcome."""

    changes: tuple[InstallChange, ...]
    invitation: str = _INVITATION
    staging_hint: str | None = None

    @property
    def blocked(self) -> bool:
        """Whether a conflicting skill prevented installation."""
        return any(change.action == "conflict" for change in self.changes)

    def text(self) -> str:
        """Render the planned or completed actions and the agent invitation."""
        lines = [change.text() for change in self.changes]
        if self.blocked:
            return "\n".join(lines)
        if self.staging_hint is not None:
            lines.append(self.staging_hint)
        return "\n".join([*lines, self.invitation])


@dataclass(frozen=True)
class UpgradeResult:
    """Skill refresh outcome and observed server release."""

    changes: tuple[InstallChange, ...]
    release: release.ReleaseStatus

    def text(self) -> str:
        """Render the installed builds and any owner restart instruction."""
        status = self.release
        lines = [change.text() for change in self.changes]
        lines.append(f"CLI build: {status.cli}")
        if status.server is None:
            lines.append("Server is stopped. Start it in the owner terminal with `board up`.")
        elif status.restart_required:
            lines.extend((
                f"Server build: {status.server}",
                f"Restart in the owner terminal with `{release.RESTART_COMMAND}`, then run `board upgrade` again.",
            ))
        elif status.server == status.cli and status.cli != "unknown":
            lines.append(f"Server and CLI match: {status.server}")
        else:
            lines.append(f"Server build could not be verified: {status.server}")
        return "\n".join(lines)


def _write_new(path: Path, data: bytes, *, mode: int, dry_run: bool) -> InstallChange:
    if path.exists() or path.is_symlink():
        return InstallChange(path, "kept")
    if dry_run:
        return InstallChange(path, "would create")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix=".board-init-") as staging:
        candidate = Path(staging) / path.name
        candidate.write_bytes(data)
        candidate.chmod(mode)
        try:
            os.link(candidate, path)
        except FileExistsError:
            return InstallChange(path, "kept")
    return InstallChange(path, "created")


def _link_skill(path: Path, source: Path, *, dry_run: bool, dev: bool, policy: _LinkPolicy) -> InstallChange:
    note = _DEV_WARNING if dev else ""
    if release.matches_skill(path, source):
        return InstallChange(path, "kept", note)
    if path.is_symlink():
        if policy == "preserve":
            return InstallChange(path, "conflict", "Symlink points elsewhere. To replace it, rerun board init --force.")
        if dry_run:
            return InstallChange(path, "would update", note)
        with TemporaryDirectory(dir=path.parent, prefix=".board-skill-") as staging:
            candidate = Path(staging) / path.name
            candidate.symlink_to(source, target_is_directory=True)
            if path.is_symlink():
                candidate.replace(path)
                return InstallChange(path, "updated", note)
    if path.exists():
        if policy != "upgrade":
            kind = "Directory" if path.is_dir() else "File"
            return InstallChange(path, "conflict", f"{kind} already exists. Move it aside and rerun board init.")
        return InstallChange(path, "kept", "Move this local skill aside and run board upgrade to replace it.")
    if dry_run:
        return InstallChange(path, "would create", note)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(source, target_is_directory=True)
    except FileExistsError:
        if policy != "upgrade" and not release.matches_skill(path, source):
            return InstallChange(path, "conflict", "Skill destination changed. Rerun board init --dry-run.")
        return InstallChange(path, "kept", note)
    return InstallChange(path, "created", note)


def install_skills(
    *,
    policy: _LinkPolicy = "upgrade",
    dry_run: bool = False,
    dev: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> tuple[InstallChange, ...]:
    """Link detected tools to the packaged skill without replacing local directories."""
    source = release.packaged_skill()
    if not (source / "SKILL.md").is_file():
        raise release.MissingSkillPackage()
    locations = release.skill_locations(home=home, tool_dirs=tool_dirs)
    editable = release.is_dev_skill(source)
    if editable and not dev:
        return tuple(InstallChange(path, "skipped", _WHEEL_HINT) for path in locations)
    return tuple(_link_skill(path, source, dry_run=dry_run, dev=editable, policy=policy) for path in locations)


def _staging_hint(root: Path, *, install_ci: bool) -> str | None:
    try:
        git(root, "check-ignore", "--quiet", "--", _GATE_CONFIG)
    except NotGitRoot:
        return None
    paths = [_GATE_CONFIG, _GATE_WORKFLOW] if install_ci else [_GATE_CONFIG]
    return "git add -f " + " ".join(paths)


def init_repository(
    directory: Path,
    *,
    install_ci: bool = True,
    force: bool = False,
    dry_run: bool = False,
    dev: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> InitResult:
    """Set up a Git checkout and install the agent skill for detected tools."""
    root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve(strict=True)
    templates = files("agent_board").joinpath("templates")
    script = release.packaged_skill() / "scripts/gate.sh"
    assets = [
        (root / _GATE_CONFIG, templates.joinpath("gate.conf"), 0o644),
        (root / "skills/agent-board/scripts/gate.sh", script, 0o755),
    ]
    if install_ci:
        assets.append((root / _GATE_WORKFLOW, templates.joinpath("gate-rules.yml"), 0o644))
    for path, _, _ in assets:
        if not path.parent.resolve().is_relative_to(root):
            raise UnsafeInstallPath()
    policy: _LinkPolicy = "force" if force else "preserve"
    plan = install_skills(policy=policy, dry_run=True, dev=dev, home=home, tool_dirs=tool_dirs)
    conflicts = tuple(change for change in plan if change.action == "conflict")
    if conflicts:
        return InitResult(conflicts)
    changes = tuple(
        _write_new(path, asset.read_bytes(), mode=mode, dry_run=dry_run)
        for path, asset, mode in assets
    )
    skills = plan if dry_run else install_skills(policy=policy, dev=dev, home=home, tool_dirs=tool_dirs)
    return InitResult(changes + skills, staging_hint=_staging_hint(root, install_ci=install_ci))


def upgrade_installation(
    paths: Paths,
    *,
    dev: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> UpgradeResult:
    """Refresh the tool links and check the server without starting or stopping it."""
    changes = install_skills(dev=dev, home=home, tool_dirs=tool_dirs)
    status = release.check_release(release.probe_server_build(paths), home=home, tool_dirs=tool_dirs)
    return UpgradeResult(changes, status)


@dataclass(frozen=True)
class UninstallResult:
    """Files and skill links removed, or kept because they are not the ones init wrote."""

    changes: tuple[InstallChange, ...]

    def text(self, paths: Paths | None = None) -> str:
        """Render the actions and how to stop the service and delete board state."""
        lines = [change.text() for change in self.changes] or ["Nothing from board init was found."]
        lines.append("Uninstall does not stop the board or delete its state.")
        lines.append("To remove them, run `board down` in the owner terminal, then delete these directories:")
        paths = paths or Paths()
        lines.extend(f"  {directory}" for directory in (paths.home, paths.state))
        return "\n".join(lines)


def _project_assets(root: Path, *, install_ci: bool = True) -> list[tuple[Path, bytes]]:
    templates = files("agent_board").joinpath("templates")
    assets = [
        (root / _GATE_CONFIG, templates.joinpath("gate.conf").read_bytes()),
        (root / "skills/agent-board/scripts/gate.sh", (release.packaged_skill() / "scripts/gate.sh").read_bytes()),
    ]
    if install_ci:
        assets.append((root / _GATE_WORKFLOW, templates.joinpath("gate-rules.yml").read_bytes()))
    return assets


def _remove_project_file(root: Path, path: Path, expected: bytes, *, dry_run: bool) -> InstallChange | None:
    if not path.parent.resolve().is_relative_to(root) or path.is_symlink() or not path.exists():
        return None if not path.is_symlink() and not path.exists() else InstallChange(path, "kept", "Not a file board init wrote.")
    if not path.is_file() or path.read_bytes() != expected:
        return InstallChange(path, "kept", "Changed since board init. Remove it yourself if you no longer want it.")
    if dry_run:
        return InstallChange(path, "would remove")
    path.unlink()
    for parent in path.parents:
        if parent == root or not parent.is_relative_to(root):
            break
        try:
            parent.rmdir()
        except OSError:
            break
    return InstallChange(path, "removed")


def _remove_skill_link(path: Path, source: Path, *, dry_run: bool) -> InstallChange | None:
    if not path.is_symlink():
        if path.exists():
            return InstallChange(path, "kept", "Not a link to this package's skill.")
        return None
    if not release.matches_skill(path, source):
        return InstallChange(path, "kept", "Link points elsewhere.")
    if dry_run:
        return InstallChange(path, "would remove")
    path.unlink()
    return InstallChange(path, "removed")


def uninstall_repository(
    directory: Path,
    *,
    dry_run: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> UninstallResult:
    """Undo board init: unchanged project files and skill links to this package's skill."""
    root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve(strict=True)
    changes = [
        _remove_project_file(root, path, data, dry_run=dry_run)
        for path, data in _project_assets(root)
    ]
    source = release.packaged_skill()
    changes.extend(
        _remove_skill_link(path, source, dry_run=dry_run)
        for path in release.all_skill_locations(home=home, tool_dirs=tool_dirs)
    )
    return UninstallResult(tuple(change for change in changes if change is not None))


class _CommandOutput(Protocol):
    def show(self, result: dict[str, object], text: str) -> None: ...


def execute_cli(args: Namespace, paths: Paths, output: _CommandOutput) -> int:
    """Run the local installation command before resolving a board identity."""
    code = 0
    if args.command == "init":
        result = init_repository(Path.cwd(), install_ci=not args.no_ci, dry_run=args.dry_run, dev=args.dev, force=args.force)
        text = result.text()
        if result.blocked:
            code = 3
    elif args.command == "uninstall":
        text = uninstall_repository(Path.cwd(), dry_run=args.dry_run).text(paths)
    else:
        text = upgrade_installation(paths, dev=args.dev).text()
    output.show({"text": text}, text)
    return code
