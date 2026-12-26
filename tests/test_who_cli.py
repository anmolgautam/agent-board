"""Exercise board who with a simulated server reply and no socket I/O."""

import json
import sys

import pytest

from agent_board import cli
from agent_board.errors import NotAllowed
from agent_board.paths import Paths
from agent_board.store_identity import Session


@pytest.fixture
def response():
    return {
        "channel": "board", "now": 11720, "quiet_after_seconds": 660, "server_started_at": 200,
        "lead": {"holder": "observer", "generation": 3, "status": "waiting"},
        "coordinators": [{"team": "codex", "holder": "builder", "generation": 2}],
        "agents": [{
            "name": "observer", "kind": "claude", "team": "claude", "roles": ["lead", "helper"],
            "helper_of": "parent", "session": "open", "ended_at": None, "last_seen_at": 11659,
            "status": "waiting", "status_since": 11600, "waiting_since": 11600,
            "claims": [
                {"claim": f"c-{number}", "task": f"T{number}", "title": "Task title",
                 "state": "building", "lease_until": 11800} for number in range(1, 4)
            ],
            "claims_more": True, "reviews_owed": [{"task": "T27", "request_event": "e-17", "picked_up": None}],
            "unread": {"count": 2, "capped": True, "oldest_event": "e-1", "oldest_at": 9860},
            "pickup": {"source": "unknown"}, "archived": False,
        }],
        "next_before": "observer", "archived_hidden": 0,
    }


@pytest.fixture
def invoke(monkeypatch, response):
    def run(*args, error=None):
        recorded = []

        def request(client, method, path, **fields):
            recorded.append((method, path, fields))
            if error is not None:
                raise error
            return response

        monkeypatch.delenv("BOARD_AS", raising=False)
        monkeypatch.setattr(sys, "argv", ["board", "--as", "tester@0123456789ab", *args])
        monkeypatch.setattr(Paths, "read_session", lambda *_: Session("tester", "0123456789ab", "a" * 64))
        monkeypatch.setattr(cli.Client, "request", request)
        return cli.main(), recorded

    return run


def test_who_text_and_explicit_cursor(invoke, capsys):
    status, requests = invoke("who", "--channel", "board", "--before", "Reviewer")
    assert status == 0
    assert requests == [("GET", "/who", {"channel": "board", "before": "Reviewer"})]
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "channel board · lead observer (claude) gen 3: waiting 2m · server up 3h12m · 1 agent"
    assert "NAME" in lines[1] and "PICKUP" in lines[1]
    assert "claude · lead · helper of parent" in lines[2]
    assert "c-1 T1 building, c-2 T2 building, + more claims, review T27" in lines[2]
    assert "2+ (oldest 31m)" in lines[2] and lines[2].endswith("unknown")
    assert "over 11 min" in lines[3]
    assert lines[4] == "More agents. Continue with --before observer."


@pytest.mark.parametrize("args", [("--json", "who"), ("who", "--json")])
def test_who_json_keeps_the_approved_shape_and_defaults_to_server(invoke, response, capsys, args):
    status, requests = invoke(*args)
    assert status == 0 and requests == [("GET", "/who", {})]
    assert json.loads(capsys.readouterr().out) == response


def test_who_omits_unapproved_fields_from_json(invoke, response, capsys):
    response["capacity"] = "private quota"
    response["agents"][0]["handle"] = "PRIVATE_HANDLE"
    response["agents"][0]["claims"][0]["worktree"] = "PRIVATE_PATH"
    assert invoke("who", "--json")[0] == 0
    output = capsys.readouterr().out
    assert not any(value in output for value in ("capacity", "private quota", "PRIVATE_HANDLE", "PRIVATE_PATH"))


@pytest.mark.parametrize("json_flag", [(), ("--json",)])
def test_who_rejects_malformed_reply_with_typed_error(invoke, response, capsys, json_flag):
    response["agents"][0]["unread"]["count"] = True
    assert invoke("who", *json_flag)[0] == 3
    outcome = capsys.readouterr()
    assert outcome.out == ""
    line = "invalid_response Check the board server."
    if json_flag:
        assert json.loads(outcome.err) == {"error": "invalid_response", "reason": None, "message": line}
    else:
        assert outcome.err == line + "\n"


def test_who_keeps_server_refusal(invoke, capsys):
    assert invoke("who", "--channel", "other", error=NotAllowed())[0] == 3
    assert capsys.readouterr().err.startswith("not_allowed ")


def test_who_all_flag_is_sent_and_archived_rows_are_marked(invoke, response, capsys):
    response["agents"][0]["archived"] = True
    status, requests = invoke("who", "--all")
    assert status == 0 and requests == [("GET", "/who", {"all": "1"})]
    assert "archived" in capsys.readouterr().out.splitlines()[2]


def test_who_reports_hidden_archived_helpers(invoke, response, capsys):
    response["archived_hidden"] = 3
    status, requests = invoke("who")
    assert status == 0 and requests == [("GET", "/who", {})]
    assert "3 archived helpers hidden. Use --all to show them." in capsys.readouterr().out
