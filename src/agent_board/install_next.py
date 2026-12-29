"""The last line of `board init`: the one next step, worked out from what is there when the command ends."""

from argparse import Namespace
from collections.abc import Sequence
import os
from pathlib import Path
import re
import shlex

from .cli_lifecycle import owner_terminal
from .errors import BoardError, InvalidInput, NotGitRoot
from .install import InstallChange, UnsafeInstallPath
from .install_look import GATE_FILES, Attached, App, attach_request, look_at_attached, runs, short, uncommitted_gate
from .paths import Paths

_MAX_NAME = 40


def init_command(args: Namespace, *more: str, without: Sequence[str] = ()) -> str:
    """Write the same command again, with the options that were given, ready to paste."""
    words = ["board", "init"]
    for name in ("force", "no_ci", "dev", "create_branch"):
        if getattr(args, name, False) and name not in without:
            words.append(f"--{name.replace('_', '-')}")
    for name in ("link_skills", "mcp"):
        for value in getattr(args, name, None) or ():
            if name not in without:
                words += [f"--{name.replace('_', '-')}", value]
    for name in ("channel", "branch"):
        if (value := getattr(args, name, None)) is not None and name not in without:
            words += [f"--{name}", value]
    return shlex.join([*words, *more])


def paste_line(folder: str, channel: str, role: str) -> str:
    """Write the invitation that an agent understands."""
    return f"Use the Agent Board skill in {folder}. Join channel {channel} as {role}."


def next_step(args: Namespace, paths: Paths, root: Path, apps: Sequence[App], place: Attached | None) -> str:
    """Name the next step. ``place`` is the channel that this run attached; without it the board is asked."""
    if waiting := uncommitted_gate(root):
        names = shlex.join(os.path.relpath(root / name) for name in waiting)
        return f'git add -f {names} && git commit --only -m "Add the Agent Board gate" -- {names}'
    places = [place] if place is not None else look_at_attached(paths, root)
    if places is None:
        # Only the owner's terminal may ask. There, a board that runs and gives no answer has a check of its own.
        return "board status" if owner_terminal() and runs(paths) else "board up"
    if not places:
        return attach_command(args, paths, root)
    free = next((item for item in places if item.lead is None), None)
    if free is None:
        return "board open" if runs(paths) else "board up"
    folder, first = short(free.checkout), next((app.label for app in apps if app.found), None)
    line = paste_line(folder, free.channel, "lead")
    return f"open {first or 'Claude Code, Codex, Grok Build or OpenCode'} in {folder} and paste: {line}"


def attach_command(args: Namespace, paths: Paths, root: Path, *, avoid: str | None = None) -> str:
    """Write an attach command that works as it stands: a free channel, a working branch, and the options that the gate needs."""
    base = re.sub(r"[^a-z0-9]+", "-", root.name.lower())[:_MAX_NAME].strip("-") or "project"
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


def after_conflict(args: Namespace, change: InstallChange) -> str:
    """Name what the owner does about a skill that is in the way."""
    place, again = shlex.quote(str(change.path)), init_command(args)
    if "Symlink points elsewhere" in change.note:
        return init_command(args, "--force", "--dry-run", without=("force",))
    if "already exists" in change.note:
        spare = next(path for number in range(1, 1000) if not os.path.lexists(path := Path.home() / f"agent-board-skill-old{'' if number == 1 else f'-{number}'}"))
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
            return init_command(args, without=("branch", "create_branch"))
        case "branch_missing":
            return init_command(args, "--create-branch", without=("create_branch",))
        case "gate_files_uncommitted":
            if any(not os.path.lexists(root / name) for name in GATE_FILES[:2 if args.no_ci else 3]) or not uncommitted_gate(root):
                return init_command(args, without=("channel", "branch", "create_branch"))
            return next_step(args, paths, root, (), None)
        case "channel_bound_elsewhere":
            return attach_command(args, paths, root, avoid=args.channel)
        case "not_git_root":
            return f"cd {shlex.quote(checkout)} && {init_command(args)}"
    return shlex.join([*shlex.split(init_command(args, without=("branch", "create_branch"))), "--branch", f"{_branch_name(args.channel)}-work", "--create-branch"])


def _branch_name(channel: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", channel.lower())[:_MAX_NAME].strip("-") or "project"


def after_error(error: BoardError | None, args: Namespace) -> str:
    """Name the next step after an error ended the command, for the line below the error."""
    match error:
        case NotGitRoot():
            return "go to the folder of your project, which must be a Git checkout, and run board init there"
        case UnsafeInstallPath():
            return "replace the linked folder with a real one, then run board init"
        case InvalidInput() if getattr(args, "channel", None) is None:
            channel = _branch_name(Path.cwd().name)
            branch = getattr(args, "branch", None) or f"{channel}-work"
            return shlex.join([*shlex.split(init_command(args, without=("branch",))), "--channel", channel, "--branch", branch])
    if error is not None and error.code == "owner_terminal_only":
        return f"run this in your own terminal: {init_command(args)}"
    return "board status"
