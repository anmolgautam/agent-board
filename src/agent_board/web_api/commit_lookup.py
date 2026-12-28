"""Web addresses for commits that a repository's `origin` on GitHub is known to hold.

Only local data is read: the address of `origin` and its remote-tracking branches, as the last push or fetch left them.
"""

from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
import os
import re
from threading import Lock
from time import monotonic

from ..errors import NotGitRoot
from ..store_commit import commit_git

# How long a repository rests after a lookup failed or ran out of time.
REST_SECONDS = 30.0

# The owner worker times out at half a second; leave room for its own bookkeeping.
_LOOKUP_SECONDS = 0.35
_KEPT_REPOSITORIES = 16
_KEPT_COMMITS = 2_000
_MAX_UNPUSHED = 20_000
_MAX_BRANCH_FILES = 5_000

_ADDRESS = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"(?P<owner>[A-Za-z0-9][A-Za-z0-9_-]{0,38})/(?P<name>[A-Za-z0-9._-]{1,104}?)(?:\.git)?/?"
)


def github_repository(address: str) -> tuple[str, str] | None:
    """Return the owner and the name in a plain GitHub address, or None for every other address."""
    match = _ADDRESS.fullmatch(address)
    if match is None:
        return None
    owner, name = match["owner"], match["name"]
    if len(name) > 100 or name in {".", "..", ".git"}:
        return None
    return owner, name


def _branch_files(directory: str) -> Iterator[os.DirEntry[str]]:
    with os.scandir(directory) as entries:
        for entry in entries:
            yield entry
            if entry.is_dir(follow_symlinks=False):
                yield from _branch_files(entry.path)


def _remote_state(git_dir: str) -> bytes | None:
    """Fingerprint the settings and the branches of `origin` from file data, without starting Git.

    None means that there is no repository. What cannot be read, or is too much to read, raises.
    """
    state = sha256()

    def add(name: str, found: os.stat_result) -> None:
        state.update(f"{name}\0{found.st_ino}\0{found.st_size}\0{found.st_mtime_ns}\0".encode("utf-8", "surrogateescape"))

    try:
        add("config", os.stat(os.path.join(git_dir, "config")))
    except (FileNotFoundError, NotADirectoryError):
        return None
    for name in ("packed-refs", "reftable/tables.list"):
        with suppress(FileNotFoundError, NotADirectoryError):
            add(name, os.stat(os.path.join(git_dir, name)))
    branches = os.path.join(git_dir, "refs", "remotes", "origin")
    if os.path.isdir(branches):
        for count, entry in enumerate(_branch_files(branches)):
            if count >= _MAX_BRANCH_FILES:
                raise NotGitRoot()
            add(entry.path, entry.stat(follow_symlinks=False))
    return state.digest()


def _pushed(git_dir: str, commits: Sequence[str], deadline: float) -> set[str]:
    """Return the given commits that a remote-tracking branch of `origin` contains, with two Git processes."""
    present = set(commit_git(
        git_dir, deadline, "rev-list", "--ignore-missing", "--no-walk=unsorted", *commits, "--",
    ).split()) & set(commits)
    if not present:
        return set()
    local = commit_git(
        git_dir, deadline, "rev-list", "--ignore-missing", f"--max-count={_MAX_UNPUSHED}",
        *sorted(present), "--not", "--remotes=origin", "--",
    ).split()
    if len(local) >= _MAX_UNPUSHED:
        raise NotGitRoot()
    return present.difference(local)


@dataclass(slots=True)
class _Kept:
    """What is known about one repository while its settings and remote branches stay the same."""

    state: bytes
    base: str | None = None
    asked: bool = False
    rests_until: float = 0.0
    known: OrderedDict[str, bool] = field(default_factory=OrderedDict)


class CommitLinks:
    """Find links for many commits at once and keep the answers, both found and not found, within fixed limits."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._repositories: OrderedDict[str, _Kept] = OrderedDict()

    def _kept(self, git_dir: str, state: bytes) -> _Kept:
        kept = self._repositories.get(git_dir)
        if kept is None or kept.state != state:
            kept = self._repositories[git_dir] = _Kept(state)
        self._repositories.move_to_end(git_dir)
        while len(self._repositories) > _KEPT_REPOSITORIES:
            self._repositories.popitem(last=False)
        return kept

    def find(self, git_dir: str | None, commits: Sequence[str]) -> dict[str, str | None]:
        """Return the web address of each commit on GitHub and None for every other one.

        A commit that could not be checked now is left out: that is no answer, and an earlier one still stands.
        """
        try:
            state = None if git_dir is None else _remote_state(git_dir)
        except (OSError, NotGitRoot):
            return {}
        if git_dir is None or state is None:
            return dict.fromkeys(commits)
        with self._lock:
            kept = self._kept(git_dir, state)
            base, asked = kept.base, kept.asked
            if asked and base is None:
                return dict.fromkeys(commits)
            answers = {commit: kept.known[commit] for commit in commits if commit in kept.known}
            for commit in answers:
                kept.known.move_to_end(commit)
            resting = kept.rests_until > self._clock()
        missing = [commit for commit in dict.fromkeys(commits) if commit not in answers]
        if missing and not resting:
            deadline = monotonic() + _LOOKUP_SECONDS
            try:
                if not asked:
                    base = _read_base(git_dir, deadline)
                pushed = _pushed(git_dir, missing, deadline) if base is not None else set()
            except NotGitRoot:
                with self._lock:
                    kept.rests_until = self._clock() + REST_SECONDS
            else:
                new = {commit: commit in pushed for commit in missing}
                answers |= new
                self._keep(git_dir, kept, base, new)
        return {commit: f"{base}/commit/{commit}" if answers[commit] else None for commit in commits if commit in answers}

    def _keep(self, git_dir: str, kept: _Kept, base: str | None, answers: dict[str, bool]) -> None:
        # A push or a fetch during the lookup makes its answers doubtful for either state.
        try:
            if _remote_state(git_dir) != kept.state:
                return
        except (OSError, NotGitRoot):
            return
        with self._lock:
            kept.base, kept.asked = base, True
            kept.known.update(answers)
            while len(kept.known) > _KEPT_COMMITS:
                kept.known.popitem(last=False)


def _read_base(git_dir: str, deadline: float) -> str | None:
    """Rebuild the web address from its checked parts, so that nothing else in the setting goes further.

    With `--get-url` Git contacts nobody. Without an `origin` it prints that name, so a missing one is an answer
    and only a Git that does not work is a failure.
    """
    repository = github_repository(commit_git(git_dir, deadline, "ls-remote", "--get-url", "origin"))
    return None if repository is None else "https://github.com/{}/{}".format(*repository)
