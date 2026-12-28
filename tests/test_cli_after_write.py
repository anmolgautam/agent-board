"""A write that succeeded is reported as a success, even when the follow-up read fails."""

from argparse import Namespace
import json
from pathlib import Path

import pytest

from agent_board import cli, cli_tasks
from agent_board.client import InvalidResponse, Unreachable
from agent_board.errors import Busy, ClaimLost, NotAllowed
from agent_board.paths import Paths


FAILURES = {"disconnected": Unreachable(), "timeout": Busy(), "refused": NotAllowed(), "malformed": InvalidResponse()}
NOT_LOOKED_UP = "Could not look up the task worktree. See board handoff T2."


def _closed(action):
    data = {"merged_commit": "a" * 40}
    return {"id": "e-9", "author": "lead", "type": "task.done", "subject": "T2", "data": data, "action": action}


class _Closing:
    def __init__(self, event, follow_up):
        self.event, self.follow_up, self.calls = event, follow_up, []

    def task_request(self, method, task, action, **fields):
        self.calls.append(method)
        if method == "POST":
            return self.event
        if isinstance(self.follow_up, Exception):
            raise self.follow_up
        return self.follow_up


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("action", ["merged", "done"])
@pytest.mark.parametrize("failure", FAILURES)
def test_closing_succeeds_when_the_worktree_lookup_fails(capsys, failure, action, as_json):
    event = _closed(action)
    session = _Closing(event, FAILURES[failure])
    args = Namespace(action=action, task="T2", merge_sha="a" * 40, merged="a" * 40, cause="e-1")

    cli_tasks.merge(session, args, cli._Output(as_json))

    printed = capsys.readouterr()
    assert session.calls == ["POST", "GET"]
    assert printed.err == ""
    if as_json:
        assert json.loads(printed.out) == event
    else:
        assert printed.out == f"{cli._event(event)}\n{NOT_LOOKED_UP}\n"


@pytest.mark.parametrize("handoff", [{"worktree": "/nowhere", "repo": 5, "git_dir": []}, {"worktree": "\0"}])
def test_closing_succeeds_when_the_lookup_reply_is_unusable(capsys, handoff):
    event = _closed("done")
    args = Namespace(action="done", task="T2", merged="a" * 40, cause="e-1")

    cli_tasks.merge(_Closing(event, handoff), args, cli._Output(True))

    assert json.loads(capsys.readouterr().out) == event


class _Board:
    """Answers who the caller is; every other question fails."""

    def __init__(self, error):
        self.error = error

    def request(self, method, route, **fields):
        if route == "/whoami":
            return {"name": "builder"}
        raise self.error


def _granted(claim_id="c-2"):
    return {"id": claim_id, "task_id": "T2", "agent": "builder", "worktree": "/tmp/checkout"}


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    return Paths()


@pytest.mark.parametrize("earlier", [None, "c-1"])
@pytest.mark.parametrize("failure", FAILURES)
def test_a_granted_claim_is_saved_when_it_cannot_be_checked(paths, failure, earlier):
    session = cli._Session(_Board(FAILURES[failure]), paths)
    if earlier is not None:
        cli._Session(_Live(), paths).save(_granted(earlier))

    session.save(_granted())

    assert session.saved_claim("T2").claim_id == "c-2"


class _Live(_Board):
    def __init__(self):
        super().__init__(None)

    def request(self, method, route, **fields):
        return {"name": "builder"} if route == "/whoami" else {"worktree": "/tmp/checkout"}


def test_a_lost_claim_is_still_forgotten(paths):
    session = cli._Session(_Board(ClaimLost()), paths)

    session.save(_granted())

    assert session.saved_claim("T2") is None


class _Reclaiming:
    def __init__(self, paths, root):
        self.paths, self.root = paths, root

    def identity(self):
        return {"name": "builder", "handle": "old"}

    def task_request(self, method, task, action, **fields):
        if action == "handoff":
            return {"state": "stale", "claim_id": "c-1"}
        claim = {"id": "c-2", "task_id": "T2", "agent": "builder", "worktree": self.root, "lease_until": 9.0}
        return {"session": {"name": "builder", "handle": "new", "secret": "a" * 64}, "claim": claim}


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("failure", FAILURES)
def test_reclaim_prints_the_new_selector_when_the_claim_cannot_be_checked(capsys, monkeypatch, tmp_path, paths, failure, as_json):
    class Down:
        def __init__(self, socket, session):
            pass

        def request(self, method, route, **fields):
            raise FAILURES[failure]

    monkeypatch.setattr(cli_tasks, "Client", Down)
    monkeypatch.chdir(tmp_path)
    args = Namespace(task="T2", cause="e-1")

    cli_tasks.reclaim(_Reclaiming(paths, str(Path.cwd().resolve())), args, cli._Output(as_json))

    printed = capsys.readouterr()
    if as_json:
        assert json.loads(printed.out)["session"]["prefix"] == "board --as builder@new"
        assert json.loads(printed.err)["code"] == FAILURES[failure].code
    else:
        assert printed.out.endswith("\nboard --as builder@new\n")
        assert printed.err == (f"Warning: {FAILURES[failure].code}: The claim is yours, but it could not be checked. "
                               "Run board --as builder@new task claim T2 from the worktree.\n")
