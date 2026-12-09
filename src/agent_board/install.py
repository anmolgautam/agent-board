"""Install repository gate assets and per-user agent skill links."""

from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
from importlib.resources import files
from importlib.resources.abc import Traversable
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Literal, Protocol

from . import release
from .errors import BoardError, NotGitRoot
from .paths import Paths
from .store_repo import git

_GATE_CONFIG = ".board/gate.conf"
_GATE_SCRIPT = "skills/agent-board/scripts/gate.sh"
_GATE_WORKFLOW = ".github/workflows/agent-board-gate.yml"
_ASSET_PATHS = (_GATE_CONFIG, _GATE_SCRIPT, _GATE_WORKFLOW)
_ASSET_DIRECTORIES = frozenset(
    str(parent) for asset in _ASSET_PATHS for parent in PurePosixPath(asset).parents if str(parent) != "."
)
# The install record lists only what init created, so uninstall never removes a file that was already there.
_RECORD = ".board/installed.json"
_RECORD_SCHEMA = 1
_READ_LIMIT = 1024 * 1024
_CHANGED = "Changed since board init. Remove it yourself if you no longer want it."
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


def _missing_directories(root: Path, relative: str) -> list[str]:
    """List the directories above a project file that do not exist yet, outermost first."""
    parents = [str(parent) for parent in reversed(PurePosixPath(relative).parents) if str(parent) != "."]
    return [parent for parent in parents if not os.path.lexists(root / parent)]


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
    changes = []
    created: list[_Entry] = []
    for relative, asset, mode in assets:
        data = asset.read_bytes()
        missing = _missing_directories(root, relative)
        change = _write_new(root / relative, data, mode=mode, dry_run=dry_run)
        changes.append(change)
        if change.action == "created":
            created.extend(_Entry(parent, "directory") for parent in missing)
            created.append(_Entry(relative, "file", hashlib.sha256(data).hexdigest(), mode))
    if created:
        _record_created(root, created)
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


@dataclass(frozen=True)
class _Entry:
    """One project file or directory that board init created."""

    path: str
    kind: Literal["file", "directory"]
    sha256: str = ""
    mode: int = 0

    def as_json(self) -> dict[str, object]:
        """Render the entry for the install record."""
        if self.kind == "directory":
            return {"path": self.path, "kind": "directory"}
        return {"path": self.path, "kind": "file", "sha256": self.sha256, "mode": self.mode}


def _parse_entry(item: object) -> _Entry | None:
    if not isinstance(item, dict):
        return None
    path, kind, digest, mode = (item.get(key) for key in ("path", "kind", "sha256", "mode"))
    if kind == "directory" and path in _ASSET_DIRECTORIES:
        return _Entry(path, "directory")
    if kind != "file" or path not in _ASSET_PATHS or not isinstance(digest, str):
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or type(mode) is not int or not 0 <= mode <= 0o7777:
        return None
    return _Entry(path, "file", digest, mode)


def _parse_record(data: bytes) -> tuple[_Entry, ...] | None:
    """Return the recorded entries, or None when the record is not one init could have written.

    Entries may name only init's own files and their directories, so an edited or committed
    record can never make uninstall remove another file.
    """
    try:
        document = json.loads(data)
    except (ValueError, RecursionError):
        return None
    if not isinstance(document, dict) or document.get("schema") != _RECORD_SCHEMA:
        return None
    items = document.get("created")
    if not isinstance(items, list) or len(items) > len(_ASSET_PATHS) + len(_ASSET_DIRECTORIES):
        return None
    entries: list[_Entry] = []
    for item in items:
        entry = _parse_entry(item)
        if entry is None or any(entry.path == earlier.path for earlier in entries):
            return None
        entries.append(entry)
    return tuple(entries)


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


def _read_at(directory: int, name: str) -> bytes | None:
    """Read a regular file in an open directory, or return None for anything else."""
    if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
        return None
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return None
        return stream.read(_READ_LIMIT + 1)


def _present(path: Path) -> bool:
    """Whether anything sits at path. A symlink loop on the way raises ELOOP."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _same_file(path: Path, source: Path | None) -> bool:
    if source is None:
        return False
    try:
        return os.path.samefile(path, source)
    except OSError:
        return False


def _inspect(root: Path, relative: str, source: Path | None = None) -> InstallChange | bytes | None:
    """Read a project destination after the checks every removal needs; None when absent."""
    path = root / relative
    parts = PurePosixPath(relative).parts
    if not _present(path):
        return None
    _check_ancestors(root, parts)
    if _same_file(path, source):
        return InstallChange(path, "kept", "This is the Agent Board source.")
    with _directory(root, parts[:-1]) as directory:
        data = _read_at(directory, parts[-1])
    return data if data is not None else InstallChange(path, "kept", "Not a file board init wrote.")


def _record_created(root: Path, created: list[_Entry]) -> None:
    """Add newly created project entries to the install record, keeping the earlier ones."""
    path = root / _RECORD
    with _path_errors():
        found = _inspect(root, _RECORD)
    earlier = (_parse_record(found) if isinstance(found, bytes) else None) or ()
    known = {entry.path for entry in earlier}
    entries = [*earlier, *(entry for entry in created if entry.path not in known)]
    document = {"schema": _RECORD_SCHEMA, "created": [entry.as_json() for entry in entries]}
    with NamedTemporaryFile("w", dir=path.parent, prefix=".board-record-", delete=False, encoding="utf-8") as stream:
        json.dump(document, stream, indent=2)
        stream.write("\n")
    try:
        os.replace(stream.name, path)
    except OSError:
        Path(stream.name).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class _Removal:
    """One planned deletion, reached from base without following a symlink below it.

    Phases order execution: files and links first, then recorded directories outside the
    record's own directory, then the record, then the record's directory.
    """

    base: Path
    parts: tuple[str, ...]
    kind: Literal["file", "link", "directory"]
    shown: Path
    content: bytes | None = None
    phase: int = 0


_Step = InstallChange | _Removal


def _plan_recorded(root: Path, entries: tuple[_Entry, ...], record: bytes, sources: dict[str, Path]) -> list[_Step]:
    files = {entry.path: entry for entry in entries if entry.kind == "file"}
    steps: list[_Step] = []
    for relative in _ASSET_PATHS:
        found = _inspect(root, relative, sources.get(relative))
        entry = files.get(relative)
        if found is None or isinstance(found, InstallChange):
            steps.extend(() if found is None else (found,))
        elif entry is None:
            steps.append(InstallChange(root / relative, "kept", "Not created by board init."))
        elif hashlib.sha256(found).hexdigest() != entry.sha256:
            steps.append(InstallChange(root / relative, "kept", _CHANGED))
        else:
            steps.append(_Removal(root, PurePosixPath(relative).parts, "file", root / relative, found))
    record_directory = str(PurePosixPath(_RECORD).parent)
    steps.append(_Removal(root, PurePosixPath(_RECORD).parts, "file", root / _RECORD, record, phase=2))
    directories = [entry.path for entry in entries if entry.kind == "directory"]
    for relative in sorted(directories, key=lambda name: -len(PurePosixPath(name).parts)):
        path = root / relative
        if _present(path):
            _check_ancestors(root, PurePosixPath(relative).parts)
            if stat.S_ISDIR(os.lstat(path).st_mode):
                phase = 3 if _RECORD.startswith(relative + "/") or relative == record_directory else 1
                steps.append(_Removal(root, PurePosixPath(relative).parts, "directory", path, phase=phase))
    return steps


def _git_unchanged(root: Path, relative: str) -> bool | None:
    """Whether Git shows no change to a path (untracked counts as unchanged); None if Git cannot say."""
    try:
        status = git(root, "status", "--porcelain", "--", relative)
    except NotGitRoot:
        return None
    return all(line.startswith("?? ") for line in status.splitlines())


def _plan_legacy(root: Path, sources: dict[str, Path]) -> list[_Step]:
    """Plan removals for an install with no record: template bytes and a clean Git status, files only."""
    templates = {relative: source.read_bytes() for relative, source, _ in _assets()}
    steps: list[_Step] = []
    for relative in _ASSET_PATHS:
        path = root / relative
        found = _inspect(root, relative, sources.get(relative))
        if found is None or isinstance(found, InstallChange):
            steps.extend(() if found is None else (found,))
        elif found != templates[relative] or (unchanged := _git_unchanged(root, relative)) is False:
            steps.append(InstallChange(path, "kept", _CHANGED))
        elif unchanged is None:
            steps.append(InstallChange(path, "kept", "Git could not confirm it is unchanged. Remove it yourself if you no longer want it."))
        else:
            steps.append(_Removal(root, PurePosixPath(relative).parts, "file", path, found))
    return steps


def _plan_project(root: Path) -> list[_Step]:
    sources = {relative: source for relative, source, _ in _assets() if isinstance(source, Path)}
    found = _inspect(root, _RECORD)
    entries = _parse_record(found) if isinstance(found, bytes) else None
    if isinstance(found, bytes) and entries is not None:
        return _plan_recorded(root, entries, found, sources)
    steps: list[_Step] = []
    if found is not None:
        steps.append(InstallChange(root / _RECORD, "kept", "Install record could not be read. Remove it yourself if you no longer want it."))
    return steps + _plan_legacy(root, sources)


def _plan_skills(home: Path | None, tool_dirs: tuple[Path, ...] | None) -> list[_Step]:
    source = release.packaged_skill()
    steps: list[_Step] = []
    for path in release.all_skill_locations(home=home, tool_dirs=tool_dirs):
        if not _present(path):
            continue
        base, parts = path.parent.parent, (path.parent.name, path.name)
        _check_ancestors(base, parts)
        if not path.is_symlink():
            steps.append(InstallChange(path, "kept", "Not a link to this package's skill."))
        elif not release.matches_skill(path, source):
            steps.append(InstallChange(path, "kept", "Link points elsewhere."))
        else:
            steps.append(_Removal(base, parts, "link", path))
    return steps


def _remove(step: _Removal) -> InstallChange | None:
    """Delete one planned entry through directory handles, rechecking it first."""
    with _directory(step.base, step.parts[:-1]) as directory:
        name = step.parts[-1]
        if step.kind == "directory":
            try:
                os.rmdir(name, dir_fd=directory)
            except OSError as error:
                # A directory that still holds anything (or is gone already) stays as it is.
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                    raise
            return None
        mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
        unchanged = stat.S_ISLNK(mode) if step.kind == "link" else _read_at(directory, name) == step.content
        if not unchanged:
            return InstallChange(step.shown, "kept", _CHANGED)
        os.unlink(name, dir_fd=directory)
    return InstallChange(step.shown, "removed")


def uninstall_repository(
    directory: Path,
    *,
    dry_run: bool = False,
    home: Path | None = None,
    tool_dirs: tuple[Path, ...] | None = None,
) -> UninstallResult:
    """Undo board init: recorded unchanged project files and skill links to this package's skill.

    Every candidate is validated before the first deletion, so a refused path leaves everything in place.
    """
    root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve(strict=True)
    with _path_errors():
        steps = [*_plan_project(root), *_plan_skills(home, tool_dirs)]
        if dry_run:
            outcomes: dict[int, InstallChange | None] = {
                index: InstallChange(step.shown, "would remove") if step.kind != "directory" else None
                for index, step in enumerate(steps) if isinstance(step, _Removal)
            }
        else:
            removals = sorted(
                ((index, step) for index, step in enumerate(steps) if isinstance(step, _Removal)),
                key=lambda item: item[1].phase,
            )
            outcomes = {index: _remove(step) for index, step in removals}
    changes = (outcomes[index] if isinstance(step, _Removal) else step for index, step in enumerate(steps))
    return UninstallResult(tuple(change for change in changes if change is not None))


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
