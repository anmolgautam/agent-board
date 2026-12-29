"""Owner-terminal project setup attaches a checkout without taking a lead seat."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from agent_board import cli, cli_lifecycle
from agent_board.client import Client
from agent_board.install import init_repository
from agent_board.paths import Paths
from agent_board.store_repo import git
from conftest import OWNER
from helpers_server import http_board  # noqa: F401
from waits import MUST_HAPPEN


@pytest.fixture
def setup(http_board, tmp_path, monkeypatch):  # noqa: F811
    home = tmp_path / "tool-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.chdir(http_board.repo)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    Paths().save_owner_token(http_board.tokens[OWNER])
    return http_board


def invoke(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["board", "init", "--json", *args])
    code = cli.main()
    out = capsys.readouterr()
    return code, json.loads(out.out) if out.out else {}, out.err


def bound(board):
    with closing(sqlite3.connect(board.database)) as db:
        return db.execute("SELECT repo,branch,lead FROM channels WHERE channel='trial'").fetchone()


def commit_assets(repo):
    init_repository(repo, tool_dirs=())
    git(repo, "add", "-f", ".board/gate.conf", "skills/agent-board/scripts/gate.sh", ".github/workflows/agent-board-gate.yml")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Install gate")


def test_attach_existing_branch_keeps_seat_and_filesystem(setup, monkeypatch, capsys):
    repo = setup.repo
    git(repo, "branch", "trial-work")
    args = ("--channel", "trial", "--branch", "trial-work")
    before = git(repo, "symbolic-ref", "HEAD")
    code, preview, _ = invoke(monkeypatch, capsys, *args, "--dry-run")
    assert code == 0 and preview["binding"]["action"] == "create"
    assert bound(setup) is None and not (repo / ".board/gate.conf").exists()
    code, result, _ = invoke(monkeypatch, capsys, *args)
    assert code == 0 and result["binding"]["lead"] is None
    assert len(result["tools"]) == 4
    assert bound(setup) == (str(repo.resolve()), "trial-work", None)
    assert git(repo, "symbolic-ref", "HEAD") == before
    assert invoke(monkeypatch, capsys, "--channel", "trial")[1]["binding"]["action"] == "kept"


@pytest.mark.parametrize("args,reason", [
    (("--branch", "missing"), "branch_missing"),
    (("--branch", "main"), "protected_branch"),
    (("--branch", "master"), "protected_branch"),
    (("--branch", "HEAD"), "protected_branch"),
    (("--branch", "bad..name"), "invalid_branch"),
    (("--branch", "missing", "--create-branch"), "gate_files_uncommitted"),
    ((), "branch_required"),
])
def test_preflight_refuses_before_writing(setup, monkeypatch, capsys, args, reason):
    code, result, _ = invoke(monkeypatch, capsys, "--channel", "trial", *args)
    assert code != 0 and result["binding"]["reason"] == reason
    assert not (setup.repo / ".board/gate.conf").exists()
    assert not git(setup.repo, "branch", "--list", "missing")
    assert bound(setup) is None


def test_create_branch_at_committed_gate_sha_and_keep_checkout(setup, monkeypatch, capsys):
    repo = setup.repo
    commit_assets(repo)
    sha = git(repo, "rev-parse", "HEAD")
    prior = git(repo, "branch", "--show-current")
    args = ("--channel", "trial", "--branch", "new-work", "--create-branch")
    code, result, _ = invoke(monkeypatch, capsys, *args, "--dry-run")
    assert code == 0 and result["binding"]["base_sha"] == sha
    assert not git(repo, "branch", "--list", "new-work") and bound(setup) is None
    code, result, _ = invoke(monkeypatch, capsys, *args)
    assert code == 0 and result["binding"]["base_sha"] == sha
    assert git(repo, "rev-parse", "refs/heads/new-work") == sha
    assert git(repo, "branch", "--show-current") == prior
    assert invoke(monkeypatch, capsys, *args)[1]["binding"]["action"] == "kept"
    (repo / ".board/gate.conf").write_text("# changed\n")
    refused = invoke(monkeypatch, capsys, "--channel", "another", "--branch", "other-work", "--create-branch")
    assert refused[1]["binding"]["reason"] == "gate_files_uncommitted"
    assert not git(repo, "branch", "--list", "other-work")


def test_reattach_never_changes_checkout_or_branch(setup, monkeypatch, capsys, tmp_path):
    from conftest import init_committed_git

    git(setup.repo, "branch", "work")
    args = ("--channel", "trial", "--branch", "work")
    assert invoke(monkeypatch, capsys, *args)[0] == 0
    assert invoke(monkeypatch, capsys, "--channel", "trial", "--branch", "other")[0] != 0
    other = tmp_path / "other"
    init_committed_git(other)
    monkeypatch.chdir(other)
    code, result, _ = invoke(monkeypatch, capsys, *args)
    assert code != 0 and result["binding"]["reason"] == "channel_bound_elsewhere"
    assert str(setup.repo.resolve()) in result["text"]
    assert not (other / ".board/gate.conf").exists()
    assert bound(setup) == (str(setup.repo.resolve()), "work", None)


def test_owner_terminal_required_before_local_writes(setup, monkeypatch, capsys):
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    code, _, _ = invoke(monkeypatch, capsys, "--channel", "trial", "--branch", "work")
    assert code != 0
    assert not (setup.repo / ".board/gate.conf").exists()
    assert bound(setup) is None


def test_owner_client_allows_only_the_new_attach_operation(monkeypatch):
    from agent_board.errors import InvalidInput

    requested = []
    client = Client(Paths().socket, owner_token="test-only")

    def send(req, *, timeout):
        requested.append((req.get_method(), req.full_url))
        assert req.get_header("Authorization") == "Owner test-only"
        return {}

    monkeypatch.setattr(client, "_send", send)
    client.request("POST", "/owner/repo/attach")
    with pytest.raises(InvalidInput):
        client.request("POST", "/owner/repo/other")
    with pytest.raises(InvalidInput):
        client.request("GET", "/owner/repo/attach")
    assert requested == [("POST", "http://localhost/owner/repo/attach")]


def test_missing_gate_file_in_plan_blocks_branch_creation_before_writes(setup, monkeypatch, capsys):
    repo = setup.repo
    init_repository(repo, tool_dirs=(), install_ci=False)
    script = repo / "skills/agent-board/scripts/gate.sh"
    text = script.read_bytes()
    script.unlink()
    git(repo, "add", "-f", ".board/gate.conf")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Install local gate")
    args = ("--channel", "trial", "--branch", "new-work", "--create-branch")
    for extra in (("--dry-run",), ()):
        code, result, _ = invoke(monkeypatch, capsys, *args, *extra)
        assert code != 0 and result["binding"]["reason"] == "gate_files_uncommitted"
        assert not script.exists() and bound(setup) is None
    script.write_bytes(text)
    git(repo, "add", "-f", "skills/agent-board/scripts/gate.sh")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Install the script")
    # The project was set up without the workflow. That stays so without the option.
    assert invoke(monkeypatch, capsys, *args)[0] == 0
    assert not (repo / ".github/workflows/agent-board-gate.yml").exists()


def test_local_skill_conflict_prevents_binding(setup, monkeypatch, capsys):
    repo = setup.repo
    git(repo, "branch", "work")
    link = Path.home() / ".claude/skills/agent-board"
    link.parent.mkdir(parents=True)
    link.symlink_to("mine")
    code, _, _ = invoke(monkeypatch, capsys, "--channel", "trial", "--branch", "work", "--dev")
    assert code != 0
    assert not (repo / ".board/gate.conf").exists() and bound(setup) is None


def test_explicit_no_attach_works_offline(git_root, tmp_path, monkeypatch, capsys):
    home = tmp_path / "profile"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.chdir(git_root)
    code, result, _ = invoke(monkeypatch, capsys, "--no-attach")
    assert code == 0 and "binding" not in result
    assert len(result["tools"]) == 4 and (git_root / ".board/gate.conf").exists()


def test_readme_quickstart_reaches_builder_claim_on_fresh_board(tmp_path, monkeypatch, capsys):
    import shlex
    import subprocess
    from threading import Event, Thread
    from types import SimpleNamespace

    from agent_board import cli_owner, release
    from agent_board.server import create_server
    from agent_board.store import Store
    from conftest import init_committed_git

    repo = tmp_path / "project"
    init_committed_git(repo)
    git(repo, "branch", "-M", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    home = tmp_path / "fresh-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    for key in cli_lifecycle.AGENT_MARKERS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    # The tools of this computer play no part, and a question never reaches its real terminal.
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "Applications")
    monkeypatch.setattr(cli_owner, "typed_line", lambda _text: "n")
    opened = []
    # Exercise owner login with a disposable credential, suppressing the system browser.
    monkeypatch.setattr(cli_owner, "subprocess", SimpleNamespace(DEVNULL=subprocess.DEVNULL, run=lambda *args, **kw: opened.append(True)))
    paths = Paths()
    paths.home.mkdir(parents=True, exist_ok=True)
    with closing(Store(paths.db)) as store:
        token = store.bootstrap_owner()
    paths.save_owner_token(token)

    def board_cmd(*args):
        monkeypatch.setattr(sys, "argv", ["board", *args])
        code = cli.main()
        output = capsys.readouterr()
        assert code == 0, output.err
        return output.out.strip()

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    recipe = readme.split("3. **Set up your project", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    with create_server(paths.db, port=0, owner_token=token) as service:
        ready = Event()
        thread = Thread(target=service.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
        thread.start()
        try:
            assert ready.wait(timeout=MUST_HAPPEN)
            board_cmd("up")
            assert opened == [True]
            for line in recipe.strip().splitlines():
                program, *args = shlex.split(line)
                if program == "git":
                    git(repo, *args)
                else:
                    assert program == "board"
                    board_cmd(*args)
            git(repo, "add", "-f", ".board/gate.conf", "skills/agent-board/scripts/gate.sh",
                ".github/workflows/agent-board-gate.yml")
            git(repo, "commit", "--only", "-m", "Add the Agent Board gate", "--",
                ".board/gate.conf", "skills/agent-board/scripts/gate.sh",
                ".github/workflows/agent-board-gate.yml")
            board_cmd("init", "--channel", "demo", "--branch", "demo-work", "--create-branch")
            lead = board_cmd("join", "claude-lead", "--kind", "claude", "--channel", "demo").split()[-1]
            board_cmd("--as", lead, "lead", "take", "demo")
            board_cmd("--as", lead, "team", "create", "demo", "docs")
            builder = board_cmd("join", "codex-builder", "--kind", "codex", "--channel", "demo", "--team", "docs").split()[-1]
            (repo / "brief.md").write_text("Document the project.\n")
            created = board_cmd("--as", lead, "task", "create", "demo", "--team", "docs", "--brief", "brief.md",
                             "--builder", "codex-builder", "--reviewer", "claude-lead", "--owned-file", "intro.md").split()
            task, cause = created[0], created[-1]
            claim = board_cmd("--as", builder, "task", "claim", task, "--new-worktree", "--cause", cause)
            assert f"claimed {task}" in claim
            assert git(repo, "branch", "--show-current") == "main"
            assert git(repo, "show", "demo-work:.board/gate.conf")
        finally:
            service.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_server_down_refuses_before_setup(git_root, tmp_path, monkeypatch, capsys):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.chdir(git_root)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    code, result, _ = invoke(monkeypatch, capsys, "--channel", "trial", "--branch", "work")
    assert code != 0 and result["binding"]["reason"] == "unreachable"
    assert "board up" in result["text"]
    assert not (git_root / ".board").exists()


def test_binding_route_requires_owner_and_exact_toplevel(setup):
    from conftest import BUILDER

    body = dict(channel="trial", branch="work", repo=str(setup.repo))
    path = "/owner/repo/attach"
    for actor in (None, BUILDER):
        reply = setup.call("POST", path, unix=True, as_agent=actor, body=body)
        assert reply.status == 401
    subdir = setup.repo / "subdir"
    subdir.mkdir()
    owner = Client(Paths().socket, owner_token=setup.tokens[OWNER])
    refused = owner.request("POST", path, **{**body, "repo": str(subdir)})
    assert refused["reason"] == "not_git_root"
    assert bound(setup) is None


def test_concurrent_first_attach_has_one_winner(setup):
    from concurrent.futures import ThreadPoolExecutor

    repo = setup.repo
    for branch in ("first-work", "second-work"):
        git(repo, "branch", branch)

    def bind(branch):
        owner = Client(Paths().socket, owner_token=setup.tokens[OWNER])
        return owner.request("POST", "/owner/repo/attach", channel="trial", repo=str(repo), branch=branch)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(bind, ("first-work", "second-work")))
    assert sorted(result["action"] for result in results) == ["created", "refused"]
    winner, = [result["branch"] for result in results if result["action"] == "created"]
    assert bound(setup) == (str(repo.resolve()), winner, None)
