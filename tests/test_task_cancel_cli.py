"""Cancel through cli.main and a disposable board."""
import json
import sys

import pytest

from agent_board import cli
from conftest import BUILDER, COORDINATOR
from helpers_server import http_board  # noqa: F401


@pytest.fixture
def command(http_board, monkeypatch, capsys):
    task = http_board.create()["task_id"]
    monkeypatch.delenv("BOARD_AS", raising=False)

    def run(actor, *options):
        selector = http_board.tokens[actor].partition(".")[0]
        monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "task", "cancel", task, *options])
        code = cli.main()
        return code, capsys.readouterr()

    return task, run


def test_lead_cancels_and_can_read_the_recorded_reason(command):
    task, run = command
    code, output = run(COORDINATOR, "--reason", "Superseded by T17")
    assert code == 0
    assert "task.cancel" in output.out and "Superseded by T17" in output.out
    code, replay = run(COORDINATOR, "--reason", "Superseded by T17", "--json")
    assert code == 0
    event = json.loads(replay.out)
    assert event["task_id"] == task and event["state"] == "cancelled"
    assert event["id"] in output.out


def test_builder_cannot_cancel(command, http_board):
    task, run = command
    code, output = run(BUILDER, "--reason", "obsolete")
    assert code == 3 and "not_allowed" in output.err
    assert "channel lead" in output.err and "team coordinator" in output.err
    assert http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=BUILDER)["state"] == "ready"


def test_reason_is_required_before_dispatch(command, http_board, capsys):
    task, run = command
    with pytest.raises(SystemExit) as error:
        run(COORDINATOR)
    assert error.value.code == 2 and "--reason" in capsys.readouterr().err
    assert http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=COORDINATOR)["state"] == "ready"
