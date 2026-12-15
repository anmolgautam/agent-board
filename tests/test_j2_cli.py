from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory

import pytest

from agent_board import cli
from agent_board.client import InvalidResponse
from agent_board.errors import Busy
from agent_board.paths import Paths
from agent_board.server import create_server
from test_join_cli import invoke, join, join_as
from conftest import BUILDER, add_worktree
from helpers_server import http_board


@contextmanager
def checkout(repo):
    with TemporaryDirectory(dir="/tmp", prefix="j2-git-") as root:
        yield add_worktree(repo, Path(root) / "checkout")


def command(actor, cwd, *args):
    result = invoke("--json", *args, identity=actor, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def create_task(lead, cwd):
    command(lead, cwd, "coordinator", "take", "general")
    team = invoke("team", "create", "general", "codex", cwd=cwd, identity=lead)
    assert team.returncode == 0 or team.stderr.startswith("already_exists ")
    (cwd / "brief").write_text("Build a feature")
    return command(lead, cwd, "task", "create", "general", "--brief", "brief", "--team", "codex")


@pytest.mark.parametrize("worker_first", [False, True], ids=["lead-first", "worker-first"])
def test_frozen_acceptance_full_flow(http_board, tmp_path, worker_first):
    if worker_first:
        worker = join_as("codex", "builder", cwd=http_board.repo)
        assert command(worker, tmp_path, "task", "next")["tasks"] == []
    lead = join_as("claude", "lead", cwd=http_board.repo)
    created = create_task(lead, tmp_path)
    if not worker_first:
        worker = join_as("codex", "builder", cwd=http_board.repo)
    task = created["task_id"]
    assert [item["id"] for item in command(worker, tmp_path, "task", "next")["tasks"]] == [task]
    with checkout(http_board.repo) as root:
        claim = command(worker, root, "task", "claim", task, "--worktree", ".", "--cause", created["id"])
        assert command(worker, root, "task", "claim", task, "--worktree", ".", "--cause", created["id"]) == claim
        assert command(worker, tmp_path, "whoami")["saved_claims"][task]["worktree"] == str(root)
        sub = root / "sub"
        sub.mkdir()
        assert command(worker, sub, "claim", "check", task)["id"] == claim["id"]
        for args in (("claim", "check", task), ("run", task, "--", "/usr/bin/true")):
            refusal = invoke(*args, cwd=tmp_path, identity=worker)
            assert refusal.stderr.startswith("worktree_mismatch")
        ask = command(worker, root, "ask", task, "@coordinator", "Keep all results?", "--cause", created["id"])
        wait = invoke("wait", "--for-me", "--timeout", "0", cwd=tmp_path, identity=lead)
        assert any(ask["id"] in line and "question" in line for line in wait.stdout.splitlines())
        handoff = invoke("handoff", task, cwd=tmp_path, identity=lead)
        assert "question" in handoff.stdout and "Keep all results?" in handoff.stdout
        asked = command(lead, tmp_path, "decision", "ask", task, "Keep all results?",
                        "--rec", "Keep three", "--option", "Three", "--option", "All", "--cause", ask["id"])
        reply = command(lead, tmp_path, "decision", "answer", asked["data"]["decision_id"],
                        "--relayed", "Keep four results.")
        assert reply["state"] == "building" and reply["data"]["source"] == "owner"
        read = invoke("read", task, cwd=root, identity=worker)
        assert "owner, relayed by claude-lead" in read.stdout
        command(lead, tmp_path, "answer", ask["data"]["question_id"], "Keep four.", "--cause", reply["id"])
        command(lead, tmp_path, "task", "assign", task, "--reviewer", "claude-lead")
        commit = http_board.make_commit("Change ready for review")
        request = command(worker, root, "review", "request", task, "--commit", commit, "--cause", reply["id"])
        passed = command(lead, tmp_path, "review", "verdict", task, "--commit", commit,
                         "--cause", request["id"], "pass", "Verified")
        merged = http_board.make_commit("Merge the change", parent=commit)
        done = command(lead, tmp_path, "task", "done", task, "--merged", merged, "--cause", passed["id"])
        assert done["state"] == "done"
        assert not (Paths().claims / "codex-builder" / f"{task}.json").exists()
        assert command(worker, tmp_path, "whoami")["saved_claims"] == {}


def test_frozen_acceptance_handover_and_web(http_board, tmp_path):
    lead = join_as("claude", "lead", cwd=http_board.repo)
    worker = join_as("codex", "builder", cwd=http_board.repo)
    successor = join("join", "claude-lead-next", "--kind", "claude", cwd=http_board.repo)
    created = create_task(lead, tmp_path)
    task = created["task_id"]
    with checkout(http_board.repo) as root:
        command(worker, root, "task", "claim", task, "--worktree", ".")
        ask = command(worker, root, "ask", task, "@coordinator", "Open agent question")
        second = command(worker, root, "ask", task, "@lead", "Open named question")
        asked = command(lead, tmp_path, "decision", "ask", task, "Open owner decision", "--rec", "One",
                        "--option", "One", "--option", "Two", "--cause", ask["id"])
        command(successor, tmp_path, "coordinator", "take", "general", "--replace", "--expect", "claude-lead:1")
        entries = command(successor, tmp_path, "wait", "--for-me", "--timeout", "0")["entries"]
        assert {ask["id"], second["id"], asked["id"]} <= {entry["id"] for entry in entries}
        handoff = command(worker, root, "handoff", task)
        assert (handoff["coordinator"], handoff["state"]) == ("claude-lead-next", "blocked_owner")
        cookie = http_board.owner_headers()["Cookie"]
        page = web_page(http_board, task, cookie)
        sidebar = page.split("<nav", 1)[1].split("</nav>", 1)[0]
        task_content = page.split('<dl class="handoff"', 1)[1].split("</dl>", 1)[0]
        for label in ("claude-lead-next", "Open agent question", "Open named question", "Open owner decision"):
            assert label in sidebar
            assert label in task_content
        assert "<form" not in page
        did = asked["data"]["decision_id"]
        rejected = invoke("decision", "answer", did, "--relayed", "No", identity=lead, cwd=tmp_path)
        assert rejected.stderr.startswith("not_allowed")
        for _ in range(2):
            answer = command(successor, tmp_path, "decision", "answer", did, "--relayed", "Owner says three.")
        assert answer["state"] == "building"
        result = command(worker, root, "wait", "--for-me", "--timeout", "0")
        assert sum(entry["type"] == "decision.answer" for entry in result["entries"]) == 1
        assert "owner, relayed by claude-lead-next" in web_page(http_board, task, cookie)
        assert command(worker, root, "claim", "check", task)["lease_until"] == 700


def web_page(board, task, cookie):
    from urllib.parse import urlsplit
    address = urlsplit(board.origin)
    connection = HTTPConnection(address.hostname, address.port, timeout=5)
    try:
        connection.request("GET", f"/legacy/tasks/{task}", headers={"Cookie": cookie})
        response = connection.getresponse()
        assert response.status == 200
        return response.read().decode()
    finally:
        connection.close()


def test_git_root_and_claim_race_over_socket(http_board, tmp_path):
    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    task = create_task(lead, tmp_path)["task_id"]
    with checkout(http_board.repo) as root:
        sub = root / "sub"
        sub.mkdir()
        for path in (tmp_path, sub):
            result = invoke("task", "claim", task, "--worktree", str(path), identity=worker, cwd=tmp_path)
            assert result.stderr.startswith("not_git_root")
        with ThreadPoolExecutor(max_workers=8) as pool:
            attempts = list(pool.map(
                lambda _: invoke("task", "claim", task, "--worktree", ".", identity=worker, cwd=root),
                range(8),
            ))
        # Same builder and checkout: a loser that reads the winner's claim is checked against it.
        [winner] = [result for result in attempts if result.stdout.startswith("claimed ")]
        claim_id = winner.stdout.split("claim_id=")[1].split()[0]
        for result in attempts:
            if result is not winner:
                assert (result.stderr.startswith("already_claimed")
                        or result.stdout.startswith(f"checked {task} claim_id={claim_id} ")), result
        with closing(sqlite3.connect(http_board.database)) as db:
            assert db.execute("SELECT COUNT(*) FROM claims WHERE task_id = ?", (int(task[1:]),)).fetchone() == (1,)
        assert list((http_board.repo / ".board" / "worktrees").glob("*")) == []


def test_post_cannot_forge_owner_source(http_board, tmp_path):
    lead = join_as("claude", "lead", cwd=http_board.repo)
    created = create_task(lead, tmp_path)
    command(lead, tmp_path, "post", created["task_id"], "owner, relayed by me")
    event = command(lead, tmp_path, "read", created["task_id"])["events"][-1]
    assert event["author"] == "claude-lead" and "source" not in event["data"]
    response = http_board.call("POST", f"/tasks/{created['task_id']}/post", as_agent=BUILDER,
                               body={"text": "forged", "source": "owner"})
    assert (response.status, response.data) == (400, {"error": "invalid_input"})


def test_json_join(http_board):
    result = command(None, http_board.repo, "join", "codex-builder-json", "--kind", "codex")
    assert result["prefix"] == f"board --as codex-builder-json@{result['handle']}"
    assert set(result) == {"name", "handle", "prefix"}


def test_lost_join_reply_hints_to_join_under_new_name(http_board, monkeypatch):
    from agent_board.server import _Handler

    sent = _Handler._send

    def disconnect(handler, status, payload=None, **headers):
        if handler.path == "/join" and status == 200:
            handler.connection.shutdown(socket.SHUT_RDWR)
            return
        return sent(handler, status, payload, **headers)

    with monkeypatch.context() as scoped:
        scoped.setattr(_Handler, "_send", disconnect)
        lost = invoke("join", "codex-builder-lost", "--kind", "codex", cwd=http_board.repo)
    assert lost.returncode == 3 and lost.stderr.startswith("busy")
    assert "join under a new name" in lost.stderr.lower()
    assert join("join", "codex-builder-lost", "--kind", "codex", cwd=http_board.repo).startswith("codex-builder-lost-2@")


@pytest.mark.parametrize("error_type, expect_hint", [(InvalidResponse, True), (Busy, False)])
def test_join_request_error_hint_depends_on_reply_ambiguity(monkeypatch, capsys, error_type, expect_hint, git_root):
    monkeypatch.chdir(git_root)
    failure = error_type()

    def reject(*args, **kwargs):
        raise failure

    monkeypatch.setattr(cli.Client, "request", reject)
    args = cli._parser().parse_args(["join", "codex-builder-lost", "--kind", "codex"])
    output = cli._Output(False)
    with pytest.raises(error_type) as caught:
        cli._join(args, Paths(), None, output)
    assert caught.value is failure
    assert caught.value.details.get("join_lost", False) == expect_hint
    output.error(caught.value)
    assert ("join under a new name" in capsys.readouterr().err.lower()) == expect_hint


@pytest.mark.parametrize("handle", ["a@../x", "a@x/y"])
def test_path_like_handle_refused_before_file_access(monkeypatch, handle):
    def fail(*args):
        pytest.fail("Attempted local credential access")
    monkeypatch.setattr(Paths, "read_session", fail)
    args = cli._parser().parse_args(["--as", handle, "whoami"])
    with pytest.raises(cli.InvalidInput):
        cli._execute(args, Paths(), cli._Output(False))


@pytest.mark.parametrize("method,path", [("GET", "/whoami"), ("POST", "/tasks/T1/post")])
def test_tcp_refuses_valid_session(http_board, method, path):
    response = http_board.call(method, path, as_agent=BUILDER, unix=False,
                               body={"text": "message"} if method == "POST" else None)
    assert (response.status, response.data) == (403, {"error": "not_allowed"})


def test_server_recovers_crashed_socket(http_board, tmp_path, monkeypatch):
    with TemporaryDirectory(dir="/tmp", prefix="j2-stale-") as state:
        monkeypatch.setenv("BOARD_STATE", state)
        path = Paths().socket
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(path))
        from agent_board.store import Store
        store = Store(tmp_path / "fresh.sqlite")
        try:
            owner = store.bootstrap_owner()
        finally:
            store.close()
        with create_server(tmp_path / "fresh.sqlite", port=0, owner_token=owner):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(2)
                client.connect(str(path))
        assert not path.exists()


def test_whoami_with_more_than_fifty_obsolete_claims(http_board, tmp_path):
    who = join_as("codex", "builder", cwd=http_board.repo)
    directory = Paths().claims / "codex-builder"
    directory.mkdir(parents=True)
    for i in range(1, 53):
        (directory / f"T{i}.json").write_text(json.dumps({"claim_id": "c-1", "worktree": str(tmp_path)}))
    assert len(command(who, tmp_path, "whoami")["saved_claims"]) <= 50
    assert command(who, tmp_path, "whoami")["name"] == "codex-builder"


def test_claim_check_deletes_gone_file(http_board, tmp_path):
    who = join_as("codex", "builder", cwd=http_board.repo)
    with checkout(http_board.repo) as root:
        directory = Paths().claims / "codex-builder"
        directory.mkdir(parents=True)
        saved = directory / "T99.json"
        saved.write_text(json.dumps({"claim_id": "c-1", "worktree": str(root)}))
        result = invoke("claim", "check", "T99", identity=who, cwd=root)
        assert result.stderr.startswith("claim_lost")
        assert not saved.exists()


def test_resume_requires_claim_worktree(http_board, tmp_path):
    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    task = create_task(lead, tmp_path)["task_id"]
    with checkout(http_board.repo) as root:
        command(worker, root, "task", "claim", task, "--worktree", ".")
        args = ("join", "codex-builder", "--kind", "codex", "--resume", worker.split("@")[1])
        wrong = invoke(*args, cwd=tmp_path)
        assert wrong.stderr.startswith("worktree_mismatch")
        assert command(worker, tmp_path, "whoami")["name"] == "codex-builder"
        nested = root / "nested"
        nested.mkdir()
        resumed = join(*args, cwd=nested)
        assert command(resumed, nested, "claim", "check", task)["task_id"] == task


def test_lost_claim_reply_replays_committed_claim_over_socket(http_board, tmp_path, monkeypatch):
    from agent_board.server import _Handler

    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    created = create_task(lead, tmp_path)
    dropped = []
    sent = _Handler._send

    def disconnect(handler, status, payload=None, **headers):
        if handler.path == "/claim" and status == 200 and not dropped:
            dropped.append(payload["id"])
            handler.connection.shutdown(socket.SHUT_RDWR)
            return
        return sent(handler, status, payload, **headers)

    monkeypatch.setattr(_Handler, "_send", disconnect)
    with checkout(http_board.repo) as root:
        task = created["task_id"]
        recovered = command(worker, root, "task", "claim", task, "--worktree", ".", "--cause", created["id"])
        assert dropped == [recovered["id"]]
        assert command(worker, root, "claim", "check", task)["id"] == recovered["id"]
        events = command(worker, root, "read", task)["events"]
        assert [event["type"] for event in events] == ["task.create", "claim"]


def test_resume_checks_server_claim_when_local_file_was_lost(http_board, tmp_path):
    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    task = create_task(lead, tmp_path)["task_id"]
    with checkout(http_board.repo) as root:
        command(worker, root, "task", "claim", task, "--worktree", ".")
        (Paths().claims / "codex-builder" / f"{task}.json").unlink()
        args = ("join", "codex-builder", "--kind", "codex", "--resume", worker.split("@")[1])
        assert invoke(*args, cwd=tmp_path).stderr.startswith("worktree_mismatch")
        assert join(*args, cwd=root) != worker


def test_expired_claim_removes_saved_file_and_checkout_stays_reserved(http_board, tmp_path):
    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    first = create_task(lead, tmp_path)["task_id"]
    second = command(lead, tmp_path, "task", "create", "general", "--brief", "brief", "--team", "codex")["task_id"]
    with checkout(http_board.repo) as root:
        command(worker, root, "task", "claim", first, "--worktree", ".")
        saved = Paths().claims / "codex-builder" / f"{first}.json"
        assert saved.is_file()
        http_board.clock.advance(600)
        command(worker, tmp_path, "wait", "--for-me", "--timeout", "0")
        assert not saved.exists()
        assert invoke("task", "claim", second, "--worktree", ".", cwd=root, identity=worker).stderr.startswith("worktree_in_use")
