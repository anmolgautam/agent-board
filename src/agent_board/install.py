"""Install repository gate assets and per-user agent skill links."""

from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import errno
from importlib.resources import files
from importlib.resources.abc import Traversable
import os
from pathlib import Path, PurePosixPath
import shlex
import stat
from tempfile import TemporaryDirectory
from typing import Literal, Protocol

from . import release
from .errors import BoardError, NotGitRoot
from .paths import Paths
from .store_repo import git

_GATE_CONFIG = ".board/gate.conf"
_GATE_SCRIPT = "skills/agent-board/scripts/gate.sh"
_GATE_WORKFLOW = ".github/workflows/agent-board-gate.yml"
_INVITATION = "Use the agent-board skill and join the Agent Board channel demo."
_DEV_WARNING = "Dev checkout: the skill links follow the working tree."
_WHEEL_HINT = "From an Agent Board checkout, run python -m pip install ., then run board upgrade, or pass --dev for this checkout."
_Action = Literal["created", "updated", "kept", "would create", "would update", "skipped", "conflict", "removed", "would remove"]
_LinkPolicy = Literal["preserve", "force", "upgrade"]


class UnsafeInstallPath(BoardError):
    """An install path loops, traverses a symlinked parent, or escapes the project checkout."""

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
    link_hint: str | None = None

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
        if self.link_hint is not None:
            lines.append(self.link_hint)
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
    link: tuple[str, ...] = (),
) -> tuple[InstallChange, ...]:
    """Link detected tools, and any tool named in ``link``, to the packaged skill without replacing local directories."""
    with _path_errors():
        for path in release.all_skill_locations(home=home, tool_dirs=tool_dirs):
            _check_ancestors(path.parent.parent, (path.parent.name, path.name))
    source = release.packaged_skill()
    if not (source / "SKILL.md").is_file():
        raise release.MissingSkillPackage()
    locations = release.skill_locations(home=home, tool_dirs=tool_dirs, link=link)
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


def _assets(*, install_ci: bool = True) -> list[tuple[str, Traversable, int]]:
    templates = files("agent_board").joinpath("templates")
    assets = [
        (_GATE_CONFIG, templates.joinpath("gate.conf"), 0o644),
        (_GATE_SCRIPT, release.packaged_skill() / "scripts/gate.sh", 0o755),
    ]
    if install_ci:
        assets.append((_GATE_WORKFLOW, templates.joinpath("gate-rules.yml"), 0o644))
    return assets


@contextmanager
def _path_errors() -> Iterator[None]:
    """Report symlink loops and redirected parents as the path-free unsafe path error."""
    try:
        yield
    except RuntimeError:
        raise UnsafeInstallPath() from None
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafeInstallPath() from None
        raise


def _check_ancestors(base: Path, parts: tuple[str, ...]) -> None:
    """Refuse a destination with a symlinked directory between base and its final name."""
    current = base
    for part in parts[:-1]:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return
        if stat.S_ISLNK(mode):
            raise UnsafeInstallPath()


def _check_project_path(root: Path, relative: str) -> None:
    path = root / relative
    with _path_errors():
        if not path.parent.resolve().is_relative_to(root):
            raise UnsafeInstallPath()
        _check_ancestors(root, PurePosixPath(relative).parts)


def _link_hint(home: Path | None, link: tuple[str, ...]) -> str | None:
    skipped = release.undetected_tools(home=home, link=link)
    if not skipped:
        return None
    options = " ".join(f"--link-skills {name}" for name in skipped)
    return (
        f"No skill link for {', '.join(skipped)}: a config directory exists but the tool was not detected. "
        f"To link the skill, run board init {options}."
    )


def init_repository(
    directory: Path,
    *,
    install_ci: bool = True,
    force: bool = False,
    dry_run: bool = False,
    dev: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
    link_skills: tuple[str, ...] = (),
) -> InitResult:
    """Set up a Git checkout and install the agent skill for detected tools and those in ``link_skills``."""
    root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve(strict=True)
    assets = _assets(install_ci=install_ci)
    for relative, _, _ in assets:
        _check_project_path(root, relative)
    policy: _LinkPolicy = "force" if force else "preserve"
    plan = install_skills(policy=policy, dry_run=True, dev=dev, home=home, tool_dirs=tool_dirs, link=link_skills)
    conflicts = tuple(change for change in plan if change.action == "conflict")
    if conflicts:
        return InitResult(conflicts)
    changes = [
        _write_new(root / relative, asset.read_bytes(), mode=mode, dry_run=dry_run)
        for relative, asset, mode in assets
    ]
    skills = plan if dry_run else install_skills(
        policy=policy, dev=dev, home=home, tool_dirs=tool_dirs, link=link_skills,
    )
    return InitResult(
        (*changes, *skills),
        staging_hint=_staging_hint(root, install_ci=install_ci),
        link_hint=None if tool_dirs is not None else _link_hint(home, link_skills),
    )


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
    """Per-user skill actions and the project files left in place."""

    skill_links: tuple[InstallChange, ...]
    project_files: tuple[InstallChange, ...]
    root: Path

    @property
    def changes(self) -> tuple[InstallChange, ...]:
        """All filesystem outcomes, including retained project files."""
        return self.project_files + self.skill_links

    def text(self, paths: Paths | None = None) -> str:
        """Render the actions and how to stop the service and delete board state."""
        lines = [change.text() for change in self.skill_links]
        if not self.changes:
            lines.append("Nothing from board init was found.")
        lines.append("Uninstall does not stop the board or delete its state.")
        lines.append("To remove them, run `board down` in the owner terminal, then delete these directories:")
        paths = paths or Paths()
        lines.extend(f"  {directory}" for directory in (paths.home, paths.state))
        if self.project_files:
            lines.append("Run these commands from the checkout root, or from the current directory if Git could not find a checkout.")
            lines.extend(f"{file.path.relative_to(self.root)}  {file.note}" for file in self.project_files)
            lines.append("Uninstall left these project files in place.")
        return "\n".join(lines)


@contextmanager
def _directory(base: Path, parts: tuple[str, ...]) -> Iterator[int]:
    """Open base, then each directory below it without following a symlink."""
    descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def _project_file_status(path: Path, template: Traversable) -> str | None:
    """Compare regular files, flag final symlinks as changed and omit other entries."""
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(mode):
        return "changed since init"
    if not stat.S_ISREG(mode):
        return None
    try:
        expected = template.read_bytes()
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            matches = stat.S_ISREG(os.fstat(descriptor).st_mode) and stream.read(len(expected) + 1) == expected
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise
        return "could not compare"
    return "matches what init writes now" if matches else "changed since init"


def _list_project(root: Path) -> tuple[InstallChange, ...]:
    listing = []
    for relative, template, _ in _assets():
        path = root / relative
        status = _project_file_status(path, template)
        if status is None:
            continue
        if not _inside_project(path.parent, root):
            listing.append(InstallChange(path, "kept", f"{status}  Parent directory is outside this checkout."))
            continue
        try:
            git(root, "ls-files", "--error-unmatch", "--", relative)
            command = "git rm"
        except NotGitRoot:
            command = "rm"
        listing.append(InstallChange(path, "kept", f"{status}  {command} -- {shlex.quote(relative)}"))
    return tuple(listing)


@dataclass(frozen=True)
class _Removal:
    """A skill link that pointed at this package during planning."""

    path: Path
    source: Path
    link_stat: os.stat_result
    target: str


def _owned_target(directory: int, name: str, source: Path) -> str | None:
    """Verify the link in the open directory and preserve its original target spelling."""
    try:
        target = os.readlink(name, dir_fd=directory)
        try:
            target_stat = os.stat(target, dir_fd=directory)
        except OSError:
            return None
        if release.skill_target_matches(Path(target), target_stat, source):
            return target
    except (FileNotFoundError, PermissionError):
        pass
    except OSError as error:
        if error.errno != errno.EINVAL:  # readlink found a non-link in its place.
            raise
    return None


def _inside_project(directory: Path, root: Path) -> bool:
    # Compare directory identities so case variants and config-root aliases also count.
    directory = directory.resolve()
    for ancestor in (directory, *directory.parents):
        try:
            if root.samefile(ancestor):
                return True
        except FileNotFoundError:
            continue
    return False


def _plan_skills(root: Path | None, home: Path | None, tool_dirs: tuple[Path, ...] | None) -> list[InstallChange | _Removal]:
    source = release.packaged_skill()
    steps: list[InstallChange | _Removal] = []
    for path in release.all_skill_locations(home=home, tool_dirs=tool_dirs):
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        _check_ancestors(path.parent.parent, (path.parent.name, path.name))
        if not stat.S_ISLNK(info.st_mode):
            steps.append(InstallChange(path, "kept", "Not a link to this package's skill."))
            continue
        with _directory(path.parent.parent, (path.parent.name,)) as directory:
            target = _owned_target(directory, path.name, source)
        if target is None:
            steps.append(InstallChange(path, "kept", "Link points elsewhere."))
        elif root is not None and _inside_project(path.parent, root):
            steps.append(InstallChange(path, "kept", "Skill link is inside the project."))
        else:
            steps.append(_Removal(path, source, info, target))
    return steps


def _remove(step: _Removal) -> InstallChange:
    """Re-read the planned link through the same directory handle used for unlink."""
    path = step.path
    kept = InstallChange(path, "kept", "No longer the planned link to this package's skill.")
    try:
        with _directory(path.parent.parent, (path.parent.name,)) as directory:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not os.path.samestat(info, step.link_stat):
                return kept
            if _owned_target(directory, path.name, step.source) != step.target:
                return kept
            # A swap between this check and unlink is accepted for this local, single-user CLI.
            # This also covers a tool config directory moved into the checkout during uninstall.
            os.unlink(path.name, dir_fd=directory)
    except FileNotFoundError:
        return kept
    return InstallChange(path, "removed")


def uninstall_repository(
    directory: Path,
    *,
    dry_run: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> UninstallResult:
    """List project files and remove skill links that still point to this package.

    Every candidate is validated before the first deletion, so a refused path leaves everything in place.
    """
    with _path_errors():
        try:
            root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve(strict=True)
        except NotGitRoot:
            root = directory.resolve(strict=True)
            protected_root = None
        else:
            protected_root = None if _inside_project(home or Path.home(), root) else root
        project_files = _list_project(root)
        steps = _plan_skills(protected_root, home, tool_dirs)
        links = []
        for step in steps:
            if isinstance(step, InstallChange):
                links.append(step)
            elif dry_run:
                links.append(InstallChange(step.path, "would remove"))
            else:
                links.append(_remove(step))
    return UninstallResult(tuple(links), project_files, root)


class _CommandOutput(Protocol):
    def show(self, result: dict[str, object], text: str) -> None: ...


def execute_cli(args: Namespace, paths: Paths, output: _CommandOutput) -> int:
    """Run the local installation command before resolving a board identity."""
    code = 0
    if args.command == "init":
        result = init_repository(
            Path.cwd(), install_ci=not args.no_ci, dry_run=args.dry_run, dev=args.dev, force=args.force,
            link_skills=tuple(args.link_skills or ()),
        )
        text = result.text()
        if result.blocked:
            code = 3
    elif args.command == "uninstall":
        text = uninstall_repository(Path.cwd(), dry_run=args.dry_run).text(paths)
    else:
        text = upgrade_installation(paths, dev=args.dev).text()
    output.show({"text": text}, text)
    return code
