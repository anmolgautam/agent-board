"""A write that succeeded is reported as a success, even when the follow-up read fails."""

from argparse import Namespace
import json
from pathlib import Path

import pytest

from agent_board import cli, cli_claim, cli_tasks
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
        if isinstance(self.error, dict):
            return self.error
        raise self.error


def _granted(claim_id="c-2"):
    return {"id": claim_id, "task_id": "T2", "agent": "builder", "worktree": "/tmp/checkout", "lease_until": 9.0}


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    return Paths()


@pytest.mark.parametrize("failure", FAILURES)
def test_a_granted_claim_is_saved_when_no_other_claim_is_and_it_cannot_be_checked(paths, failure):
    session = cli._Session(_Board(FAILURES[failure]), paths)

    assert session.save(_granted()) is True

    assert session.saved_claim("T2").claim_id == "c-2"


@pytest.mark.parametrize("failure", [*FAILURES.values(), {}], ids=[*FAILURES, "incomplete"])
def test_a_late_result_never_replaces_another_claim_without_an_answer(paths, failure):
    cli._Session(_Live(), paths).save(_granted("c-3"))
    session = cli._Session(_Board(failure), paths)

    assert session.save(_granted("c-2")) is False

    assert session.saved_claim("T2").claim_id == "c-3"


def _unrecorded(command="board"):
    return ("The claim is yours, but its local record could not be updated. "
            f"Run {command} task claim T2 from the worktree, and once more if it reports claim_lost.")


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("failure", FAILURES)
def test_claim_succeeds_and_says_when_the_record_could_not_be_updated(capsys, monkeypatch, paths, failure, as_json):
    cli._Session(_Live(), paths).save(_granted("c-3"))
    session = cli._Session(_Board(FAILURES[failure]), paths)
    monkeypatch.setattr(cli_claim.cli_worktrees, "read_handoff", lambda *_: {"state": "ready", "builder": "builder"})
    monkeypatch.setattr(cli_claim.cli_worktrees, "acquire", lambda *_, **__: _granted())
    monkeypatch.setattr(cli_claim, "_replayed", lambda *_: None)
    args = Namespace(task="T2", new_worktree=False, worktree=".", cause=None)

    assert cli_claim.claim(args, session, cli._Output(as_json)) == 0

    printed = capsys.readouterr()
    assert "c-2" in printed.out
    if as_json:
        assert json.loads(printed.err) == {"warning": _unrecorded(), "code": "claim_unrecorded"}
    else:
        assert printed.err == f"Warning: {_unrecorded()}\n"
    assert session.saved_claim("T2").claim_id == "c-3"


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
        self.paths, self.root, self.client = paths, root, _Board(None)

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
    # The board does not answer at all here, so not even the caller's name can be read for the record.
    if as_json:
        assert json.loads(printed.out)["session"]["prefix"] == "board --as builder@new"
        assert json.loads(printed.err) == {"warning": _unrecorded("board --as builder@new"), "code": "claim_unrecorded"}
    else:
        assert printed.out.endswith("\nboard --as builder@new\n")
        assert printed.err == f"Warning: {_unrecorded('board --as builder@new')}\n"


@pytest.mark.parametrize("failure", FAILURES)
def test_reclaim_keeps_another_saved_claim_and_checks_nothing_against_it(capsys, monkeypatch, tmp_path, paths, failure):
    cli._Session(_Live(), paths).save(_granted("c-3"))
    asked = []

    class Partly(_Board):
        def __init__(self, socket, session):
            super().__init__(FAILURES[failure])

        def request(self, method, route, **fields):
            asked.append(route)
            return super().request(method, route, **fields)

    monkeypatch.setattr(cli_tasks, "Client", Partly)
    monkeypatch.chdir(tmp_path)

    cli_tasks.reclaim(_Reclaiming(paths, str(Path.cwd().resolve())), Namespace(task="T2", cause="e-1"), cli._Output(False))

    printed = capsys.readouterr()
    assert printed.err == f"Warning: {_unrecorded('board --as builder@new')}\n"
    assert cli._Session(_Live(), paths).saved_claim("T2").claim_id == "c-3"
    assert asked.count("/tasks/T2/claim/status") == 1 and "/tasks/T2/claim/check" not in asked


@pytest.mark.parametrize("failure", FAILURES)
def test_task_claim_recovery_keeps_another_saved_claim(capsys, monkeypatch, tmp_path, paths, failure):
    cli._Session(_Live(), paths).save(_granted("c-3"))
    root = str(Path.cwd().resolve())

    class Partly(_Board):
        def __init__(self, socket, session):
            super().__init__(FAILURES[failure])

    monkeypatch.setattr(cli_claim, "Client", Partly, raising=False)
    monkeypatch.setattr("agent_board.client.Client", Partly)
    monkeypatch.setattr(cli_claim, "warn_wake_ended", lambda *_: None)
    monkeypatch.setattr(cli_claim, "rebind", lambda *_: None)
    monkeypatch.setattr(cli_claim, "_recovery_root", lambda *_: root)
    args = Namespace(task="T2", cause="e-1", explicit_selector=True, worktree=None, new_worktree=False)

    assert cli_claim._reclaim(args, _Reclaiming(paths, root), cli._Output(False), {"claim_id": "c-1"}) == 3

    printed = capsys.readouterr()
    assert printed.out.startswith("reclaimed ") and "local file was not saved" in printed.err
    assert cli._Session(_Live(), paths).saved_claim("T2").claim_id == "c-3"


def test_the_named_command_puts_an_outdated_record_right(capsys, monkeypatch, tmp_path, paths):
    """The kept record is often simply old: the first claim says claim_lost and forgets it, the second restores it."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    granted = _granted() | {"worktree": str(checkout.resolve())}

    class Board(_Board):
        def request(self, method, route, **fields):
            if route == "/whoami":
                return {"name": "builder"}
            if route.endswith("/handoff"):
                return {"task_id": "T2", "state": "claimed", "builder": "builder", "claim_id": "c-2"}
            if fields["claim_id"] != "c-2":
                raise ClaimLost()
            return granted

    cli._Session(_Live(), paths).save(_granted("c-1"))
    monkeypatch.setattr(cli_claim, "_replayed", lambda *_: None)
    session = cli._Session(Board(None), paths)
    args = Namespace(task="T2", new_worktree=False, worktree=None, cause=None)

    with pytest.raises(ClaimLost):
        cli_claim.claim(args, session, cli._Output(False))
    assert cli_claim.claim(args, session, cli._Output(False)) == 0

    assert session.saved_claim("T2").claim_id == "c-2"


@pytest.mark.parametrize("failure", FAILURES)
def test_takeover_succeeds_and_keeps_another_saved_claim(capsys, monkeypatch, paths, failure):
    cli._Session(_Live(), paths).save(_granted("c-3"))

    def unanswered(self, *_, **__):
        raise FAILURES[failure]

    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.setattr(cli.cli_identity, "resolve_acting", lambda *_, **__: "builder@abc")
    monkeypatch.setattr(cli.cli_worktrees, "acquire", lambda *_, **__: _granted())
    monkeypatch.setattr(cli._Session, "identity", lambda self: {"name": "builder"})
    monkeypatch.setattr(cli._Session, "task_request", unanswered)
    monkeypatch.setattr(Paths, "read_session", lambda *_: Namespace(name="builder", handle="abc", secret="a" * 64))
    args = cli._parser().parse_args(["takeover", "T2", "--worktree", "."])

    assert cli._execute(args, paths, cli._Output(False)) == 0

    printed = capsys.readouterr()
    assert "c-2" in printed.out and printed.err == f"Warning: {_unrecorded()}\n"
    assert paths.read_claim("builder", "T2").claim_id == "c-3"
