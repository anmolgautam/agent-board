"""Public task move command, wire snapshot and destination acquisition."""

from contextlib import closing

import pytest

from agent_board import cli_tasks, store_repo
from agent_board.client import InvalidResponse
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, init_committed_git
from helpers_server import CHANNEL, http_board
from test_cli import cli

TEAM = "next"
TARGET = "codex-builder-next"


@pytest.fixture
def destination(cli, http_board):
    cli.ok(COORDINATOR, "team", "create", CHANNEL, TEAM)
    output = cli.ok(None, "join", TARGET, "--kind", "codex", "--team", TEAM, "--channel", CHANNEL, cwd=http_board.repo)
    return {"BOARD_AS": output.removeprefix("board --as ")}


def args(task, cause):
    return ("task", "move", task, "--team", TEAM, "--cause", cause)


def test_cli_move_wait_pickup_and_replay(cli, http_board, destination):
    created = http_board.create()
    task = created["task_id"]
    command = (*args(task, created["id"]), "--builder", TARGET, "--reviewer", OBSERVER)
    moved = cli.data(COORDINATOR, *command)
    assert moved["type"] == "task.move" and moved["data"]["reviewer"] == OBSERVER
    assert cli.data(None, "wait", "--for-me", "--task", task, "--type", "task.move", "--timeout", "0", extra=destination) == {"entries": [moved]}
    assert "assignment" in cli.ok(None, "pickup", moved["id"], extra=destination)
    assert cli.data(COORDINATOR, *command) == moved
    assert "claude -> next" in cli.ok(COORDINATOR, *command)
    assert cli.data(COORDINATOR, "handoff", task)["last_move"] == {"id": moved["id"], "data": moved["data"]}
    assert f"{moved['id']} claude -> next" in cli.ok(COORDINATOR, "handoff", task)


def test_cli_move_stale_generates_worktree_at_continuation(cli, http_board, destination):
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", str(cli.worktree))
    init_committed_git(cli.worktree)
    sha = store_repo.head(cli.worktree)
    http_board.clock.advance(600)
    moved = cli.data(COORDINATOR, *args(task, created["id"]))
    assert sha in cli.ok(COORDINATOR, "handoff", task)
    # Bind the fixture's working branch for generated claims.
    repo = store_repo.Repository.inspect(http_board.repo)
    with closing(Store(http_board.database, clock=http_board.clock)) as s:
        s._db.execute("UPDATE channels SET branch=? WHERE channel=?", (repo.branch, CHANNEL))
    claim = cli.data(None, "task", "claim", task, "--new-worktree", "--cause", moved["id"], extra=destination)
    assert store_repo.head(claim["worktree"]) == sha
    assert cli.data(None, "task", "claim", task, "--new-worktree", "--cause", moved["id"], extra=destination)["id"] == claim["id"]


def test_wire_rejects_old_snapshot_and_missing_cause(http_board):
    http_board.ok("POST", "/team/create", as_agent=COORDINATOR, body={"team": TEAM, "channel": CHANNEL})
    item = http_board.create()
    path = f"/tasks/{item['task_id']}/move"
    body = {"team": TEAM, "expected_state": "ready", "expected_team": "claude"}
    for request in (body, {"team": TEAM, "cause": item["id"]}):
        assert http_board.call("POST", path, as_agent=COORDINATOR, body=request).status == 400
    body["cause"] = item["id"]
    for key, value in (("expected_state", "stale"), ("expected_team", "other"), ("expected_claim", "c-1"), ("expected_move", "e-1")):
        result = http_board.call("POST", path, as_agent=COORDINATOR, body={**body, key: value})
        assert result.data == {"error": "claim_changed"}
    http_board.ok("POST", f"/tasks/{item['task_id']}/post", as_agent=BUILDER, body={"text": "unrelated"})
    result = http_board.ok("POST", path, as_agent=COORDINATOR, body=body)
    assert result["type"] == "task.move"


def test_move_help_and_actionable_refusals(cli, http_board, destination):
    item = http_board.create()
    task = item["task_id"]
    command = args(task, item["id"])
    assert "--team" in cli.ok(COORDINATOR, "task", "move", "--help")
    assert cli.call(COORDINATOR, *command[:-2]).returncode == 2
    assert cli.call(COORDINATOR, "task", "move", task, "--cause", item["id"]).returncode == 2
    rejected = cli.call(BUILDER, *command)
    assert rejected.returncode == 3 and "channel lead" in rejected.stderr
    cli.ok(BUILDER, "task", "claim", task, "--worktree", str(cli.worktree))
    live = cli.call(COORDINATOR, *command)
    assert live.returncode == 3 and "stale" in live.stderr


@pytest.mark.parametrize("change", [{"task_id": "T3"}, {"last_move": {}}, {"claim_id": 1}, {"state": None}])
def test_cli_rejects_incomplete_snapshot(change):
    from argparse import Namespace

    class Session:
        def task_request(self, method, task, action):
            assert (method, task, action) == ("GET", "T2", "handoff")
            return {"task_id": "T2", "state": "ready", "team": "old", "claim_id": None, "last_move": None} | change

    with pytest.raises(InvalidResponse):
        cli_tasks.move(Session(), Namespace(task="T2", cause="e-2", team=TEAM, builder=None, reviewer=None))


def test_claim_hint_after_move():
    from argparse import Namespace

    from agent_board.cli_errors import fix_line
    from agent_board.errors import NotAllowed

    hint = fix_line(NotAllowed(reason="other_worktree"), Namespace(command="task", action="claim"))
    assert "continuation" in hint
