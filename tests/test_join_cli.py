import json
import os
from pathlib import Path
import re
import subprocess

import pytest

from helpers_server import http_board
from test_cli import BOARD


_HOST_MARKERS = (
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT",
)


def invoke(*args, cwd, identity=None, chat=None):
    env = os.environ.copy()
    for name in _HOST_MARKERS:
        env.pop(name, None)
    if identity is not None:
        env["BOARD_AS"] = identity
    if chat is not None:
        env["OPENCODE_SESSION_ID"] = chat
    return subprocess.run([BOARD, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=5)


def join_as(kind, role, *, cwd):
    return join("join", "--kind", kind, "--role", role, cwd=cwd)


def join(*args, cwd, chat=None):
    reply = invoke(*args, cwd=cwd, chat=chat)
    assert reply.returncode == 0, reply.stderr
    match = re.fullmatch(r"board --as ([a-z0-9-]+@[a-z0-9]+)\n", reply.stdout)
    assert match, "expected one reusable prefix"
    return match[1]


@pytest.mark.parametrize("args,env,code,status", [
    (["--as", "a@1111"], "b@2222", "identity_conflict", 2),
    (["--as", "OwNeR"], None, "not_allowed", 3),
    (["--as", "OWNER@1111"], None, "not_allowed", 3),
    (["--as", "unknown@abcd"], None, "no_session", 3),
    ([], None, "no_window", 3),
])
def test_identity_selection(tmp_path, monkeypatch, args, env, code, status):
    for name in _HOST_MARKERS:
        monkeypatch.delenv(name, raising=False)
    reply = invoke(*args, "whoami", cwd=tmp_path, identity=env)
    assert reply.returncode == status and reply.stderr.startswith(code)
    if code in {"no_session", "no_window"}:
        assert "board join" in reply.stderr


def test_session_modes_and_resume_hint(http_board, tmp_path):
    identity = join("join", "Codex-Builder-Fresh", "--kind", "codex", cwd=http_board.repo)
    name, handle = identity.split("@")
    directory = Path(os.environ["BOARD_STATE"]) / "sessions"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert (directory / identity).stat().st_mode & 0o777 == 0o600
    new = join("join", name, "--kind", "codex", "--resume", handle, cwd=http_board.repo)
    assert new != identity
    old = invoke("whoami", cwd=tmp_path, identity=identity)
    assert old.returncode == 3 and old.stderr.startswith("session_replaced") and "stop" in old.stderr.lower()


def test_joined_agents_complete_review_over_socket(http_board, tmp_path):
    # A parent may review its helper's work; a helper may not review its parent's.
    reviewer = join("join", "--kind", "claude", cwd=http_board.repo)
    builder = join("--as", reviewer, "join", "--helper", "codex-builder", "--kind", "codex",
                   "--channel", "general", cwd=http_board.repo)

    def run(actor, *args):
        reply = invoke("--json", *args, cwd=tmp_path, identity=actor)
        assert reply.returncode == 0, reply.stderr
        return json.loads(reply.stdout)

    name, handle = builder.split("@")
    who = run(builder, "whoami")
    assert (who["name"], who["kind"], who["handle"], who["channels"], who["joined_by"], who["saved_claims"]) == (
        name, "codex", handle, ["general"], reviewer.split("@")[0], {},
    )
    brief = tmp_path / "brief"
    brief.write_text("Build it")
    run(reviewer, "coordinator", "take", "general")
    task = run(reviewer, "task", "create", "general", "--brief", str(brief),
               "--team", "claude", "--builder", name, "--reviewer", reviewer.split("@")[0])["task_id"]
    claim = run(builder, "task", "claim", task, "--worktree", str(http_board.repo))
    assert run(builder, "whoami")["saved_claims"][task]["claim_id"] == claim["id"]
    post = run(builder, "post", task, "ready")
    commit = http_board.make_commit("Change ready for review")
    review = run(builder, "review", "request", task, "--commit", commit, "--cause", post["id"])
    assert run(reviewer, "review", "verdict", task, "--commit", commit, "--cause",
               review["id"], "pass", "verified")["state"] == "passed_review"


def test_task_names_validated_before_brief_or_session_access(tmp_path):
    reply = invoke("--as", "other@aaaa", "task", "create", "general",
                   "--builder", "OWNER", "--reviewer", "reviewer", "--brief", "absent", cwd=tmp_path)
    assert reply.stderr.startswith("not_allowed")


def test_saved_claim_list_is_bounded(http_board, tmp_path):
    identity = join("join", "codex-builder", "--kind", "codex", cwd=http_board.repo)
    claims = Path(os.environ["BOARD_STATE"]) / "claims" / "codex-builder"
    claims.mkdir(parents=True)
    for number in range(1, 52):
        (claims / f"T{number}.json").write_text(json.dumps({"claim_id": "c-1", "worktree": str(tmp_path)}))
    assert len(json.loads(invoke("--json", "whoami", cwd=tmp_path, identity=identity).stdout)["saved_claims"]) == 50
