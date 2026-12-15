"""Phase-one landing proof from the recorded review and merge commits."""

from dataclasses import dataclass
from time import monotonic
from typing import Literal

from ..errors import InvalidInput, NotGitRoot
from ..store_commit import commit_git, normalize_commit, verify_commit


# The owner worker times out at half a second; leave room for its own bookkeeping.
_PROOF_SECONDS = 0.35


@dataclass(frozen=True)
class LandingEvidence:
    """Repository facts captured with the visible task and its causal review."""

    git_dir: str | None
    branch: str | None
    verified_close: bool
    reviewed_commit: str | None
    merged_commit: str | None


def prove_landing(evidence: LandingEvidence) -> Literal["exact", "unknown"]:
    """Resolve exact commit evidence outside the owner read transaction."""
    if evidence.git_dir is None or evidence.reviewed_commit is None or evidence.merged_commit is None:
        return "unknown"
    if evidence.branch is None and not evidence.verified_close:
        return "unknown"
    git_dir = evidence.git_dir
    deadline = monotonic() + _PROOF_SECONDS
    try:
        reviewed = normalize_commit(evidence.reviewed_commit)
        merged = normalize_commit(evidence.merged_commit)
        verify_commit(git_dir, reviewed, deadline)
        if merged != reviewed:
            verify_commit(git_dir, merged, deadline)
            commit_git(git_dir, deadline, "merge-base", "--is-ancestor", reviewed, merged)
        if not evidence.verified_close:
            # The bound branch can be dev. Manual closure alone is not proof it reached that branch.
            tip = normalize_commit(commit_git(
                git_dir, deadline, "show-ref", "--verify", "--hash", "--", f"refs/heads/{evidence.branch}",
            ))
            if tip != merged:
                commit_git(git_dir, deadline, "merge-base", "--is-ancestor", merged, tip)
    except (InvalidInput, NotGitRoot):
        return "unknown"
    return "exact"
