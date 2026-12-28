"""Prepare Git checkouts on the caller side of a worktree claim."""

from argparse import Namespace
from pathlib import Path
import re
import shlex
from typing import TYPE_CHECKING, TypedDict

from .client import InvalidResponse
from .errors import (
    BoardError, BranchRequired, CauseReused, ClaimChanged, ClaimLost, InvalidInput, NotGitRoot, WorktreeInUse,
    WrongRepo,
)
from .store_repo import Repository, check_transfer_ancestry, git, head

if TYPE_CHECKING:
    from .cli import _Session

_TASK = re.compile(r"T[1-9][0-9]*")
_ACTOR = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_HEAD = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


class _TransferFields(TypedDict, total=False):
    target_head: str


def _text(values: dict[str, object], field: str) -> str:
    value = values.get(field)
    if not isinstance(value, str):
        raise InvalidResponse()
    return value


_MAX_SUFFIX = 9


def _generated_path(root: Path, task: str, actor: str, index: int = 1) -> tuple[Path, str]:
    if not _TASK.fullmatch(task) or not _ACTOR.fullmatch(actor) or not 1 <= index <= _MAX_SUFFIX:
        raise InvalidResponse()
    name = f"{task}-{actor}" if index == 1 else f"{task}-{actor}-{index}"
    return root / ".board" / "worktrees" / name, f"board/{name}"


def _branch_exists(root: str, branch: str) -> bool:
    try:
        git(Path(root), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    except NotGitRoot:
        return False
    return True


def _candidates(root: str, task: str, actor: str) -> list[tuple[Path, str]]:
    return [_generated_path(Path(root), task, actor, index) for index in range(1, _MAX_SUFFIX + 1)]


def _replay(
    args: Namespace, session: "_Session", handoff: dict[str, object], actor: str,
    repo: Repository, candidates: list[tuple[Path, str]],
) -> dict[str, object] | None:
    """Return this caller's own earlier generated checkout claim for the same cause, if any."""
    for path, _ in candidates:
        if handoff.get("worktree") != str(path) or not path.exists():
            continue
        if path.is_symlink() or path.resolve() != path:
            continue
        claim = _recover(args, session, handoff, actor, path)
        if claim is not None:
            if Repository.inspect(path).git_dir != repo.git_dir:
                raise WrongRepo()
            return claim
    return None


def _free_candidate(
    handoff: dict[str, object], repo: Repository, candidates: list[tuple[Path, str]],
) -> tuple[Path, str]:
    """Pick the first candidate whose path and branch are unused and that is not the retired checkout."""
    for path, branch in candidates:
        if path.resolve() != path:
            # Every suffix shares the same parent, so a redirected parent refuses outright.
            raise WorktreeInUse(checkout=str(path))
        if path.is_symlink() or path.exists() or str(path) == handoff.get("worktree"):
            continue
        if _branch_exists(repo.root, branch):
            continue
        return path, branch
    raise WorktreeInUse(checkout=str(candidates[-1][0]))


def _repo(values: dict[str, object]) -> Repository:
    if not values.get("repo") or not values.get("git_dir"):
        raise WrongRepo()
    repo = Repository.inspect(Path(_text(values, "repo")))
    if str(repo.git_dir) != values["git_dir"]:
        raise WrongRepo()
    return repo


def _status(
    session: "_Session", handoff: dict[str, object], task: str, actor: str, path: Path,
) -> dict[str, object]:
    claim_id = _text(handoff, "claim_id")
    try:
        claim = session.task_request("POST", task, "claim/check", claim_id=claim_id)
    except ClaimLost:
        raise ClaimChanged() from None
    if (claim.get("id"), claim.get("task_id"), claim.get("agent"), claim.get("worktree")) != (
        claim_id, task, actor, str(path),
    ):
        raise ClaimChanged()
    return claim


def _recover(
    args: Namespace, session: "_Session", handoff: dict[str, object], actor: str, path: Path,
) -> dict[str, object] | None:
    cause = getattr(args, "cause", None)
    if cause is None or handoff.get("claim_cause") != cause or handoff.get("builder") != actor:
        return None
    if handoff.get("worktree") != str(path):
        raise CauseReused()
    if bool(handoff.get("claim_generated")) != bool(getattr(args, "new_worktree", False)):
        raise CauseReused()
    previous = handoff.get("previous_claim")
    if (args.command == "takeover") != (previous is not None):
        return None
    if args.command == "takeover":
        supplied_claim = getattr(args, "from_claim", None)
        supplied_base = getattr(args, "base", None)
        if supplied_claim is not None and supplied_claim != previous:
            raise CauseReused()
        if supplied_base is not None and supplied_base != handoff.get("claim_base"):
            raise CauseReused()
    return _status(session, handoff, args.task, actor, path)


def _takeover_source(args: Namespace, handoff: dict[str, object], git_dir: str) -> tuple[str, str]:
    from_claim = handoff.get("claim_id")
    if handoff.get("state") != "stale" or not isinstance(from_claim, str):
        raise ClaimChanged()
    supplied_claim = getattr(args, "from_claim", None)
    if supplied_claim is not None and supplied_claim != from_claim:
        raise ClaimChanged()
    if supplied_claim is None and not getattr(args, "new_worktree", False):
        raise ClaimChanged()
    old = handoff.get("worktree")
    if not isinstance(old, str):
        raise ClaimChanged()
    try:
        source = Repository.inspect(Path(old))
        if source.git_dir != git_dir:
            raise ClaimChanged()
        base = head(source.root)
    except NotGitRoot:
        raise ClaimChanged() from None
    supplied_base = getattr(args, "base", None)
    if supplied_base is not None and supplied_base != base:
        raise ClaimChanged()
    return from_claim, base


def _event_number(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"e-[1-9][0-9]{0,18}", value):
        raise InvalidResponse()
    return int(value[2:])


def _claim_source(handoff: dict[str, object], cause: str) -> str:
    release_event = handoff.get("release_event")
    move = handoff.get("last_move")
    if move is not None:
        if not isinstance(move, dict) or not isinstance(data := move.get("data"), dict):
            raise InvalidResponse()
        latest = _event_number(move.get("id"))
        if data.get("head") is not None and (release_event is None or latest > _event_number(release_event)):
            head = _text(data, "head")
            if not _HEAD.fullmatch(head):
                raise InvalidResponse()
            return head
    if release_event is not None:
        if cause != release_event:
            raise ClaimChanged("Use the release event as the claim cause")
        base = _text(handoff, "release_base")
        if not _HEAD.fullmatch(base):
            raise InvalidResponse()
        return base
    branch = handoff.get("branch")
    if not isinstance(branch, str) or not branch:
        raise BranchRequired(channel=handoff.get("channel"))
    return f"refs/heads/{branch}"


def _request(
    args: Namespace, session: "_Session", path: Path, *,
    from_claim: str | None = None, base: str | None = None, target_head: str | None = None,
) -> dict[str, object]:
    generated = bool(getattr(args, "new_worktree", False))
    cause = getattr(args, "cause", None)
    if args.command == "takeover":
        transfer: _TransferFields = {"target_head": target_head} if target_head is not None else {}
        return session.task_request("POST", args.task, "takeover", from_claim=from_claim, base=base,
                                    worktree=str(path), cause=cause, generated=generated, **transfer)
    return session.client.request("POST", "/claim", task_id=getattr(args, "task", None),
                                  ready_channel=getattr(args, "ready", None), worktree=str(path),
                                  cause=cause, generated=generated)


def _generated(
    args: Namespace, session: "_Session", handoff: dict[str, object], actor: str, repo: Repository,
) -> dict[str, object]:
    cause = getattr(args, "cause", None)
    if not isinstance(cause, str):
        raise InvalidInput("A generated worktree requires a cause")
    candidates = _candidates(repo.root, args.task, actor)
    path = candidates[0][0]
    try:
        if handoff.get("claim_id") is not None:
            replayed = _replay(args, session, handoff, actor, repo, candidates)
            if replayed is not None:
                return replayed
        path, branch = _free_candidate(handoff, repo, candidates)
        from_claim, base = (
            _takeover_source(args, handoff, repo.git_dir) if args.command == "takeover" else (None, None)
        )
        start = base if base is not None else _claim_source(handoff, cause)
        try:
            git(Path(repo.root), "worktree", "add", "-b", branch, "--", str(path), start)
        except NotGitRoot:
            if path.is_symlink() or path.exists():
                raise WorktreeInUse() from None
            raise
        if base is not None and head(path) != base:
            raise ClaimChanged()
        claim = _request(args, session, path, from_claim=from_claim, base=base)
        try:
            status = _status(session, {"claim_id": claim.get("id")}, args.task, actor, path)
        except ClaimChanged:
            raise
        except BoardError:
            return claim  # Granted and checked out; a failed check must not report failure.
        return status if args.command == "takeover" else claim
    except BoardError as error:
        # A taken path is always named; otherwise there is something to inspect only if it was made.
        if isinstance(error, WorktreeInUse) or path.exists():
            error.details.setdefault("checkout", str(path))
        raise


def read_handoff(session: "_Session", task: str) -> dict[str, object]:
    """Read the checkout routing snapshot without sending a claim ID to renew."""
    handoff = session.task_request("GET", task, "handoff")
    if handoff.get("task_id") != task:
        raise InvalidResponse()
    return handoff


def acquire(
    args: Namespace, session: "_Session", *, handoff: dict[str, object] | None = None,
) -> dict[str, object]:
    """Use the handoff already routed by task claim when creating its checkout."""
    actor = _text(session.identity(), "name")
    generated = bool(getattr(args, "new_worktree", False))
    if not generated and args.command != "takeover":
        path = Path(Repository.inspect(Path(args.worktree)).root)
        return _request(args, session, path)
    if handoff is None:
        handoff = read_handoff(session, args.task)
    if args.command != "takeover" and handoff.get("state") != "ready":
        raise ClaimChanged()
    repo = _repo(handoff)
    if generated:
        return _generated(args, session, handoff, actor, repo)
    checkout = Repository.inspect(Path(args.worktree))
    if checkout.git_dir != repo.git_dir:
        raise WrongRepo()
    recovered = _recover(args, session, handoff, actor, Path(checkout.root))
    if recovered is not None:
        return recovered
    from_claim, base = _takeover_source(args, handoff, repo.git_dir)
    proposed = head(checkout.root)
    target_head = None
    if proposed != base:
        check_transfer_ancestry(checkout.root, base, proposed)
        target_head = proposed
    return _request(
        args, session, Path(checkout.root), from_claim=from_claim, base=base, target_head=target_head,
    )


def error_hint(error: BoardError) -> str | None:
    """Explain how to choose a checkout when local ancestry cannot be verified."""
    if isinstance(error, ClaimChanged) and error.details.get("takeover_ancestry") is True:
        return ("Could not verify that the proposed checkout contains the stale commit. "
                "Fix: choose a checkout whose HEAD contains the stale source HEAD.")
    return None


def cleanup_hint(handoff: dict[str, object]) -> str | None:
    """Render manual removal, including the branch only when generated by the board."""
    checkout = handoff.get("worktree")
    if not isinstance(checkout, str):
        return None
    try:
        repo = _repo(handoff)
        path = Path(checkout)
        if path == Path(repo.root) or path.resolve() != path or not (path / ".git").is_file():
            return None
        current = Repository.inspect(path)
        if current.git_dir != repo.git_dir:
            return None
        remove = shlex.join(("git", "-C", repo.root, "worktree", "remove", str(path)))
        if not handoff.get("claim_generated"):
            return remove
        names = _candidates(repo.root, _text(handoff, "task_id"), _text(handoff, "builder"))
        branch = next((name for candidate, name in names if candidate == path), None)
        if branch is None or current.branch != branch:
            return remove
        delete = shlex.join(("git", "-C", repo.root, "branch", "-d", branch))
        return f"{remove}\n{delete}"
    except (BoardError, OSError, RuntimeError):
        return None
