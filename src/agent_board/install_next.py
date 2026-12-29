"""The last line of `board init`: the one next step, worked out from what is there when the command ends."""

from argparse import Namespace
from collections.abc import Sequence
import os
from pathlib import Path
import re
import shlex
from typing import cast

from .cli_lifecycle import owner_terminal
from .errors import BoardError, InvalidInput, NotGitRoot
from .install import InstallChange, UnsafeInstallPath, project_root
from .install_look import GATE_FILES, App, Attached, Places, attach_request, harmless, look_at_attached, runs, short, uncommitted_gate
from .paths import Paths
from .release import all_skill_locations

_MAX_NAME = 40


def init_command(args: Namespace, **changes: object) -> str:
    """Write the command again, ready to paste, with the options that were given and these ``changes``."""
    given = {**vars(args), "dry_run": False, **changes}
    words = ["board", "init", *(f"--{name.replace('_', '-')}" for name in ("force", "no_ci", "dev") if given.get(name))]
    for name in ("link_skills", "mcp"):
        for value in cast("list[str] | None", given.get(name)) or ():
            words += [f"--{name.replace('_', '-')}", value]
    words += [word for name in ("channel", "branch") if given.get(name) is not None for word in (f"--{name}", str(given[name]))]
    return shlex.join([*words, *(f"--{name.replace('_', '-')}" for name in ("create_branch", "dry_run") if given.get(name))])


def paste_line(folder: str, channel: str, role: str) -> str:
    """Write the invitation that an agent understands."""
    return f"Use the Agent Board skill in {folder}. Join channel {channel} as {role}."


def next_step(args: Namespace, paths: Paths, root: Path, apps: Sequence[App], place: Attached | None) -> str:
    """Name the next step. ``place`` is the channel that this run attached; without it the board is asked."""
    if waiting := uncommitted_gate(root):
        names = shlex.join(os.path.relpath(root / name) for name in waiting)
        return f'git add -f {names} && git commit --only -m "Add the Agent Board gate" -- {names}'
    places = Places((place,)) if place is not None else look_at_attached(paths, root)
    if places is None:
        # Only the owner's terminal may ask. There, a board that runs and gives no answer has a check of its own.
        return "board status" if owner_terminal() and runs(paths) else "board up"
    if not places.items:
        return attach_command(args, paths, root)
    free = places.items[0]
    if free.lead is not None:
        # One lead is enough to work. An open seat in another channel may be an old one that nobody wants filled.
        return "board open"
    folder, first = short(free.checkout), next((app.label for app in apps if app.found), None)
    line = paste_line(folder, free.channel, "lead")
    return f"open {first or 'Claude Code, Codex, Grok Build or OpenCode'} in {folder} and paste: {line}"


def attach_command(args: Namespace, paths: Paths, root: Path, *, avoid: str | None = None) -> str:
    """Write an attach command that works as it stands: a free channel, a working branch, and the options that the gate needs."""
    base = _plain_name(root.name)
    options = [] if os.path.lexists(root / GATE_FILES[2]) else ["--no-ci"]
    options += ["--dev"] if getattr(args, "dev", False) else []
    for number in range(1, 10):
        name = base if number == 1 else f"{base}-{number}"
        if name != avoid and _is_free(paths, root, name):
            break
    return shlex.join(["board", "init", *options, "--channel", name, "--branch", f"{name}-work", "--create-branch"])


def _is_free(paths: Paths, root: Path, channel: str) -> bool:
    try:
        reply = attach_request(paths, None, channel=channel, repo=str(root), branch=f"{channel}-work", create_branch=True, dry_run=True)
    except BoardError:
        return True  # Nobody can tell now. The attach itself checks it again.
    return reply.get("reason") not in {"channel_bound_elsewhere", "branch_mismatch"}


def spare_place() -> Path:
    """Find a free place in the home folder for a skill of the owner's own."""
    names = ("agent-board-skill-old", *(f"agent-board-skill-old-{number}" for number in range(2, 1000)))
    return next(path for name in names if not os.path.lexists(path := Path.home() / name))


def after_conflict(args: Namespace, change: InstallChange, spare: Path) -> str:
    """Name what the owner does about a skill that is in the way. ``spare`` is where their own one can go."""
    place, again = shlex.quote(str(change.path)), init_command(args)
    if "Symlink points elsewhere" in change.note:
        return init_command(args, force=True, dry_run=True)
    if "already exists" in change.note:
        return f"mv {place} {shlex.quote(str(spare))} && {again}"
    if "Git tracks" in change.note:
        return f"take {short(change.path)} out of the Git checkout that tracks it, then run {again}"
    if "Cannot verify" in change.note:
        return f"repair the Git checkout around {short(change.path)}, then run {again}"
    return again


def after_refusal(args: Namespace, paths: Paths, root: Path, reason: str, checkout: str) -> str:
    """Name what the owner does after the board refused to attach the project."""
    match reason:
        case "unreachable":
            return "board up"
        case "branch_mismatch":
            return init_command(args, branch=None, create_branch=False)
        case "branch_missing":
            return init_command(args, create_branch=True)
        case "gate_files_uncommitted":
            if any(not os.path.lexists(root / name) for name in GATE_FILES[:2 if args.no_ci else 3]) or not uncommitted_gate(root):
                return init_command(args, channel=None, branch=None, create_branch=False)
            return next_step(args, paths, root, (), None)
        case "channel_bound_elsewhere":
            return attach_command(args, paths, root, avoid=args.channel)
        case "not_git_root":
            return f"cd {shlex.quote(checkout)} && {init_command(args)}"
    return init_command(args, branch=f"{_plain_name(args.channel)}-work", create_branch=True)


def _plain_name(name: str) -> str:
    """Turn a name into one that suits a channel and a branch, and needs no quotes."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower())[:_MAX_NAME].strip("-") or "project"


def _in_the_way() -> Path | None:
    """Find the link or file that stands where a folder of the project or of an app has to be."""
    home, root = Path.home(), project_root()
    for base, path in [(root, root / name) for name in GATE_FILES] + [(home, path) for path in all_skill_locations()]:
        for place in reversed(path.parents):
            if place.is_relative_to(base) and place != base and os.path.lexists(place) and (place.is_symlink() or not place.is_dir()):
                return place
    return None


def after_error(error: BoardError | None, args: Namespace) -> str:
    """Name the next step after an error ended the command, for the line below the error."""
    match error:
        case NotGitRoot():
            return "go to the folder of your project, which must be a Git checkout, and run board init there"
        case UnsafeInstallPath():
            place = _in_the_way()
            return f"put a real folder in the place of {harmless(short(place)) if place else 'the linked one'}, then run board init"
        case None:
            return "make sure that you can write in this project and in your home folder, then run board init"
        case InvalidInput() if getattr(args, "channel", None) is None:
            channel = _plain_name(Path.cwd().name)
            return init_command(args, channel=channel, branch=args.branch or f"{channel}-work")
    if error.code == "owner_terminal_only":
        return f"run this in your own terminal: {init_command(args)}"
    return "board status"
