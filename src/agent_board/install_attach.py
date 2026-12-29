"""Attach a checkout to a channel from the owner's terminal, as one part of `board init`."""

from argparse import Namespace
import os
from pathlib import Path
import shlex

from . import cli_owner
from .client import Unreachable
from .errors import InvalidInput
from .install import InitResult
from .install_look import GATE_FILES, BoardLook, attach_request
from .store_repo import Repository, exclude_board


def check(args: Namespace) -> None:
    """Refuse options that do not fit together, and an attach that the owner did not type, before anything is written."""
    if args.channel is None:
        if args.branch is not None or args.create_branch:
            raise InvalidInput("--branch and --create-branch require --channel")
        return
    cli_owner.require_terminal(_selected(args))


def _selected(args: Namespace) -> str | None:
    return args.selector or os.environ.get("BOARD_AS")


def request(args: Namespace, board: BoardLook, root: Path, *, preview: bool, plan: InitResult | None = None) -> dict[str, object]:
    """Ask the board to attach this checkout, or what it would do. A refusal is part of the answer."""
    wanted = {"channel": args.channel, "repo": str(root), "branch": args.branch, "create_branch": args.create_branch}
    try:
        if preview:
            binding = board.ask(_selected(args), **wanted)
        else:
            binding = attach_request(board.paths, _selected(args), **wanted, dry_run=False)
    except (Unreachable, cli_owner.OwnerRefused) as error:
        if isinstance(error, cli_owner.OwnerRefused) and board.paths.socket.exists():
            raise
        return {"channel": args.channel, "checkout": str(root), "branch": args.branch, "lead": None, "action": "refused", "reason": "unreachable"}
    gate = {root / name for name in GATE_FILES}
    if binding.get("base_sha") and plan is not None and any(
        change.action == "would create" and change.path in gate for change in plan.changes
    ):
        # The new branch would start at a commit that does not hold the gate files.
        return {**binding, "action": "refused", "reason": "gate_files_uncommitted"}
    if binding["action"] == "created":
        exclude_board(Repository.inspect(root))
    return binding


def refusal(binding: dict[str, object]) -> str:
    """Say why the board did not attach the project."""
    branch = shlex.quote(str(binding["branch"])) if binding["branch"] is not None else "work"
    path = binding["checkout"]
    hints = {
        "protected_branch": "Choose a working branch, for example --branch work.",
        "invalid_branch": "Choose a valid Git working branch, for example --branch work.",
        "channel_bound_elsewhere": f"This channel is already attached to {path}. Choose another channel.",
        "branch_mismatch": "This channel already has a working branch. Consult its lead before changing the binding.",
        "branch_missing": f"Create the branch with git branch -- {branch} HEAD or pass --create-branch.",
        "branch_required": "The first attach needs --branch, for example --branch work.",
        "gate_files_uncommitted": "Run board init locally, then commit the gate files on your base branch before creating the working branch.",
        "not_git_root": f"{path} is not the root of a Git checkout. Use its root folder.",
        "unreachable": "Start the board in the owner terminal with board up and rerun this command.",
    }
    return f"Attach refused ({binding['reason']}). {hints.get(str(binding['reason']), 'Check the binding and retry.')}"
