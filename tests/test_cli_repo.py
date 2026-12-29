"""Public socket and real Git tests for repository-bound board startup."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from helpers_server import http_board
from test_join_cli import invoke
from test_store_repo import git


def up(root, name, channel):
    result = invoke("--json", "up", name, "--kind", "codex", "--channel", channel,
                    "--branch", "working", cwd=root)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_concurrent_cli_up_one_lead_one_login_and_bound_repo(http_board):
    root = http_board.repo
    with ThreadPoolExecutor(max_workers=2) as pool:
        starts = list(pool.map(lambda name: up(root, name, "concurrent"), ["codex-lead-one", "codex-lead-two"]))
    leads = {r["lead"] for r in starts}
    assert len(leads) == 1
    assert all("login_url" not in r for r in starts)
    assert all("secret" not in r for r in starts)
    leader = next(r for r in starts if r["name"] == r["lead"])
    selector = f"{leader['name']}@{leader['handle']}"
    linked = root.parent / "detached"
    git(root, "worktree", "add", "-q", "--detach", str(linked))
    again = invoke("--json", "up", identity=selector, cwd=linked)
    assert again.returncode == 0, again.stderr
    assert "login_url" not in json.loads(again.stdout)
    assert (root / ".git/info/exclude").read_text().splitlines().count(".board/") == 1
    nested = root / "nested"
    nested.mkdir()
    git(nested, "init", "-q")
    for command in (("join", "grok-builder", "--kind", "cursor"), ("up", "codex-builder", "--kind", "codex")):
        refused = invoke(*command, "--channel", "concurrent", cwd=nested)
        assert refused.returncode == 3 and refused.stderr.startswith("wrong_repo")
    assert invoke("join", "opencode-builder", "--kind", "opencode", "--channel", "concurrent", cwd=root,
                  chat="ses_firstchat00000Aab12").returncode == 0
    assert invoke("join", "codex-helper", "--kind", "codex", "--helper", identity=selector,
                  cwd=nested).stderr.startswith("wrong_repo")


def test_external_git_metadata_cannot_override_public_checkout(http_board):
    root = http_board.repo
    nested = root / "foreign"
    nested.mkdir()
    git(nested, "init", "-q")
    response = http_board.call("POST", "/join", unix=True, body={
        "name": "foreign", "kind": "claude", "channels": ["#ctx-fix"],
        "repo": str(nested), "git_dir": str(root / ".git"),
    })
    assert response.status == 403 and response.data["error"] == "wrong_repo"


def test_board_start_does_not_mint_an_unrequested_login_key(tmp_path, monkeypatch):
    from contextlib import closing
    from agent_board import auth
    from agent_board.store import Store

    with closing(Store(tmp_path / "board")) as store:
        token = store.bootstrap_owner()
        issued = []
        new_nonce = auth.secrets.token_urlsafe

        def record_nonce(size):
            issued.append(size)
            return new_nonce(size)

        monkeypatch.setattr(auth.secrets, "token_urlsafe", record_nonce)
        owner = auth.RequestAuth(store, token)
        assert issued == []
        owner.open(token)
        assert issued == [32]


def test_generated_claim_and_takeover_from_detached_stale_head(http_board):
    from test_join_cli import join

    root = http_board.repo
    branch = "working"
    git(root, "branch", branch)
    first = invoke("--json", "up", "claude-lead", "--kind", "claude", "--branch", branch, cwd=root)
    assert first.returncode == 0, first.stderr
    session = json.loads(first.stdout)
    lead = f"claude-lead@{session['handle']}"
    worker = join("join", "codex-builder", "--kind", "codex", cwd=root)
    replacement = join("join", "codex-builder-other", "--kind", "codex", cwd=root)
    (root / "brief").write_text("New work")
    event = json.loads(invoke("--json", "task", "create", "general", "--brief", "brief",
                              "--team", "codex", identity=lead, cwd=root).stdout)
    task = event["task_id"]
    claim_args = ("--json", "task", "claim", task, "--new-worktree", "--cause", event["id"])
    initial = invoke(*claim_args, cwd=root, identity=worker)
    assert initial.returncode == 0, initial.stderr
    old = json.loads(initial.stdout)
    assert json.loads(invoke(*claim_args, cwd=root, identity=worker).stdout)["id"] == old["id"]
    path = Path(old["worktree"])
    git(path, "checkout", "-q", "--detach")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-qm", "private progress")
    sha = git(path, "rev-parse", "HEAD")
    http_board.clock.advance(601)
    thread = json.loads(invoke("--json", "read", task, cwd=root, identity=lead).stdout)
    stale = thread["events"][-1]["id"]
    take = invoke("--json", "takeover", task, "--new-worktree", "--cause", stale, cwd=root, identity=replacement)
    assert take.returncode == 0, take.stderr
    new = json.loads(take.stdout)
    assert new["id"] != old["id"] and git(new["worktree"], "rev-parse", "HEAD") == sha
    assert path.exists() and not git(root, "status", "--porcelain", "--", ".board/")
