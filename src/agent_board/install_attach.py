"""Plan owner-authorized channel binding together with the local init workflow."""

from argparse import Namespace
import os
from pathlib import Path
import shlex

from . import cli_owner
from .client import Unreachable
from .errors import InvalidInput
from .install import InitResult, _GATE_CONFIG, _GATE_SCRIPT, _GATE_WORKFLOW, init_repository
from .paths import Paths
from .store_repo import Repository, exclude_board, git


def _binding_text(binding: dict[str, object]) -> str:
    channel = shlex.quote(str(binding["channel"]))
    branch = shlex.quote(str(binding["branch"])) if binding["branch"] is not None else "work"
    path = binding["checkout"]
    action = binding["action"]
    if action == "refused":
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
    label = {"create": "Would attach", "created": "Attached", "kept": "Already attached"}[str(action)]
    text = f"{label} {path} to channel {channel} on branch {branch}."
    if sha := binding.get("base_sha"):
        text += f" Working branch from {sha}."
    if lead := binding.get("lead"):
        return f"{text}\nLead: {lead}."
    return f"{text}\nLead seat open. Invite the lead to join channel {channel} and run board lead take {channel}."


def setup(args: Namespace, paths: Paths) -> tuple[InitResult, dict[str, object] | None, str, bool]:
    """Preflight both halves of init before writing local files or binding the channel."""
    def local(dry_run: bool) -> InitResult:
        return init_repository(Path.cwd(), install_ci=not args.no_ci, dry_run=dry_run,
                               dev=args.dev, force=args.force, link_skills=tuple(args.link_skills or ()))

    if args.channel is None:
        if args.branch is not None or args.create_branch:
            raise InvalidInput("--branch and --create-branch require --channel")
        result = local(args.dry_run)
        text = result.text()
        if not result.blocked:
            text += "\nTo attach from the owner terminal after committing the gate files, run board init --channel CHANNEL --branch BRANCH."
        return result, None, text, result.blocked

    selected = args.selector or os.environ.get("BOARD_AS")
    cli_owner.require_terminal(selected)
    result = local(True)
    if result.blocked:
        return result, None, result.text(), True
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve(strict=True)

    def request(preview: bool) -> dict[str, object]:
        try:
            return cli_owner.owner_operation(paths, selected, lambda client: client.request(
                "POST", "/owner/repo/attach", channel=args.channel, repo=str(root), branch=args.branch,
                create_branch=args.create_branch, dry_run=preview,
            ))
        except (Unreachable, cli_owner.OwnerRefused) as error:
            if isinstance(error, cli_owner.OwnerRefused) and paths.socket.exists():
                raise
            return {"channel": args.channel, "checkout": str(root), "branch": args.branch, "lead": None,
                    "action": "refused", "reason": "unreachable"}

    binding = request(True)
    if binding.get("base_sha") and any(
        change.action == "would create" and change.path in {root / _GATE_CONFIG, root / _GATE_SCRIPT, root / _GATE_WORKFLOW}
        for change in result.changes
    ):
        binding = {**binding, "action": "refused", "reason": "gate_files_uncommitted"}
    if not args.dry_run and binding["action"] != "refused":
        result = local(False)
        if result.blocked:
            return result, binding, result.text(), True
        binding = request(False)
        if binding["action"] == "created":
            exclude_board(Repository.inspect(root))
    lines = [line for line in result.text().splitlines() if line != result.invitation]
    lines.append(_binding_text(binding))
    return result, binding, "\n".join(lines), binding["action"] == "refused"
