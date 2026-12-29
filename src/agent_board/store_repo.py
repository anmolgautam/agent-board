"""Git identity and checkout validation for local channel bindings."""

from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_NB, flock
import os
import re
from pathlib import Path
import sqlite3
import stat
import subprocess
from time import monotonic
from typing import TYPE_CHECKING

from .errors import BranchRequired, ClaimChanged, NotGitRoot, WrongRepo, WorktreeMismatch, InvalidInput, WrongBranch, NotAllowed
from . import wrong_folder
from .agent_kinds import JoinName
from .path_policy import forbidden_path_part


if TYPE_CHECKING:
    from .store import Store
    from .store_records import Startup
    from .store_identity import Session


PREFLIGHT_SECONDS = 2.0
_ATTACHED_LIMIT = 10
FENCE_SECONDS = 0.75
# Generated checkouts are T{task}-{actor}, then T{task}-{actor}-2 up to this suffix (the CLI picks the first free).
MAX_GENERATED_SUFFIX = 9
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


class GitGaveNoAnswer(NotGitRoot):
    """Git could not start or did not finish, so nothing is known about the folder."""


def git(path: Path, *args: str, deadline: float | None = None) -> str:
    """Run a bounded noninteractive local Git operation without exposing diagnostics."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    timeout = 10.0 if deadline is None else deadline - monotonic()
    if timeout <= 0:
        raise GitGaveNoAnswer()
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=timeout, check=True, env={**env, "GIT_TERMINAL_PROMPT": "0", "GIT_GRAFT_FILE": os.devnull},
        )
    except subprocess.CalledProcessError as error:
        raise (GitGaveNoAnswer() if error.returncode < 0 else NotGitRoot()) from None
    except (OSError, subprocess.SubprocessError):
        raise GitGaveNoAnswer() from None
    except ValueError:
        raise NotGitRoot() from None
    return os.fsdecode(result.stdout.removesuffix(b"\n"))


@dataclass(frozen=True)
class Repository:
    """An exact checkout root, its shared Git directory and its checked-out branch."""

    root: str
    git_dir: str
    branch: str | None

    @classmethod
    def inspect(cls, path: str | Path, *, deadline: float | None = None) -> "Repository":
        """Resolve checkout identity using Git, including for linked worktrees."""
        try:
            directory = Path(path).resolve(strict=True)
            root = Path(git(directory, "rev-parse", "--show-toplevel", deadline=deadline)).resolve(strict=True)
            if not root.samefile(directory):
                raise NotGitRoot()
            common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir", deadline=deadline)).resolve(strict=True)
            try:
                ref = git(root, "symbolic-ref", "--quiet", "HEAD", deadline=deadline)
            except NotGitRoot:
                ref = ""
            branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else None
            return cls(str(root), str(common), branch)
        except (OSError, ValueError, RuntimeError):
            raise NotGitRoot() from None


def working_branch(repository: Repository, requested: str | None, *, deadline: float) -> str | None:
    """Validate the first working branch selected by up."""
    branch = repository.branch if requested is None else requested
    if not branch or branch in {"main", "master", "HEAD"} or branch.startswith("-"):
        return None
    try:
        validated = git(Path(repository.root), "check-ref-format", "--branch", branch, deadline=deadline)
    except NotGitRoot:
        return None
    return branch if validated == branch else None


@dataclass(frozen=True)
class Checkout:
    """Identity and requested refs read by a single Git fence."""

    common: str
    head: str | None
    branch: str | None


def fence_checkout(path: str, deadline: float, *, commit: bool = False, branch: bool = False) -> Checkout:
    """Check exact root and common directory, and optionally read HEAD and its ref."""
    args = ["rev-parse", "--is-inside-work-tree", "--show-prefix", "--path-format=absolute", "--git-common-dir"]
    if commit:
        args.append("HEAD^{commit}")
    if branch:
        args.extend(("--symbolic-full-name", "HEAD"))
    result = git(Path(path), *args, deadline=deadline)
    if not result.startswith("true\n\n"):
        raise NotGitRoot()
    common = result.removeprefix("true\n\n")
    resolved_branch = resolved_head = None
    if branch:
        common, _, ref = common.rpartition("\n")
        if ref.startswith("refs/heads/"):
            resolved_branch = ref.removeprefix("refs/heads/")
    if commit:
        common, _, resolved_head = common.rpartition("\n")
        if not _COMMIT.fullmatch(resolved_head):
            raise ClaimChanged()
    try:
        if not Path(common).is_absolute():
            raise NotGitRoot()
        return Checkout(str(Path(common).resolve(strict=True)), resolved_head, resolved_branch)
    except (OSError, ValueError, RuntimeError):
        raise NotGitRoot() from None


def checkout_preflight(
    store: "Store", actor: str, task_id: str | None, ready_channel: str | None, path: str, *, public: bool,
) -> Repository | NotGitRoot | None:
    """Inspect the proposed root outside the writer, deferring Git errors until after replay."""
    if not public:
        with store._read():
            task = store._select_thread(actor, task_id, ready_channel, None, None, False)
            if bound_git_dir(store._db, task["channel"]) is None:
                return None
    try:
        return Repository.inspect(path, deadline=monotonic() + PREFLIGHT_SECONDS)
    except NotGitRoot as error:
        return error


def bound_git_dir(db: sqlite3.Connection, channel: str) -> str | None:
    """Return the channel's repository binding."""
    value = db.execute("SELECT git_dir FROM channels WHERE channel=?", (channel,)).fetchone()[0]
    return str(value) if value is not None else None


def require_checkout(
    db: sqlite3.Connection, channel: str, path: str, prepared: Repository | NotGitRoot | None,
    deadline: float, *, public: bool, commit: bool = False, generated: bool = False,
) -> Checkout | None:
    """Require the prepared checkout to still be the bound root when the write occurs."""
    bound = bound_git_dir(db, channel)
    if bound is None and not public:
        return None
    if bound is None:
        raise WrongRepo()
    if isinstance(prepared, NotGitRoot):
        raise prepared
    if prepared is None or prepared.git_dir != bound or prepared.root != path:
        raise WrongRepo()
    if monotonic() >= deadline:
        raise ClaimChanged()
    checkout = fence_checkout(path, deadline, commit=commit, branch=generated)
    if checkout.common != bound:
        raise WrongRepo()
    return checkout


def check_generated(db: sqlite3.Connection, channel: str, task: int, actor: str, path: str,
                    cause: int | None, checkout: Checkout | None, *, takeover: bool = False) -> None:
    """Validate the conventional checkout and the release that supplied its base."""
    if cause is None:
        raise InvalidInput()
    row = db.execute("SELECT repo,branch FROM channels WHERE channel=?", (channel,)).fetchone()
    if not row["repo"] or not row["branch"]:
        raise BranchRequired()
    base = f"T{task}-{actor}"
    names = (base, *(f"{base}-{index}" for index in range(2, MAX_GENERATED_SUFFIX + 1)))
    name = next((name for name in names if str(Path(row["repo"]) / ".board/worktrees" / name) == path), None)
    if checkout is None or name is None or checkout.branch != f"board/{name}":
        raise WorktreeMismatch()
    if not takeover:
        release = db.execute(
            """SELECT id,type,json_extract(data,'$.head') AS head FROM events
               WHERE thread_id=? AND (type='claim.released' OR (type='task.move' AND json_extract(data,'$.head') IS NOT NULL))
               ORDER BY id DESC LIMIT 1""", (task,),
        ).fetchone()
        if release and release["type"] == "claim.released" and (release["id"] != cause or checkout.head != release["head"]):
            raise ClaimChanged()


def head(path: str | Path) -> str:
    """Read the commit at a checkout, including a detached checkout."""
    try:
        return git(Path(path), "rev-parse", "--verify", "HEAD^{commit}")
    except NotGitRoot:
        raise ClaimChanged() from None


def check_transfer_ancestry(path: str | Path, base: str, target_head: str) -> None:
    """Require the target commit to contain the source commit within the preflight budget."""
    try:
        git(
            Path(path), "--no-replace-objects", "merge-base", "--is-ancestor", base, target_head,
            deadline=monotonic() + PREFLIGHT_SECONDS,
        )
    except NotGitRoot:
        raise ClaimChanged(takeover_ancestry=True) from None


def verify_transfer(
    old: str, checkout: Checkout, base: str | None, deadline: float, *, target_head: str | None = None,
) -> None:
    """Fence both actual commit IDs against the current stale source."""
    if base is None or checkout.head != (target_head if target_head is not None else base):
        raise ClaimChanged()
    try:
        source = fence_checkout(old, deadline, commit=True)
    except NotGitRoot:
        raise ClaimChanged() from None
    if source.common != checkout.common or source.head != base:
        raise ClaimChanged()


def validate_acquisition(
    db: sqlite3.Connection, task: sqlite3.Row, actor: str, path: str, prepared: Repository | NotGitRoot | None,
    cause: int | None, *, public: bool, generated: bool, source: str | None = None, base: str | None = None,
    target_head: str | None = None,
) -> None:
    """Fence path identity, takeover refs, and generated checkout provenance under one budget."""
    deadline = monotonic() + FENCE_SECONDS
    takeover = source is not None
    try:
        checkout = require_checkout(
            db, task["channel"], path, prepared, deadline, public=public, commit=generated or takeover, generated=generated,
        )
    except NotGitRoot:
        if target_head is not None and isinstance(prepared, Repository):
            raise ClaimChanged() from None
        raise
    if target_head is not None and checkout is None:
        raise ClaimChanged()
    if source is not None and checkout is not None:
        verify_transfer(source, checkout, base, deadline, target_head=target_head)
    if generated:
        check_generated(db, task["channel"], task["id"], actor, path, cause, checkout, takeover=takeover)


def exclude_board(repository: Repository) -> bool:
    """Append the board worktree exclusion once, preserving existing local rules."""
    info = Path(repository.git_dir) / "info"
    try:
        info.mkdir(exist_ok=True)
        if info.is_symlink():
            return False
        fd = os.open(info / "exclude", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
        with os.fdopen(fd, "r+b") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            flock(fd, LOCK_EX | LOCK_NB)
            last = b""
            for line in stream:
                if line.rstrip(b"\r\n") in {b".board/", b"/.board/"}:
                    return True
                last = line
            stream.write((b"\n" if last and not last.endswith(b"\n") else b"") + b".board/\n")
        return True
    except OSError:
        return False


def up(store: "Store", name: str | None, kind: str | None, channel: str, repository: Repository,
       branch: str | None, proof: "Session | None", candidate: str | None, *,
       tool: str | None = None, naming: JoinName | None = None) -> "Startup":
    """Bind a channel and elect its first lead in the same transaction as registration."""
    from . import store_roles
    from .store_common import _check_text
    from .store_identity import ensure_channel
    from .store_records import Startup
    from .agent_kinds import canonical_kind

    if kind is not None:
        kind = canonical_kind(kind)
    _check_text(channel)
    with store._write() as now:
        row = store._db.execute("SELECT * FROM channels WHERE channel=?", (channel,)).fetchone()
        if row and row["git_dir"] is not None and row["git_dir"] != repository.git_dir:
            raise wrong_folder.refusal(store._db, channel, repository.root)
        if row and row["branch"] is not None:
            chosen = str(row["branch"])
            if branch is not None and branch != chosen:
                raise WrongBranch()
        else:
            if candidate is None:
                raise BranchRequired()
            chosen = candidate
        checkout = fence_checkout(repository.root, monotonic() + FENCE_SECONDS)
        if checkout.common != repository.git_dir:
            raise WrongRepo()
        if proof is not None:
            actor = store.authenticate(proof)
            if naming and (naming.role is not None or naming.focus is not None):
                raise InvalidInput()
            if tool is not None or name is not None or (kind is not None and kind != actor.kind):
                raise InvalidInput()
            if store_roles.membership(store._db, channel, actor.name) is None:
                raise NotAllowed()
        if row and row["branch"] is None and row["lead"] is not None:
            if proof is None or proof.name != row["lead"]:
                raise NotAllowed()
        ensure_channel(store._db, channel)
        store._db.execute(
            "UPDATE channels SET git_dir=?,repo=coalesce(repo,?),branch=? WHERE channel=?",
            (repository.git_dir, repository.root, chosen, channel),
        )
        if proof is None:
            if kind is None:
                raise InvalidInput()
            if naming:
                name = store._allocate_name_locked(naming, name, kind, tool)
            issued = store._join_locked(name, kind, tool=tool, channels=[channel], repository=repository)
            caller = issued.name
        else:
            issued, caller = None, proof.name
        lead = store_roles.lead(store._db, channel)
        if lead is None:
            lead = store_roles.take_locked(store, caller, channel, None, False, None, now).holder
        store._db.execute("INSERT INTO board_control(singleton,channel) VALUES (1,?) ON CONFLICT(singleton) DO NOTHING",
                          (channel,))
        room = store._db.execute("SELECT id FROM threads WHERE channel=? AND name='leads'", (channel,)).fetchone()
        return Startup(caller, channel, chosen, f"R{room[0]}", lead, issued)


def _same_worktree(first: str, second: str) -> bool:
    if first == second:
        return True
    try:
        return Path(first).samefile(second)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise InvalidInput("Worktree paths cannot be compared") from error


def worktrees_overlap(first: str, second: str) -> bool:
    """Return whether the checkouts have the same root or are nested."""
    first_path, second_path = Path(first), Path(second)
    return (
        any(_same_worktree(first, str(part)) for part in (second_path, *second_path.parents))
        or any(_same_worktree(second, str(part)) for part in first_path.parents)
    )


@dataclass(frozen=True, slots=True)
class DocSnapshot:
    """Committed UTF-8 source and the binding against which it was verified."""

    body: str
    repo: str
    git_dir: str
    path: str
    commit_sha: str


def read_doc_snapshot(repo: str, git_dir: str, path: str, commit_sha: str, *, limit: int) -> DocSnapshot:
    """Read a size-checked regular Git blob from the bound local object database."""
    from .errors import TooLarge
    from .store_common import _check_message

    _check_message(path, limit=4096)
    parts = path.split("/")
    if "\x00" in path or "\\" in path or any(forbidden_path_part(part) for part in parts):
        raise InvalidInput("Expected a relative repository file path")
    sha = commit_sha.lower()
    if not _COMMIT.fullmatch(sha):
        raise InvalidInput("Expected a full commit identifier")
    deadline = monotonic() + PREFLIGHT_SECONDS
    if fence_checkout(repo, deadline).common != git_dir:
        raise WrongRepo()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_GRAFT_FILE=os.devnull)

    def run(*args: str) -> bytes:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise InvalidInput("Repository read timed out")
        try:
            result = subprocess.run(
                ["git", "-C", repo, f"--git-dir={git_dir}", "--no-replace-objects", "--literal-pathspecs", *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=remaining, check=True, env=env,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise InvalidInput("Cannot read the requested committed file") from None
        return result.stdout

    if run("rev-parse", "--verify", "--end-of-options", f"{sha}^{{commit}}").strip() != sha.encode():
        raise InvalidInput("Expected a commit in the bound repository")
    entry = run("ls-tree", "--full-tree", "-lz", sha, "--", path)
    header, _, filename = entry.partition(b"\t")
    fields = header.split()
    if (filename != path.encode() + b"\x00" or len(fields) != 4 or fields[0] not in (b"100644", b"100755")
            or fields[1] != b"blob" or not fields[3].isdigit()):
        raise InvalidInput("Expected a regular committed file")
    size = int(fields[3])
    if size > limit:
        raise TooLarge("Committed file exceeds the document cap", limit=limit)
    content = run("show", "--no-textconv", f"{sha}:{path}", "--")
    if len(content) != size:
        raise InvalidInput("Git object size changed")
    try:
        body = content.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidInput("Committed file must be UTF-8") from None
    return DocSnapshot(body, repo, git_dir, path, sha)


def _gate_committed(root: Path, sha: str, deadline: float) -> bool:
    names = [".board/gate.conf", "skills/agent-board/scripts/gate.sh"]
    workflow = ".github/workflows/agent-board-gate.yml"
    try:
        # A missing optional workflow is valid when the project selected --no-ci.
        if os.path.lexists(root / workflow) or git(root, "ls-tree", sha, "--", workflow, deadline=deadline):
            names.append(workflow)
        for name in names:
            git(root, "cat-file", "-e", f"{sha}:{name}", deadline=deadline)
        # Check both the index and working tree, including a staged removal.
        git(root, "diff", "--cached", "--quiet", sha, "--", *names, deadline=deadline)
        git(root, "diff", "--quiet", "--", *names, deadline=deadline)
    except NotGitRoot:
        return False
    return True


def _attached(store: "Store", checkout: str) -> dict[str, object]:
    from .store_tx import LOCAL_SCOPE

    if not Path(checkout).is_absolute():
        raise InvalidInput()
    try:
        repo = Repository.inspect(checkout, deadline=monotonic() + PREFLIGHT_SECONDS)
    except NotGitRoot:
        return {"checkout": checkout, "attached": []}
    with store.transaction(LOCAL_SCOPE, write=False) as tx:
        # A channel with a lead comes first, so a short list never hides that this checkout has one.
        rows = tx.execute(
            "SELECT channel,repo,branch,lead,COUNT(*) OVER () AS every FROM channels WHERE git_dir=? AND branch IS NOT NULL "
            "ORDER BY lead IS NULL, channel LIMIT ?",
            (repo.git_dir, _ATTACHED_LIMIT),
        ).fetchall()
    return {"checkout": checkout, "more": rows[0]["every"] - len(rows) if rows else 0, "attached": [
        {"channel": row["channel"], "checkout": row["repo"] or repo.root, "branch": row["branch"], "lead": row["lead"]} for row in rows
    ]}


def owner_attach(store: "Store", values: dict[str, object]) -> dict[str, object]:
    """Preview or bind a channel from an authenticated owner request, preserving its lead seat.

    A preview without a channel lists the channels that this checkout is attached to.
    """
    from .store_common import _check_text
    from .store_identity import ensure_channel

    if values.keys() - {"channel", "repo", "branch", "dry_run", "create_branch"}:
        raise InvalidInput()
    channel, checkout, branch = values.get("channel"), values.get("repo"), values.get("branch")
    preview, create = values.get("dry_run", False), values.get("create_branch", False)
    if channel is None and preview is True and isinstance(checkout, str) and not values.keys() - {"repo", "dry_run"}:
        return _attached(store, checkout)
    if not isinstance(channel, str) or not channel.strip() or not isinstance(checkout, str) or not Path(checkout).is_absolute():
        raise InvalidInput()
    if not isinstance(preview, bool) or not isinstance(create, bool) or (branch is not None and not isinstance(branch, str)):
        raise InvalidInput()
    _check_text(channel, checkout, branch or "")
    result: dict[str, object] = {"channel": channel, "checkout": checkout, "branch": branch, "lead": None,
                                 "action": "refused", "reason": None}

    def refuse(reason: str) -> dict[str, object]:
        return {**result, "action": "refused", "reason": reason}

    deadline = monotonic() + PREFLIGHT_SECONDS
    try:
        repo = Repository.inspect(checkout, deadline=deadline)
    except NotGitRoot:
        return refuse("not_git_root")
    root = Path(repo.root)
    with store._lock if preview else store._write():
        row = store._db.execute("SELECT git_dir,repo,branch,lead FROM channels WHERE channel=?", (channel,)).fetchone()
        if row:
            result["lead"] = row["lead"]
        if row and row["git_dir"] is not None:
            if repo.git_dir != row["git_dir"] or (row["repo"] and not _same_worktree(repo.root, row["repo"])):
                result["checkout"] = row["repo"]
                return refuse("channel_bound_elsewhere")
            if row["branch"] is not None:
                if branch is not None and branch != row["branch"]:
                    return refuse("branch_mismatch")
                return {**result, "branch": row["branch"], "action": "kept"}
        if branch is None:
            return refuse("branch_required")
        if branch in {"main", "master", "HEAD"}:
            return refuse("protected_branch")
        if working_branch(repo, branch, deadline=deadline) is None:
            return refuse("invalid_branch")
        ref = f"refs/heads/{branch}"
        # for-each-ref exits successfully for a missing branch, unlike a failed Git command.
        refs = git(root, "for-each-ref", "--format=%(refname)", "--count=1", ref, deadline=deadline)
        if refs != ref:
            if not create:
                return refuse("branch_missing")
            try:
                sha = git(root, "rev-parse", "--verify", "HEAD^{commit}", deadline=deadline)
            except NotGitRoot:
                return refuse("gate_files_uncommitted")
            if not _gate_committed(root, sha, deadline):
                return refuse("gate_files_uncommitted")
            result["base_sha"] = sha
            if not preview:
                git(root, "branch", "--", branch, sha, deadline=deadline)
        if not preview:
            ensure_channel(store._db, channel)
            store._db.execute("UPDATE channels SET git_dir=?,repo=?,branch=? WHERE channel=?",
                              (repo.git_dir, repo.root, branch, channel))
            store._db.execute("INSERT OR IGNORE INTO board_control(singleton,channel) VALUES (1,?)", (channel,))
        return {**result, "action": "create" if preview else "created"}
