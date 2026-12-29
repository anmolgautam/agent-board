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
from typing import Literal, NamedTuple

from ..errors import NotGitRoot
from ..store_commit import commit_git

# What is known of a commit: a branch of `origin` on GitHub holds it, it is here and no such branch is known to hold it,
# or there is no address to give because the repository has none or does not have the commit.
CommitState = Literal["github", "not_seen", "no_link"]

# How long a repository rests after a lookup failed or ran out of time, and how long a missing commit stays missing.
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


class CommitAnswer(NamedTuple):
    """What is known of one commit, and its web address when it has one."""

    state: CommitState
    url: str | None


NO_LINK = CommitAnswer("no_link", None)


def _states(git_dir: str, commits: Sequence[str], deadline: float) -> dict[str, CommitState]:
    """Tell which commits a remote-tracking branch of `origin` contains and which are only here, with two Git processes."""
    present = set(commit_git(
        git_dir, deadline, "rev-list", "--ignore-missing", "--no-walk=unsorted", *commits, "--",
    ).split()) & set(commits)
    states: dict[str, CommitState] = dict.fromkeys(commits, "no_link")
    if not present:
        return states
    local = commit_git(
        git_dir, deadline, "rev-list", "--ignore-missing", f"--max-count={_MAX_UNPUSHED}",
        *sorted(present), "--not", "--remotes=origin", "--",
    ).split()
    if len(local) >= _MAX_UNPUSHED:
        raise NotGitRoot()
    here = present.intersection(local)
    return states | {commit: "not_seen" if commit in here else "github" for commit in present}


@dataclass(slots=True)
class _Kept:
    """What is known about one repository while its settings and remote branches stay the same."""

    state: bytes
    base: str | None = None
    asked: bool = False
    rests_until: float = 0.0
    known: OrderedDict[str, CommitState] = field(default_factory=OrderedDict)
    # A commit that is not here can arrive without a sign, so it is asked for again after this time.
    missing_until: dict[str, float] = field(default_factory=dict)


class CommitLinks:
    """Find links for many commits at once and keep the answers, with and without a link, within fixed limits."""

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

    def find(self, git_dir: str | None, commits: Sequence[str]) -> dict[str, CommitAnswer]:
        """Return what is known of each commit.

        A commit that could not be checked now is left out: that is no answer, and an earlier one still stands.
        """
        try:
            state = None if git_dir is None else _remote_state(git_dir)
        except (OSError, NotGitRoot):
            return {}
        if git_dir is None or state is None:
            return dict.fromkeys(commits, NO_LINK)
        with self._lock:
            kept = self._kept(git_dir, state)
            base, asked = kept.base, kept.asked
            if asked and base is None:
                return dict.fromkeys(commits, NO_LINK)
            answers = {commit: kept.known[commit] for commit in commits if commit in kept.known}
            for commit in answers:
                kept.known.move_to_end(commit)
            now = self._clock()
            resting = kept.rests_until > now
            again = {commit for commit in answers if kept.missing_until.get(commit, now + 1) <= now}
        wanted = [commit for commit in dict.fromkeys(commits) if commit not in answers or commit in again]
        if wanted and not resting:
            deadline = monotonic() + _LOOKUP_SECONDS
            try:
                if not asked:
                    base = _read_base(git_dir, deadline)
                new = _states(git_dir, wanted, deadline) if base is not None else dict.fromkeys(wanted, NO_LINK.state)
            except NotGitRoot:
                with self._lock:
                    kept.rests_until = self._clock() + REST_SECONDS
            else:
                answers |= new
                self._keep(git_dir, kept, base, new)
        return {
            commit: CommitAnswer(answers[commit], f"{base}/commit/{commit}" if answers[commit] == "github" else None)
            for commit in commits if commit in answers
        }

    def _keep(self, git_dir: str, kept: _Kept, base: str | None, answers: dict[str, CommitState]) -> None:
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
            again = self._clock() + REST_SECONDS
            kept.missing_until |= {commit: again for commit, state in answers.items() if state == "no_link"}
            kept.missing_until = {
                commit: until for commit, until in kept.missing_until.items() if kept.known.get(commit) == "no_link"
            }


def _read_base(git_dir: str, deadline: float) -> str | None:
    """Rebuild the web address from its checked parts, so that nothing else in the setting goes further.

    With `--get-url` Git contacts nobody. Without an `origin` it prints that name, so a missing one is an answer
    and only a Git that does not work is a failure.
    """
    repository = github_repository(commit_git(git_dir, deadline, "ls-remote", "--get-url", "origin"))
    return None if repository is None else "https://github.com/{}/{}".format(*repository)
