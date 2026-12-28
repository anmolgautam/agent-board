"""Recovery through the normal builder CLI on a disposable board."""
import json

import pytest

from conftest import BUILDER, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import cli  # noqa: F401
from test_wake_join_claude import _reviewer_task, _seed, board  # noqa: F401
from waits import MUST_HAPPEN


def test_reclaim_cli_keeps_dirty_work_and_returns_usable_selector(cli, http_board):
    task = http_board.create()["task_id"]
    old = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    draft = cli.worktree / "draft.txt"
    draft.write_text("work in progress")
    http_board.clock.advance(601)
    result = cli.data(BUILDER, "task", "reclaim", task)
    assert result["claim"]["id"] != old["id"]
    assert "secret" not in result["session"]
    assert result["session"]["name"] == BUILDER
    selector = f"{BUILDER}@{result['session']['handle']}"
    live = cli.data(None, "--as", selector, "claim", "check", task)
    assert live["id"] == result["claim"]["id"]
    assert draft.read_text() == "work in progress"


@pytest.mark.parametrize("as_json", [False, True])
def test_task_reclaim_warns_that_it_ended_this_terminals_wake(board, cli, as_json):  # noqa: F811
    task = _reviewer_task(board.http)
    cli.data(REVIEWER, "task", "claim", task, "--worktree", ".")
    board.http.clock.advance(601)
    _seed(board)
    result = cli.call(REVIEWER, *(["--json"] if as_json else []), "task", "reclaim", task)
    assert result.returncode == 0, result.stderr
    prefix = json.loads(result.stdout)["session"]["prefix"] if as_json else result.stdout.splitlines()[1]
    text = (f"Wake has ended for this terminal. To restore it, run {prefix} wake channel-setup, "
            "launch Claude with the new line, and get the lead's approval for its enable command.")
    if as_json:
        assert json.loads(result.stderr) == {"warning": text, "code": "wake_ended"}
    else:
        assert result.stderr == f"Warning: {text}\n"


@pytest.mark.parametrize("state", [None, "off"])
def test_task_reclaim_without_a_live_claude_binding_prints_no_warning(board, cli, state):  # noqa: F811
    task = _reviewer_task(board.http)
    cli.data(REVIEWER, "task", "claim", task, "--worktree", ".")
    board.http.clock.advance(601)
    if state is not None:
        _seed(board, state=state)
    result = cli.call(REVIEWER, "task", "reclaim", task)
    assert (result.returncode, result.stderr) == (0, "")


def test_reclaim_cli_refuses_live_claim_without_replacing_it(cli, http_board):
    task = http_board.create()["task_id"]
    old = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    reply = cli.call(BUILDER, "task", "reclaim", task)
    assert reply.returncode != 0 and reply.stderr.startswith("claim_changed")
    assert cli.data(BUILDER, "claim", "check", task)["id"] == old["id"]


@pytest.mark.parametrize("body", [{}, {"from_claim": "c-1"}, {"worktree": "."},
                                  {"from_claim": "c-1", "worktree": ".", "extra": True}])
def test_reclaim_wire_refuses_missing_and_unknown_fields(http_board, body):
    task, _ = http_board.start()
    reply = http_board.call("POST", f"/tasks/{task}/reclaim", as_agent=BUILDER, body=body)
    assert (reply.status, reply.data) == (400, {"error": "invalid_input"})


def test_reclaim_is_not_retried_on_lost_reply_even_with_cause(monkeypatch):
    from agent_board.client import Client
    from agent_board.errors import Busy
    from agent_board.cli_errors import fix_line

    calls = []

    def reset(self, request, **kwargs):
        calls.append(request.selector)
        raise ConnectionResetError()

    monkeypatch.setattr(Client, "_send", reset)
    with pytest.raises(Busy) as error:
        Client().request("POST", "/tasks/T1/reclaim", cause="e-3", from_claim="c-1", worktree=".")
    assert len(calls) == 1
    assert "board join NAME --resume" in fix_line(error.value, None)


@pytest.mark.parametrize("reason", ["reclaim_limit", "stale_too_old", "holds_claim"])
def test_reclaim_refusals_give_current_guidance(reason):
    from agent_board.cli_errors import fix_line
    from agent_board.errors import NotAllowed

    hint = fix_line(NotAllowed(reason=reason), None)
    assert hint and "Fix:" in hint


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("save_fails", [False, True])
def test_reclaim_receipt_exposes_only_public_fields(tmp_path, monkeypatch, capsys, caplog, as_json, save_fails):
    import argparse
    from unittest.mock import Mock
    from agent_board import cli as command, cli_tasks
    from agent_board.paths import LocalFiles

    monkeypatch.chdir(tmp_path)
    sentinel = "synthetic-private-marker"
    actor = "builder"
    session = Mock()
    session.identity.return_value = {"name": actor}
    claim = dict(id="c-2", agent=actor, task_id="T1", worktree=str(tmp_path.resolve()), lease_until=600)
    session.task_request.side_effect = [
        {"state": "stale", "claim_id": "c-1"},
        {"claim": {**claim, "unexpected": sentinel},
         "session": {"name": actor, "handle": "abc123", "secret": sentinel}},
    ]
    if save_fails:
        session.paths.save_session.side_effect = LocalFiles()
    monkeypatch.setattr(command, "_Session", Mock())
    output = command._Output(as_json)
    args = argparse.Namespace(task="T1", cause=None)
    if save_fails:
        with pytest.raises(LocalFiles) as error:
            cli_tasks.reclaim(session, args, output)
        output.error(error.value)
    else:
        cli_tasks.reclaim(session, args, output)
    captured = capsys.readouterr()
    assert sentinel not in captured.out + captured.err + caplog.text
    if not save_fails:
        assert "builder@abc123" in captured.out and "unexpected" not in captured.out


def test_reclaim_event_reaches_reviewer_without_private_fields(http_board):
    from conftest import REVIEWER
    task, claim = http_board.start()
    http_board.clock.advance(601)
    body = {"from_claim": claim, "worktree": http_board.claim_body(task)["worktree"]}
    result = http_board.ok("POST", f"/tasks/{task}/reclaim", as_agent=BUILDER, body=body)
    events = http_board.ok("GET", "/wait?type=claim.reclaimed&timeout=0", as_agent=REVIEWER)["entries"]
    assert len(events) == 1
    event = events[0]
    assert event["data"]["reclaimed_from"] == claim
    assert event["data"]["claim_id"] == result["claim"]["id"]
    assert {"session", "secret", "proof", "handle"}.isdisjoint(event["data"])
    handoff = http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=REVIEWER)
    assert handoff["reclaimed_from"] == claim and handoff["previous_claim"] is None


def test_original_cli_window_reports_replacement_after_recovery(cli, http_board):
    import sys
    task = http_board.create()["task_id"]
    cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    http_board.clock.advance(601)
    cli.data(BUILDER, "task", "reclaim", task)
    marker = cli.worktree / "child-started"
    for args in (
        ("renew", task),
        ("post", task, "ordinary update"),
        ("review", "request", task, "--commit", "abc1234"),
        ("run", task, "--", sys.executable, "-c", "open('child-started','w').close()"),
    ):
        response = cli.call(BUILDER, *args)
        assert response.returncode != 0 and response.stderr.startswith("session_replaced")
    assert not marker.exists()


def _recover_body(board):
    handle = board.tokens[BUILDER].partition(".")[0].partition("@")[2]
    return {"name": BUILDER, "kind": "codex", "resume": handle, "cwd": str(board.repo), "recover": True}


def test_join_recovery_rotates_only_after_the_quiet_window(http_board, capsys):
    from agent_board import cli
    from agent_board.client import Client
    from agent_board.errors import IdentityConflict
    from agent_board.paths import Paths

    body = _recover_body(http_board)
    active = http_board.call("POST", "/join", as_agent=BUILDER, body=body)
    assert (active.status, active.data) == (409, {"error": "identity_conflict", "reason": "active_elsewhere"})
    paths = Paths()
    session = paths.read_session(f"{BUILDER}@{body['resume']}")
    with pytest.raises(IdentityConflict) as conflict:
        Client(paths.socket, session).request("POST", "/join", **body)
    cli._Output(False).error(conflict.value)
    assert "Ask the person who launched you for your selector." in capsys.readouterr().err
    http_board.clock.advance(151)
    replacement = http_board.ok("POST", "/join", as_agent=BUILDER, body=body)
    assert replacement["name"] == BUILDER and replacement["handle"] != body["resume"]
    assert http_board.call("GET", "/whoami", as_agent=BUILDER).data["error"] == "session_replaced"


def test_open_wait_remains_active_after_durable_seen_time_ages(http_board, monkeypatch):
    from threading import Event
    from agent_board.server import BoardService
    from conftest import COORDINATOR

    task = http_board.create()["task_id"]
    http_board.drain(BUILDER)
    registered = Event()
    original = BoardService.record_seen

    def signal(board, observation):
        original(board, observation)
        if observation.name == BUILDER:
            registered.set()

    monkeypatch.setattr(BoardService, "record_seen", signal)
    pending = http_board.background_wait(BUILDER, timeout=10)
    try:
        assert registered.wait(MUST_HAPPEN)
        http_board.clock.advance(200)
        body = _recover_body(http_board)
        reply = http_board.call("POST", "/join", as_agent=BUILDER, body=body)
        assert (reply.status, reply.data) == (409, {"error": "identity_conflict", "reason": "active_elsewhere"})
    finally:
        http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": f"@{BUILDER} finish"})
        assert isinstance(pending.get(timeout=MUST_HAPPEN), dict)
