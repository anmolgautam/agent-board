"""The last line of `board init`: the one next step, worked out from what is there when the command ends."""

from argparse import Namespace
from collections.abc import Sequence
from hashlib import sha256
import os
from pathlib import Path
import re
import shlex
from typing import cast

from .cli_lifecycle import owner_terminal
from .errors import BoardError, InvalidInput, NotGitRoot
from .install import InstallChange, UnsafeInstallPath, project_root
from .install_look import GATE_FILES, App, BoardLook, Places, harmless, short, uncommitted_gate
from .release import RESTART_COMMAND, all_skill_locations, is_dev_skill, packaged_skill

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


def _again(args: Namespace, *, attached: bool = False, **changes: object) -> str:
    """Write the run that comes after a step. What this run did already is left out, so nothing is done twice."""
    done: dict[str, object] = {"force": False, "link_skills": None, "mcp": None}
    if attached:
        done |= {"channel": None, "branch": None, "create_branch": False}
    return init_command(args, **{**done, **changes})


def _commit(root: Path, waiting: Sequence[str]) -> str:
    names = shlex.join(os.path.relpath(root / name) for name in waiting)
    return f'git add -f {names} && git commit --only -m "Add the Agent Board gate" -- {names}'


def next_step(args: Namespace, board: BoardLook, root: Path, apps: Sequence[App], places: Places | None) -> tuple[str, str]:
    """Return what could not be seen, or "", and the next step.

    ``places`` holds the channels that the board named, or None when it could not be asked. Every step leads on by itself:
    a command goes on with ``board init`` until the project is attached and an app can be opened.
    """
    ready = next((app for app in apps if app.found and app.skill), None)
    if ready is None and _needs_dev(args, apps):
        return "", _again(args, attached=places is not None and bool(places.items), dev=True)
    if waiting := uncommitted_gate(root):
        return "", f"{_commit(root, waiting)} && {_again(args, attached=places is not None and bool(places.items))}"
    if places is None:
        return _without_an_answer(args, board)
    if places.items and places.items[0].lead is not None:
        # One lead is enough to work. An open seat in another channel may be an old one that nobody wants filled.
        return "", "board open"
    if ready is None:
        return "", _skill_step(apps)
    if not places.items:
        return "", attach_command(args, board, root)
    free = places.items[0]
    folder = short(free.checkout)
    return "", f"open {ready.label} in {folder} and paste: {paste_line(folder, free.channel, 'lead')}"


def _needs_dev(args: Namespace, apps: Sequence[App]) -> bool:
    """Whether only ``--dev`` can link the skill: this program runs from a checkout, and an app waits for its skill."""
    return not args.dev and is_dev_skill(packaged_skill()) and any(app.found and app.config.is_dir() for app in apps)


def _skill_step(apps: Sequence[App]) -> str:
    """Name what brings the skill to a first app. Without it no agent understands an invitation."""
    found = [app for app in apps if app.found]
    if not found:
        return "install Claude Code, Codex, Grok Build or OpenCode, open it once, then run board init"
    first = found[0]
    if first.tool == "cursor":
        return "board init --mcp grok"  # It is a yes to creating ~/.cursor, which Grok Build itself never does.
    if first.moved:
        return f"board init --link-skills {first.tool}"
    return f"open {first.label} once, then run board init"


def _without_an_answer(args: Namespace, board: BoardLook) -> tuple[str, str]:
    """Say why nobody can tell whether the project is attached, and what helps."""
    again, mine = _again(args), owner_terminal()
    if not board.runs:
        why, step = "The board is not running, so this cannot tell whether the project is attached.", f"board up && {again}"
    elif not mine:
        why, step = "Only your own terminal can tell whether the project is attached.", again
    elif board.is_old:
        why = ("The running board is older than this program, so it cannot tell whether the project is attached. "
               "Restart it when no agent is in the middle of work.")
        step = f"{RESTART_COMMAND} && {again}"
    else:
        word = "refused the question" if board.answers else "does not answer"
        why, step = f"The board {word}, so this cannot tell whether the project is attached.", "board status"
    return why, step if mine else f"run this in your own terminal: {step}"


def attach_command(args: Namespace, board: BoardLook, root: Path, *, avoid: str | None = None) -> str:
    """Write an attach command that works as it stands: a free channel, a working branch, and the options that the gate needs."""
    base = _plain_name(root.name)
    # The last name belongs to this folder alone, so a computer with many projects of one name still gets a free one.
    names = [base, *(f"{base}-{number}" for number in range(2, 10)), f"{base}-{sha256(os.fsencode(root)).hexdigest()[:6]}"]
    name = next((name for name in names if name != avoid and board.is_free(root, name)), None)
    options = {"force": False, "link_skills": None, "mcp": None, "create_branch": True}
    if name is None:
        command = init_command(args, **options, channel="NAME", branch="NAME-work")
        return f"choose a channel name that no other project has, for example the name of your team, and use it in both places: {command}"
    return init_command(args, **options, channel=name, branch=f"{name}-work")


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


def _gate_step(args: Namespace, root: Path, create: str, again: str) -> str | None:
    """Return ``create`` when gate files are missing, a commit that goes on with ``again`` when Git lacks them, or None."""
    if any(not os.path.lexists(root / name) for name in GATE_FILES[:2 if args.no_ci else 3]):
        return create
    waiting = uncommitted_gate(root)
    return f"{_commit(root, waiting)} && {again}" if waiting else None


def after_refusal(args: Namespace, board: BoardLook, root: Path, reason: str, checkout: str) -> str:
    """Name what the owner does after the board refused to attach the project. Nothing was done, so every option is kept."""
    plain = init_command(args, channel=None, branch=None, create_branch=False)
    match reason:
        case "unreachable":
            return "board status" if board.runs else f"board up && {init_command(args)}"
        case "branch_mismatch":
            return init_command(args, branch=None, create_branch=False)
        case "branch_missing":
            return init_command(args, create_branch=True)
        case "gate_files_uncommitted":
            return _gate_step(args, root, plain, init_command(args)) or plain
        case "channel_bound_elsewhere":
            # Without the gate a new channel would be refused as well.
            return _gate_step(args, root, plain, plain) or attach_command(args, board, root, avoid=args.channel)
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
