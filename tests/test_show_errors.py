"""T136 board show and T137 errors that say what was wrong."""

import json
import sys
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import OpenerDirector

import pytest

from agent_board import cli as cli_module, cli_show, store_review
from agent_board.client import Client
from agent_board.errors import CauseReused, InvalidInput, NotFound
from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import http_board  # noqa: F401
from test_cli import cli  # noqa: F401


def _two_tasks(board):
    first = board.create()
    second = board.create()
    return first, second


# ---- T136: show -----------------------------------------------------------------------------

def test_show_event_returns_the_full_event_for_a_channel_member(board):
    task = board.create()
    body = "x" * 3000
    event = board.store.post(BUILDER, task, body)
    shown = board.store.show_event(REVIEWER, event.id)
    assert shown.id == event.id
    assert shown.task_id == task
    assert shown.author == BUILDER
    assert shown.data["text"] == body


def test_show_event_hides_events_the_caller_could_not_read(board):
    task = board.create()
    event = board.store.post(BUILDER, task, "private text")
    board.store.join("outsider", "claude", channels=["other"])
    with pytest.raises(NotFound) as hidden:
        board.store.show_event("outsider", event.id)
    with pytest.raises(NotFound) as missing:
        board.store.show_event("outsider", "e-999999")
    assert hidden.value.details == missing.value.details == {"why": "unknown_event"}


def test_show_event_rejects_a_malformed_id(board):
    with pytest.raises(InvalidInput) as refused:
        board.store.show_event(BUILDER, "T1")
    assert refused.value.details["why"] == "bad_id"


def test_show_route_returns_the_event_and_refuses_outsiders(http_board):
    task = http_board.create()["task_id"]
    event = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "hello there"})
    reply = http_board.ok("GET", f"/events/{event['id']}", as_agent=REVIEWER)
    assert reply["id"] == event["id"] and reply["data"]["text"] == "hello there"
    missing = http_board.call("GET", "/events/e-999999", as_agent=REVIEWER)
    assert (missing.status, missing.data) == (404, {"error": "not_found", "why": "unknown_event"})


def test_show_text_prints_every_field_and_the_whole_body():
    event = {
        "id": "e-7", "task_id": "T3", "type": "post", "author": "builder", "state": "building",
        "created_at": 1700000000.0, "cause": "e-5", "recipients": ["lead", "rev"],
        "data": {"text": "long " * 200 + "\nsecond line"},
    }
    text = cli_show.render(event)
    assert "e-7 post by builder" in text and "task T3" in text and "cause e-5" in text
    assert "to lead, rev" in text and text.endswith("second line")
    assert "long " * 200 in text


def test_show_command_prints_text_and_json_and_hides_from_outsiders(cli, http_board):
    task = http_board.create()["task_id"]
    body = "full body " * 80
    event = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": body})
    as_json = cli.data(REVIEWER, "show", event["id"])
    assert as_json["id"] == event["id"] and as_json["data"]["text"] == body
    text = cli.ok(REVIEWER, "show", event["id"])
    assert text.startswith(f"{event['id']} post by {BUILDER}") and text.endswith(body.strip())
    missing = cli.call(REVIEWER, "show", "e-999999")
    assert missing.returncode != 0
    assert missing.stderr.startswith("not_found: No such event, or it is not visible to you. Fix: ")


def test_cli_cause_from_another_task_names_the_problem(cli, http_board):
    first = http_board.create()["task_id"]
    second = http_board.create()["task_id"]
    event = http_board.ok("POST", f"/tasks/{first}/post", as_agent=BUILDER, body={"text": "hi"})
    refused = cli.call(BUILDER, "post", second, "reply", "--cause", event["id"])
    assert refused.returncode != 0
    assert refused.stderr.startswith("invalid_input: The cause event belongs to a different task. Fix: ")


# ---- T137: errors ---------------------------------------------------------------------------

def test_cause_from_another_task_says_so(board):
    first, second = _two_tasks(board)
    event = board.store.post(BUILDER, first, "a request")
    with pytest.raises(InvalidInput) as refused:
        board.store.post(BUILDER, second, "reply", cause=event.id)
    assert refused.value.details["why"] == "cause_other_task"


def test_cause_in_an_unreadable_channel_looks_unknown(board):
    task = board.create()
    event = board.store.post(BUILDER, task, "private")
    board.store.join("outsider", "claude", channels=["other"])
    with pytest.raises(NotFound) as refused:
        board.store._cause({"id": 9999, "channel": "other"}, "outsider", "post", event.id, {})
    assert refused.value.details["why"] == "unknown_cause"


def test_unknown_cause_and_reused_cause_have_reasons(board):
    task = board.create()
    with pytest.raises(NotFound) as unknown:
        board.store.post(BUILDER, task, "reply", cause="e-999999")
    assert unknown.value.details["why"] == "unknown_cause"
    cause = board.store.post(BUILDER, task, "request")
    board.store.post(BUILDER, task, "first answer", cause=cause.id)
    with pytest.raises(CauseReused) as reused:
        board.store.post(BUILDER, task, "different answer", cause=cause.id)
    assert reused.value.details["why"] == "cause_payload_differs"


def test_wire_carries_only_approved_why(http_board):
    first = http_board.create()["task_id"]
    second = http_board.create()["task_id"]
    event = http_board.ok("POST", f"/tasks/{first}/post", as_agent=BUILDER, body={"text": "hi"})
    reply = http_board.call("POST", f"/tasks/{second}/post", as_agent=BUILDER,
                            body={"text": "x", "cause": event["id"]})
    assert (reply.status, reply.data) == (400, {"error": "invalid_input", "why": "cause_other_task"})


def _reject(monkeypatch, status=400, **payload):
    def open_request(_self, request, *, timeout):
        raise HTTPError(request.full_url, status, "test", None, BytesIO(json.dumps(payload).encode()))

    monkeypatch.setattr(OpenerDirector, "open", open_request)


def _run(monkeypatch, tmp_path, *argv):
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.setattr(sys, "argv", ["board", *argv])
    monkeypatch.setattr(cli_module, "_execute", lambda _a, paths, _o: Client(paths.socket).request("GET", "/whoami"))


def test_cli_prints_reason_and_fix_for_an_approved_why(monkeypatch, tmp_path, capsys):
    _run(monkeypatch, tmp_path, "whoami")
    _reject(monkeypatch, error="invalid_input", why="cause_other_task")
    assert cli_module.main() != 0
    err = capsys.readouterr().err
    assert err.startswith("invalid_input: The cause event belongs to a different task.")
    assert "Fix: " in err and err.count("\n") == 1


@pytest.mark.parametrize("why", ["../../etc/passwd", "private-token\nsecret", None, ["cause_other_task"], "unknown_cause"])
def test_cli_ignores_unapproved_why(monkeypatch, tmp_path, capsys, why):
    _run(monkeypatch, tmp_path, "whoami")
    _reject(monkeypatch, error="invalid_input", why=why)
    cli_module.main()
    err = capsys.readouterr().err
    assert err == "invalid_input Check the command syntax and values.\n"


def test_client_attaches_only_approved_why(monkeypatch):
    _reject(monkeypatch, error="not_found", why="unknown_event")
    with pytest.raises(NotFound) as refused:
        Client().request("GET", "/whoami")
    assert refused.value.details == {"why": "unknown_event"}


def test_invalid_commit_refusals_use_the_reason_for_each_action(board):
    task, claim = board.start()
    commit = "a" * 40
    request = board.store.review_request(BUILDER, task, claim.id, commit)
    with pytest.raises(InvalidInput) as refused:
        store_review.accept(board.store, COORDINATOR, task, "xyz", "Read the pool post")
    assert refused.value.details["why"] == "commit_full_id_required"

    passed = board.store.verdict(REVIEWER, task, commit, "pass", "Reviewed", cause=request.id)
    attempts = [
        (lambda: board.store.record_pr(BUILDER, task, url="https://github.com/example/board/pull/1", head="xyz"), "bad_commit"),
        (lambda: board.store.mark_merged(COORDINATOR, task, merge_sha="xyz"), "commit_full_id_required"),
        (lambda: board.store.mark_done(COORDINATOR, task, merged="xyz", cause=passed.id), "commit_full_id_required"),
    ]
    for attempt, why in attempts:
        with pytest.raises(InvalidInput) as refused:
            attempt()
        assert refused.value.details["why"] == why
