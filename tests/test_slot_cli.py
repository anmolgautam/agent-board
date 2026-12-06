"""Slot commands through the authenticated Unix routes on a disposable board."""

from contextlib import closing
import json
import sqlite3
import sys

import pytest

from agent_board import cli, cli_lifecycle
from agent_board.paths import Paths
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import http_board  # noqa: F401


@pytest.fixture
def run(http_board, monkeypatch, capsys):
    def command(actor, *args):
        identity = ["--as", http_board.tokens[actor].partition(".")[0]] if actor else []
        monkeypatch.setattr(sys, "argv", ["board", *identity, "slot", *args])
        code = cli.main()
        return code, capsys.readouterr()
    return command


def test_cli_take_who_release_and_nonblocking_miss(run):
    code, output = run(BUILDER, "take", "suite", "--ttl", "15", "--json")
    assert code == 0 and json.loads(output.out)["expires_at"] == 115
    code, output = run(REVIEWER, "take", "suite", "--wait", "0", "--json")
    assert code == 1 and json.loads(output.out)["status"] == "timeout"
    code, output = run(REVIEWER, "who", "--limit", "10")
    assert code == 0 and all(text in output.out for text in ("suite", BUILDER, "held"))
    code, output = run(REVIEWER, "release", "suite")
    assert code == 3 and "not_allowed" in output.err
    assert run(BUILDER, "release", "suite")[0] == 0
    assert json.loads(run(REVIEWER, "who", "--json")[1].out)["slots"] == []


def test_cli_wait_returns_only_after_grant(run, http_board, monkeypatch):
    from agent_board import cli_slots
    assert run(BUILDER, "take", "suite")[0] == 0
    def unlock(_):
        http_board.ok("POST", "/slots/release", as_agent=BUILDER, body={"name": "suite"})
    monkeypatch.setattr(cli_slots, "sleep", unlock)
    code, output = run(REVIEWER, "take", "suite", "--wait", "10", "--json")
    assert code == 0 and json.loads(output.out)["agent"] == REVIEWER
    assert json.loads(output.out)["status"] == "held"


def test_cli_host_force_checks_terminal_then_credential(run, http_board, monkeypatch):
    assert run(BUILDER, "take", "suite")[0] == 0
    assert run(COORDINATOR, "release", "suite", "--force")[0] == 3
    Paths().save_owner_token(http_board.tokens[OWNER])
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    assert run(None, "release", "suite", "--force")[0] == 0


def test_routes_reject_spoofed_host_and_private_text(http_board, caplog):
    private = "private-request sentinel!"
    for method, path, actor, payload, error in (
        ("POST", "/slots/take", BUILDER, {"name": private}, "invalid_input"),
        ("POST", "/slots/take", BUILDER, {"name": "suite", "actor": OWNER}, "invalid_input"),
        ("POST", "/slots/take", BUILDER, {"name": "suite", "ttl": True}, "invalid_input"),
        ("POST", "/slots/release", REVIEWER, {"name": "suite", "force": True}, "invalid_input"),
        ("POST", "/slots/force-release", REVIEWER, {"name": "suite"}, "unauthorized"),
        ("GET", "/slots/who", None, None, "unauthorized"),
    ):
        reply = http_board.call(method, path, as_agent=actor, unix=True, body=payload)
        assert reply.data.get("error") == error
        assert private not in json.dumps(reply.data)
    assert private not in caplog.text
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT count(*) FROM events WHERE data LIKE ?", (f"%{private}%",)).fetchone() == (0,)


def test_short_wait_can_observe_release_before_deadline(run, http_board, monkeypatch):
    from agent_board import cli_slots
    assert run(BUILDER, "take", "suite")[0] == 0
    # Patch only the wait loop's monotonic clock. The real HTTP client keeps its own deadlines.
    tick = [cli_slots.monotonic()]
    def release_then_wait(seconds):
        http_board.ok("POST", "/slots/release", as_agent=BUILDER, body={"name": "suite"})
        tick[0] += seconds
    monkeypatch.setattr(cli_slots, "monotonic", lambda: tick[0])
    monkeypatch.setattr(cli_slots, "sleep", release_then_wait)
    code, output = run(REVIEWER, "take", "suite", "--wait", "1", "--json")
    assert code == 0 and json.loads(output.out)["status"] == "held"


def test_hostile_wait_is_refused_without_arithmetic_overflow(run):
    code, output = run(BUILDER, "take", "suite", "--wait", "9" * 400)
    assert code == 3 and "invalid_input" in output.err and "999999" not in output.err


def test_malformed_grant_cannot_report_success_or_crash(run, monkeypatch):
    from agent_board.client import Client
    monkeypatch.setattr(Client, "request", lambda *_args, **_fields: {"status": "held"})
    code, output = run(BUILDER, "take", "suite")
    assert code == 3 and "invalid_response" in output.err


def test_full_queue_reports_contention_without_admitting_another_ticket(run, http_board, monkeypatch):
    monkeypatch.setenv("BOARD_SLOT_QUEUE_LIMIT", "1")
    assert run(BUILDER, "take", "suite")[0] == 0
    queued = http_board.ok("POST", "/slots/take", as_agent=REVIEWER, body={"name": "suite"})
    assert queued["status"] == "waiting"
    code, output = run(COORDINATOR, "take", "suite", "--wait", "1")
    assert code == 3 and "slot_full" in output.err and "slot who" in output.err
    assert len(http_board.ok("GET", "/slots/who", as_agent=REVIEWER)["slots"]) == 2
