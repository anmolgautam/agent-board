"""Backlog creation and transitions through the board CLI and authenticated transport."""

import json
import sys

import pytest

from agent_board import cli
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board  # noqa: F401


@pytest.fixture
def run(http_board, monkeypatch, capsys):
    def command(actor, *options):
        selector = http_board.tokens[actor].partition(".")[0]
        monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "task", *options, "--json"])
        return cli.main(), capsys.readouterr()

    return command


def test_cli_can_create_promote_and_park_a_task(http_board, run, tmp_path):
    brief = tmp_path / "brief.md"
    brief.write_text("Try the new backlog state", encoding="utf-8")
    code, output = run(COORDINATOR, "create", CHANNEL, "--brief", str(brief), "--builder", BUILDER, "--backlog")
    assert code == 0, output.err
    created = json.loads(output.out)
    task, source = created["task_id"], created["id"]
    assert created["state"] == "backlog"
    assert http_board.ok("GET", "/tasks/next", as_agent=BUILDER)["tasks"] == []

    code, output = run(COORDINATOR, "promote", task, "--cause", source)
    assert code == 0, output.err
    promoted = json.loads(output.out)
    assert promoted["state"] == "ready" and promoted["cause"] == source

    code, output = run(COORDINATOR, "park", task, "--cause", promoted["id"])
    assert code == 0, output.err
    assert json.loads(output.out)["state"] == "backlog"


@pytest.mark.parametrize("invalid", ["building", "", False])
def test_create_refuses_noninitial_states(http_board, invalid):
    response = http_board.call(
        "POST", "/tasks", as_agent=COORDINATOR, body={**http_board.task_body(), "initial_state": invalid},
    )
    assert response.data["error"] == "invalid_input"


def test_state_endpoint_checks_the_lead_and_replays_the_same_cause(http_board):
    created = http_board.create()
    path = f"/tasks/{created['task_id']}/state"
    body = {"state": "backlog", "cause": created["id"]}
    denied = http_board.call("POST", path, as_agent=BUILDER, body=body)
    assert denied.data["error"] == "not_allowed"
    parked = http_board.ok("POST", path, as_agent=COORDINATOR, body=body)
    assert parked["state"] == "backlog"
    assert http_board.ok("POST", path, as_agent=COORDINATOR, body=body)["id"] == parked["id"]
    refused = http_board.call("POST", path, as_agent=COORDINATOR, body={"state": "ready"})
    assert refused.data["error"] == "invalid_input"
