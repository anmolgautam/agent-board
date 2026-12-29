"""Links from commit ids to GitHub: which address, which commits, and what a lookup may cost."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from time import monotonic, sleep

import pytest

from conftest import init_committed_git
from helpers_server import http_board  # noqa: F401
from agent_board.web_api import commit_lookup
from agent_board.web_api.commit_lookup import CommitLinks, github_repository

HTTPS = "https://github.com/example/board"


@pytest.mark.parametrize("address", [
    "https://github.com/example/board",
    "https://github.com/example/board/",
    "https://github.com/example/board.git",
    "https://github.com/example/board.git/",
    "git@github.com:example/board",
    "git@github.com:example/board.git",
    "ssh://git@github.com/example/board",
    "ssh://git@github.com/example/board.git",
])
def test_every_github_address_gives_the_owner_and_the_repository(address):
    assert github_repository(address) == ("example", "board")


@pytest.mark.parametrize("address, expected", [
    ("https://github.com/Some-Org/a.b_c-d.git", ("Some-Org", "a.b_c-d")),
    ("git@github.com:person_team/.github", ("person_team", ".github")),
])
def test_names_with_dots_and_signs_stay_as_they_are(address, expected):
    assert github_repository(address) == expected


@pytest.mark.parametrize("address", [
    "",
    "/srv/git/board.git",
    "file:///srv/git/board.git",
    "http://github.com/example/board",
    "git://github.com/example/board",
    "HTTPS://github.com/example/board",
    # A name, a password or a token.
    "https://someone@github.com/example/board",
    "https://someone:secret@github.com/example/board",
    "https://:secret@github.com/example/board",
    "someone@github.com:example/board",
    "ssh://someone@github.com/example/board",
    "ssh://git:secret@github.com/example/board",
    "ssh://github.com/example/board",
    # Another host, or a port.
    "https://gitlab.com/example/board",
    "https://github.com.example.net/example/board",
    "https://github.com@example.net/example/board",
    "https://notgithub.com/example/board",
    "https://www.github.com/example/board",
    "https://github.com:8443/example/board",
    "ssh://git@github.com:22/example/board",
    "git@github.example.net:example/board",
    "https://github.com\\@example.net/example/board",
    # A path that is not an owner and a repository.
    "https://github.com/example",
    "https://github.com//board",
    "https://github.com/example/",
    "https://github.com/example/.git",
    "https://github.com/example/..",
    "https://github.com/example/...git",
    "https://github.com/../board",
    "https://github.com/example/board/tree/main",
    "https://github.com/example/../other/board",
    "https://github.com/example//board",
    "https://github.com/example/board//",
    "https://github.com/example%2Fother/board",
    "https://github.com/example/board%2F..",
    "https://github.com/example/board?tab=readme",
    "https://github.com/example/board#readme",
    "https://github.com/exa mple/board",
    "https://github.com/example/board\n",
    "https://github.com/example/board\nhttps://github.com/other/board",
    "https://github.com/ex\u0430mple/board",
    "https://github.com/-example/board",
    'https://github.com/example/board"onclick',
    "git@github.com:/example/board",
    "git@github.com:example/board/other",
    " https://github.com/example/board",
    "https://github.com/" + "a" * 60 + "/board",
    "https://github.com/example/" + "b" * 120,
])
def test_any_other_address_gives_no_repository(address):
    assert github_repository(address) is None


class _Repository:
    """A clone with an `origin` address that no test ever contacts."""

    def __init__(self, path: Path, address: str | None = HTTPS):
        self.path = path
        init_committed_git(path)
        self.git_dir = str(path / ".git")
        if address is not None:
            self.git("remote", "add", "origin", address)

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(self.path), "-c", "user.name=Board Test", "-c", "user.email=board-test@example.invalid", *args],
            text=True, timeout=5,
        ).strip()

    def commit(self, message: str, *parents: str) -> str:
        tree = self.git("rev-parse", "HEAD^{tree}")
        return self.git("commit-tree", tree, *(part for parent in parents for part in ("-p", parent)), "-m", message)

    def push(self, commit: str, branch: str = "main") -> str:
        """What a push or a fetch leaves behind: only the remote-tracking branch."""
        self.git("update-ref", f"refs/remotes/origin/{branch}", commit)
        return commit


@pytest.fixture
def repository(tmp_path):
    return _Repository(tmp_path / "clone")


@pytest.fixture
def processes(monkeypatch):
    """Count the Git processes a lookup starts."""
    started = []
    ask = commit_lookup.commit_git

    def count(*args):
        started.append(args[2:])
        return ask(*args)

    monkeypatch.setattr(commit_lookup, "commit_git", count)
    return started


def _link(commit, repository=HTTPS):
    return "github", f"{repository}/commit/{commit}"


UNSEEN, NO_LINK = ("not_seen", None), ("no_link", None)


def _unseen(*commits):
    """In this repository, and on no branch of `origin`. A commit that is left out has no answer."""
    return dict.fromkeys(commits, UNSEEN)


def _nowhere(*commits):
    """No GitHub address, or a commit that this repository does not have."""
    return dict.fromkeys(commits, NO_LINK)


def test_a_commit_in_a_remote_branch_or_its_history_has_a_link(repository):
    old = repository.commit("old")
    middle = repository.commit("middle", old)
    repository.push(repository.commit("new", middle), "feature/one")
    assert CommitLinks().find(repository.git_dir, [old, middle]) == {old: _link(old), middle: _link(middle)}


def test_squashed_local_unknown_and_other_objects_have_no_link(repository):
    base = repository.push(repository.commit("base"))
    squashed = repository.commit("work before the squash", base)
    merged = repository.push(repository.commit("squash merge", base))
    repository.git("update-ref", "refs/heads/local", repository.commit("local", merged))
    local = repository.git("rev-parse", "refs/heads/local")
    tree = repository.git("rev-parse", "HEAD^{tree}")
    unknown = "0123456789" * 4
    asked = [squashed, local, unknown, tree, merged]
    assert CommitLinks().find(repository.git_dir, asked) == {
        squashed: UNSEEN, local: UNSEEN, unknown: NO_LINK, tree: NO_LINK, merged: _link(merged),
    }


def test_a_branch_of_another_remote_is_not_origin(repository):
    repository.git("remote", "add", "fork", "https://github.com/other/board")
    repository.push(repository.commit("origin"))
    other = repository.commit("fork")
    repository.git("update-ref", "refs/remotes/fork/main", other)
    assert CommitLinks().find(repository.git_dir, [other]) == _unseen(other)


def test_a_replaced_or_grafted_history_does_not_make_a_link(repository):
    base = repository.push(repository.commit("base"))
    local = repository.commit("local")
    repository.git("replace", base, repository.commit("other base", local))
    assert CommitLinks().find(repository.git_dir, [local]) == _unseen(local)


def test_a_pruned_commit_loses_its_link(repository):
    base = repository.push(repository.commit("base"))
    gone = repository.push(repository.commit("gone", base), "topic")
    links = CommitLinks()
    assert links.find(repository.git_dir, [gone]) == {gone: _link(gone)}
    repository.git("update-ref", "-d", "refs/remotes/origin/topic")
    os.unlink(repository.path / ".git" / "objects" / gone[:2] / gone[2:])
    assert links.find(repository.git_dir, [gone, base]) == {gone: NO_LINK, base: _link(base)}


@pytest.mark.parametrize("address", [
    None, "/srv/git/board.git", "https://someone:hunter2@github.com/example/board", "https://gitlab.com/example/board",
])
def test_no_origin_or_an_address_off_github_gives_no_link(tmp_path, address):
    repository = _Repository(tmp_path / "clone", address)
    commit = repository.push(repository.commit("pushed"))
    assert CommitLinks().find(repository.git_dir, [commit]) == _nowhere(commit)


def test_no_repository_a_missing_one_and_no_remote_branch_give_no_link(repository, tmp_path, processes):
    commit = repository.commit("local")
    links = CommitLinks()
    assert links.find(None, [commit]) == _nowhere(commit)
    assert links.find(str(tmp_path / "missing"), [commit]) == _nowhere(commit)
    assert processes == []
    assert links.find(repository.git_dir, [commit]) == _unseen(commit)


def test_many_ids_take_one_bounded_lookup_and_the_next_one_no_process(repository, processes):
    base = repository.push(repository.commit("base"))
    local = [repository.commit(f"local {number}", base) for number in range(40)]
    links = CommitLinks()
    assert links.find(repository.git_dir, [base, *local]) == _unseen(*local) | {base: _link(base)}
    assert len(processes) == 3
    # Found and not found are both kept.
    assert links.find(repository.git_dir, [*local, base]) == _unseen(*local) | {base: _link(base)}
    assert len(processes) == 3
    new = repository.commit("asked later", base)
    assert links.find(repository.git_dir, [new, base]) == {new: UNSEEN, base: _link(base)}
    # The address is known, and only the new id is looked up.
    assert len(processes) == 5
    assert not any(base in args for args in processes[3:])


@pytest.mark.parametrize("change", ["push", "packed", "deep", "address"])
def test_a_changed_remote_branch_or_address_is_seen_at_once(repository, change):
    base = repository.push(repository.commit("base"))
    commit = repository.commit("work", base)
    links = CommitLinks()
    assert links.find(repository.git_dir, [commit]) == _unseen(commit)
    if change == "address":
        repository.git("remote", "set-url", "origin", "git@github.com:other/place.git")
        assert links.find(repository.git_dir, [base]) == {base: _link(base, "https://github.com/other/place")}
        return
    repository.push(commit, "team/person/topic" if change == "deep" else "main")
    if change == "packed":
        repository.git("pack-refs", "--all")
    assert links.find(repository.git_dir, [commit]) == {commit: _link(commit)}


def test_the_reftable_layout_is_seen_too(tmp_path):
    path = tmp_path / "clone"
    made = subprocess.run(["git", "init", "-q", "--ref-format=reftable", str(path)], capture_output=True, timeout=5)
    if made.returncode:
        pytest.skip("this Git has no reftable")
    shutil.rmtree(path / ".git" / "hooks", ignore_errors=True)
    repository = object.__new__(_Repository)
    repository.path, repository.git_dir = path, str(path / ".git")
    repository.git("commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "first")
    repository.git("remote", "add", "origin", HTTPS)
    commit = repository.commit("work")
    links = CommitLinks()
    assert links.find(repository.git_dir, [commit]) == _unseen(commit)
    repository.push(commit)
    assert links.find(repository.git_dir, [commit]) == {commit: _link(commit)}


def test_a_slow_git_gives_no_link_in_time_and_rests_before_the_next_try(repository, processes, monkeypatch, tmp_path):
    commit = repository.push(repository.commit("pushed"))
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "git").write_text("#!/bin/sh\nexec sleep 5\n")
    (binary / "git").chmod(0o700)
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{path}")
    now = [100.0]
    links = CommitLinks(clock=lambda: now[0])
    began = monotonic()
    assert links.find(repository.git_dir, [commit]) == {}
    assert monotonic() - began < 0.5
    assert links.find(repository.git_dir, [commit]) == {}
    assert len(processes) == 1
    monkeypatch.setenv("PATH", path)
    now[0] += commit_lookup.REST_SECONDS
    assert links.find(repository.git_dir, [commit]) == {commit: _link(commit)}


def test_a_commit_that_arrives_later_is_asked_for_again(repository, processes, monkeypatch, tmp_path):
    """Nothing tells the board that a missing commit has arrived, so that answer is kept only for a while."""
    known = repository.push(repository.commit("known"))
    other = _Repository(tmp_path / "other")
    late = other.commit("made elsewhere")
    now = [100.0]
    links = CommitLinks(clock=lambda: now[0])
    assert links.find(repository.git_dir, [known, late]) == {known: _link(known), late: NO_LINK}
    before = len(processes)
    name = Path("objects", late[:2], late[2:])
    (repository.path / ".git" / name).parent.mkdir(exist_ok=True)
    shutil.copy(other.path / ".git" / name, repository.path / ".git" / name)
    assert links.find(repository.git_dir, [known, late]) == {known: _link(known), late: NO_LINK}
    assert len(processes) == before
    now[0] += commit_lookup.REST_SECONDS
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", str(tmp_path))
    # A lookup that fails does not take the earlier answer away.
    assert links.find(repository.git_dir, [known, late]) == {known: _link(known), late: NO_LINK}
    monkeypatch.setenv("PATH", path)
    now[0] += commit_lookup.REST_SECONDS
    assert links.find(repository.git_dir, [known, late]) == {known: _link(known), late: UNSEEN}
    assert not any(known in args for args in processes[before:])


def test_a_removed_origin_is_an_answer(repository):
    commit = repository.push(repository.commit("pushed"))
    links = CommitLinks()
    assert links.find(repository.git_dir, [commit]) == {commit: _link(commit)}
    repository.git("config", "--remove-section", "remote.origin")
    assert links.find(repository.git_dir, [commit]) == _nowhere(commit)


def test_a_failed_lookup_leaves_out_only_the_ids_that_it_could_not_check(repository, monkeypatch, tmp_path):
    known = repository.push(repository.commit("known"))
    local, new = repository.commit("local"), repository.commit("asked later")
    now = [100.0]
    links = CommitLinks(clock=lambda: now[0])
    links.find(repository.git_dir, [known, local])
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", str(tmp_path))
    for _ in range(2):  # The failure itself, and the rest after it.
        assert links.find(repository.git_dir, [known, local, new]) == {known: _link(known), local: UNSEEN}
    # After a change nothing old is an answer any more.
    monkeypatch.setenv("PATH", path)
    repository.git("remote", "set-url", "origin", "https://github.com/other/place")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert links.find(repository.git_dir, [known, local]) == {}
    monkeypatch.setenv("PATH", path)
    now[0] += commit_lookup.REST_SECONDS
    assert links.find(repository.git_dir, [known, local]) == {
        known: _link(known, "https://github.com/other/place"), local: UNSEEN,
    }


def test_branches_that_cannot_be_read_are_no_answer(repository, processes):
    commit = repository.push(repository.commit("pushed"))
    branches = repository.path / ".git" / "refs" / "remotes" / "origin"
    branches.chmod(0)
    try:
        assert CommitLinks().find(repository.git_dir, [commit]) == {}
    finally:
        branches.chmod(0o700)
    assert processes == []


def test_the_kept_ids_and_repositories_are_limited(tmp_path, monkeypatch, processes):
    monkeypatch.setattr(commit_lookup, "_KEPT_COMMITS", 3)
    monkeypatch.setattr(commit_lookup, "_KEPT_REPOSITORIES", 2)
    links = CommitLinks()
    repositories = [_Repository(tmp_path / f"clone-{number}") for number in range(3)]
    for repository in repositories:
        base = repository.push(repository.commit("base"))
        ids = [base, *(repository.commit(f"local {number}", base) for number in range(5))]
        # More than are kept still get an answer.
        assert links.find(repository.git_dir, ids) == _unseen(*ids) | {base: _link(base)}
    assert len(links._repositories) == 2
    assert all(len(kept.known) == 3 for kept in links._repositories.values())


def test_too_many_unpushed_commits_or_branches_give_no_guess(repository, monkeypatch):
    base = repository.push(repository.commit("base"))
    tip = base
    for number in range(4):
        tip = repository.commit(f"local {number}", tip)
    monkeypatch.setattr(commit_lookup, "_MAX_UNPUSHED", 3)
    assert CommitLinks().find(repository.git_dir, [base, tip]) == {}
    assert CommitLinks().find(repository.git_dir, [base]) == {base: _link(base)}
    monkeypatch.setattr(commit_lookup, "_MAX_BRANCH_FILES", 1)
    repository.push(base, "two")
    assert CommitLinks().find(repository.git_dir, [base]) == {}


# The read over HTTP.

def _ask(board, commits, channel="%23ctx-fix"):
    return board.call("GET", f"/api/v1/commit-links?board={channel}&commits={','.join(commits)}", headers=board.owner_headers())


def _git(board, *args):
    subprocess.run(["git", "-C", str(board.repo), *args], check=True, timeout=5)


def test_the_page_reads_links_for_the_commits_of_one_board(http_board):  # noqa: F811
    _git(http_board, "remote", "add", "origin", "git@github.com:example/board.git")
    pushed, local = http_board.make_commit("pushed"), http_board.make_commit("local")
    _git(http_board, "update-ref", "refs/remotes/origin/main", pushed)
    reply = _ask(http_board, [local, pushed])
    assert (reply.status, reply.data) == (200, {"items": [
        {"commit": local, "url": None, "state": "not_seen"},
        {"commit": pushed, "url": f"{HTTPS}/commit/{pushed}", "state": "github"},
    ]})


def test_a_board_without_a_repository_answers_without_links(http_board):  # noqa: F811
    commit = http_board.make_commit("local")
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute("UPDATE channels SET git_dir=NULL")
    assert _ask(http_board, [commit]).data == {"items": [{"commit": commit, "url": None, "state": "no_link"}]}


def test_a_commit_that_could_not_be_checked_is_left_out(http_board, monkeypatch):  # noqa: F811
    checked, other = http_board.make_commit("checked"), http_board.make_commit("other")
    monkeypatch.setattr(CommitLinks, "find", lambda *_: {checked: commit_lookup.NO_LINK})
    reply = _ask(http_board, [other, checked])
    assert (reply.status, reply.data) == (200, {"items": [{"commit": checked, "url": None, "state": "no_link"}]})


def test_a_lookup_that_takes_too_long_is_busy_and_not_an_answer(http_board, monkeypatch):  # noqa: F811
    monkeypatch.setattr(CommitLinks, "find", lambda *_: sleep(0.8) or {})
    reply = _ask(http_board, [http_board.make_commit("local")])
    assert (reply.status, reply.data["error"]["code"]) == (503, "busy")


def test_a_token_in_the_address_reaches_no_answer_and_no_log(http_board, caplog):  # noqa: F811
    _git(http_board, "remote", "add", "origin", "https://someone:hunter2@github.com/example/board")
    commit = http_board.make_commit("pushed")
    _git(http_board, "update-ref", "refs/remotes/origin/main", commit)
    reply = _ask(http_board, [commit])
    assert reply.data == {"items": [{"commit": commit, "url": None, "state": "no_link"}]}
    assert "hunter2" not in json.dumps(reply.data) + caplog.text


@pytest.mark.parametrize("query, status, code", [
    ("commits=" + "a" * 40, 400, "invalid_input"),
    ("board=%23ctx-fix", 400, "invalid_input"),
    ("board=%23ctx-fix&commits=", 400, "invalid_input"),
    ("board=%23ctx-fix&commits=abc1234", 400, "invalid_input"),
    ("board=%23ctx-fix&commits=--all", 400, "invalid_input"),
    ("board=%23ctx-fix&commits=" + "A" * 40, 400, "invalid_input"),
    ("board=%23ctx-fix&commits=" + ",".join(["a" * 40] * 41), 400, "invalid_input"),
    ("board=%23ctx-fix&other=1&commits=" + "a" * 40, 400, "invalid_input"),
    ("board=%23nowhere&commits=" + "a" * 40, 404, "not_found"),
])
def test_other_questions_are_refused(http_board, query, status, code):  # noqa: F811
    reply = http_board.call("GET", f"/api/v1/commit-links?{query}", headers=http_board.owner_headers())
    assert (reply.status, reply.data["error"]["code"]) == (status, code)


def test_links_need_the_owner_cookie(http_board):  # noqa: F811
    assert http_board.call("GET", f"/api/v1/commit-links?board=%23ctx-fix&commits={'a' * 40}").status == 401
