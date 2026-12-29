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
import sys
from tempfile import TemporaryDirectory
from typing import Literal, Protocol

from . import cli_lifecycle, install_mcp, release
from .errors import BoardError, NotGitRoot
from .paths import Paths
from .store_repo import git

_GATE_CONFIG = ".board/gate.conf"
_GATE_SCRIPT = "skills/agent-board/scripts/gate.sh"
_GATE_WORKFLOW = ".github/workflows/agent-board-gate.yml"
_INVITATION = ""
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
class ToolRow:
    """Explain a tool's skill destination in both the preview and the install report."""

    tool: str
    evidence: tuple[str, ...]
    destination: Path
    action: str

    def text(self) -> str:
        """Render this tool on a single line."""
        return f"{self.tool} | {', '.join(self.evidence) or 'no detection signal'} | {self.destination} | {self.action}"

    def json(self) -> dict[str, object]:
        """Render the same fields as the text row."""
        return {"tool": self.tool, "evidence": self.evidence, "destination": str(self.destination), "action": self.action}


@dataclass(frozen=True)
class InitResult:
    """Repository and skill install outcome."""

    changes: tuple[InstallChange, ...]
    invitation: str = _INVITATION
    staging_hint: str | None = None
    tools: tuple[ToolRow, ...] = ()

    @property
    def blocked(self) -> bool:
        """Whether a conflicting skill prevented installation."""
        return any(change.action == "conflict" for change in self.changes)

    def text(self) -> str:
        """Render the planned or completed actions and the agent invitation."""
        destinations = {row.destination for row in self.tools}
        lines = [change.text() for change in self.changes if change.path not in destinations]
        lines.extend(row.text() for row in self.tools)
        if self.blocked:
            return "\n".join(lines)
        if self.staging_hint is not None:
            lines.append(self.staging_hint)
        if self.invitation:
            lines.append(self.invitation)
        return "\n".join(lines)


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


def _tracking_reason(path: Path) -> str:
    # A skills folder, a tool config or HOME itself can be a dotfiles checkout.
    for parent in path.parents:
        marker = parent / ".git"
        if not os.path.lexists(marker):
            continue
        try:
            tracked = git(parent, "--literal-pathspecs", "ls-files", "--cached", "--", path.relative_to(parent).as_posix())
        except NotGitRoot:
            return "Cannot verify Git tracking."
        if tracked:
            return "Git tracks this destination."
    return ""


def _check_skill_parents(path: Path, home: Path | None) -> None:
    # Start at HOME for default paths. For an external XDG root, check that root too.
    base = path.parent.parent.parent
    if home is not None and path.is_relative_to(home):
        base = home
    elif path.parent.parent.name == "opencode":
        base = base.parent
    with _path_errors():
        _check_ancestors(base, path.relative_to(base).parts)


def _link_skill(
    path: Path, source: Path, *, dry_run: bool, dev: bool, policy: _LinkPolicy, home: Path | None, create_config: bool,
) -> InstallChange:
    _check_skill_parents(path, home)
    note = _DEV_WARNING if dev else ""
    if release.matches_skill(path, source):
        return InstallChange(path, "kept", note)
    reason = _tracking_reason(path)
    if reason:
        return InstallChange(path, "conflict", reason)
    if path.is_symlink():
        old_target = path.readlink()
        if policy == "preserve":
            return InstallChange(path, "conflict", "Symlink points elsewhere. To replace it, rerun board init --force.")
        note = f"Previous target: {old_target}. {note}".rstrip()
        if dry_run:
            return InstallChange(path, "would update", note)
        with TemporaryDirectory(dir=path.parent, prefix=".board-skill-") as staging:
            candidate = Path(staging) / path.name
            candidate.symlink_to(source, target_is_directory=True)
            _check_skill_parents(path, home)
            if path.is_symlink() and path.readlink() == old_target and not _tracking_reason(path):
                candidate.replace(path)
                return InstallChange(path, "updated", note)
            return InstallChange(path, "conflict", "Skill destination changed. Rerun board init --dry-run.")
    if path.exists():
        if policy != "upgrade":
            kind = "Directory" if path.is_dir() else "File"
            return InstallChange(path, "conflict", f"{kind} already exists. Move it aside and rerun board init.")
        return InstallChange(path, "kept", "Move this local skill aside and run board upgrade to replace it.")
    if dry_run:
        return InstallChange(path, "would create", note)
    _check_skill_parents(path, home)
    if policy == "upgrade":
        return InstallChange(path, "skipped", "The link no longer exists.")
    try:
        path.parent.mkdir(parents=create_config, exist_ok=True)
    except FileNotFoundError:
        return InstallChange(path, "skipped", "Tool configuration no longer exists.")
    _check_skill_parents(path, home)
    reason = _tracking_reason(path)
    if reason:
        return InstallChange(path, "conflict", reason)
    try:
        path.symlink_to(source, target_is_directory=True)
    except FileExistsError:
        if not release.matches_skill(path, source):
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
    """Refresh existing skill links, or install into explicitly supplied destinations."""
    anchor = home if home is not None or tool_dirs is not None else Path.home()
    locations = release.all_skill_locations(home=home, tool_dirs=tool_dirs)
    for path in locations:
        _check_skill_parents(path, anchor)
    source = release.packaged_skill()
    if not (source / "SKILL.md").is_file():
        raise release.MissingSkillPackage()
    if policy == "upgrade":
        locations = tuple(path for path in locations if os.path.lexists(path))
    editable = release.is_dev_skill(source)
    if editable and not dev:
        return tuple(InstallChange(path, "skipped", _WHEEL_HINT) for path in locations)
    return tuple(
        _link_skill(path, source, dry_run=dry_run, dev=editable, policy=policy, home=anchor, create_config=True)
        for path in locations
    )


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


def _init_skills(
    locations: tuple[release.ToolLocation, ...], source: Path, *, policy: _LinkPolicy,
    dry_run: bool, dev: bool, home: Path, link: tuple[str, ...],
) -> tuple[tuple[InstallChange, ...], tuple[ToolRow, ...]]:
    changes = []
    rows = []
    editable = release.is_dev_skill(source)
    for location in locations:
        path = location.path
        _check_skill_parents(path, home)
        explicit = location.tool in link
        evidence = location.evidence + (("explicit request",) if explicit else ())
        if not evidence:
            action = "skipped (tool not detected)"
        elif not explicit and not path.parent.parent.is_dir():
            action = f"skipped (missing config {path.parent.parent}; run the tool once or use --link-skills {location.tool})"
        else:
            create_parent = not path.parent.exists()
            create_config = not path.parent.parent.exists()
            if editable and not dev:
                change = InstallChange(path, "skipped", _WHEEL_HINT)
            else:
                change = _link_skill(
                    path, source, dry_run=dry_run, dev=editable, policy=policy, home=home, create_config=explicit,
                )
            changes.append(change)
            actions = {
                "would create": "would create parent and link" if create_parent else "would create link",
                "created": "created parent and linked" if create_parent else "linked",
                "kept": "already correct", "updated": "linked", "would update": "would replace link",
            }
            action = actions.get(change.action, change.action)
            if create_config and change.action in ("would create", "created"):
                action += f" (including config {path.parent.parent})"
            if change.note:
                action += f" ({change.note})"
        rows.append(ToolRow(location.tool, evidence, path, action))
    return tuple(changes), tuple(rows)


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
    locations = release.discover_tools(home=home) if tool_dirs is None else ()
    source = release.packaged_skill()
    if not (source / "SKILL.md").is_file():
        raise release.MissingSkillPackage()

    def skills(preview: bool) -> tuple[tuple[InstallChange, ...], tuple[ToolRow, ...]]:
        if tool_dirs is not None:
            return install_skills(policy=policy, dry_run=preview, dev=dev, home=home, tool_dirs=tool_dirs), ()
        return _init_skills(locations, source, policy=policy, dry_run=preview, dev=dev, home=home or Path.home(), link=link_skills)

    plan, rows = skills(True)
    if any(change.action == "conflict" for change in plan):
        return InitResult(plan, tools=rows)
    changes = [
        _write_new(root / relative, asset.read_bytes(), mode=mode, dry_run=dry_run)
        for relative, asset, mode in assets
    ]
    if not dry_run:
        plan, rows = skills(False)
    return InitResult((*changes, *plan), staging_hint=_staging_hint(root, install_ci=install_ci), tools=rows)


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
        if path.parent.is_dir() and not path.parent.is_symlink():
            steps.append(InstallChange(path.parent, "kept", "Skill directory ownership is unknown."))
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        _check_skill_parents(path, home or (Path.home() if tool_dirs is None else None))
        if not stat.S_ISLNK(info.st_mode):
            steps.append(InstallChange(path, "kept", "Not a link to this package's skill."))
            continue
        with _directory(path.parent.parent, (path.parent.name,)) as directory:
            target = _owned_target(directory, path.name, source)
        if target is None:
            steps.append(InstallChange(path, "kept", "Link points elsewhere."))
        elif reason := _tracking_reason(path):
            steps.append(InstallChange(path, "kept", reason))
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
            if reason := _tracking_reason(path):
                return InstallChange(path, "kept", reason)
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
    binding = None
    mcp: tuple[install_mcp.McpChange, ...] = ()
    record = install_mcp.record_path(paths.home)
    if args.command == "init":
        from .install_attach import setup

        result, binding, text, blocked = setup(args, paths)
        if blocked:
            code = 3
            if not any(line.startswith("Next:") for line in text.splitlines()):
                text = text.rstrip() + "\nNext: board init"
        else:
            from .install_setup import finish_setup

            text, mcp = finish_setup(args, paths, result, binding, text)
    elif args.command == "uninstall":
        mcp = install_mcp.remove(record=record, home=Path.home(), dry_run=args.dry_run)
        text = uninstall_repository(Path.cwd(), dry_run=args.dry_run).text(paths)
    else:
        text = upgrade_installation(paths, dev=args.dev).text()
    if mcp and args.command == "uninstall":
        text = "\n".join([*(change.text() for change in mcp), text])
    payload: dict[str, object] = {"text": text}
    if args.command == "init":
        payload["tools"] = [row.json() for row in result.tools]
    if binding is not None:
        payload["binding"] = binding
    if mcp:
        payload["mcp"] = [change.json() for change in mcp]
    streamed = (
        args.command == "init"
        and not bool(getattr(args, "json", False))
        and cli_lifecycle.owner_terminal()
        and sys.stdout.isatty()
    )
    if not streamed:
        output.show(payload, text)
    return code


def _project_root() -> Path:
    try:
        return Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve(strict=True)
    except NotGitRoot:
        return Path.cwd()
