"""Task B CLI messages through the normal command and authenticated wire."""

import json
import sys

import pytest

from agent_board import cli, cli_lifecycle, reachability
from agent_board.client import Client, InvalidResponse
from agent_board.paths import Paths
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, REPLACEMENT
from helpers_server import CHANNEL, http_board


def _run(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["board", *args])
    status = cli.main()
    captured = capsys.readouterr()
    err = captured.err
    for kind in ("claude", "codex"):  # Every join ends with this; test_join_reachability.py checks it.
        err = err.replace(reachability.note(kind, ""), "")
    return status, captured.out.strip(), err.strip()


def _selector(board, agent):
    return board.tokens[agent].partition(".")[0]


def test_create_reports_same_kind_reviewer_on_wire(http_board):
    body = dict(http_board.task_body(), reviewer=REPLACEMENT)
    reply = http_board.call("POST", "/tasks", as_agent=COORDINATOR, body=body)
    assert (reply.status, reply.data) == (403, {"error": "not_allowed", "reason": "reviewer_kind"})


def test_create_explains_how_to_choose_reviewer(http_board, tmp_path, monkeypatch, capsys):
    brief = tmp_path / "brief.md"
    brief.write_text("Synthetic task brief", encoding="utf-8")
    status, out, err = _run(
        monkeypatch, capsys, "--as", _selector(http_board, COORDINATOR),
        "task", "create", CHANNEL, "--team", "claude", "--brief", str(brief),
        "--builder", BUILDER, "--reviewer", REPLACEMENT,
    )
    assert (status, out) == (3, "")
    assert "same kind" in err and "Choose a reviewer" in err
    assert "Synthetic task brief" not in err and str(brief) not in err


@pytest.mark.parametrize("command", ["open", "up"])
def test_owner_only_hint_names_real_terminal_and_down(monkeypatch, capsys, command):
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    status, out, err = _run(monkeypatch, capsys, command)
    assert (status, out) == (3, "")
    assert err.startswith("owner_terminal_only")
    assert f"board {command}" in err and "board down" in err and "real terminal app" in err


@pytest.mark.parametrize("host_marker", [None, "CODEX_THREAD_ID"])
def test_whoami_recovers_existing_identity(monkeypatch, capsys, host_marker):
    if host_marker is not None:
        monkeypatch.setenv(host_marker, "synthetic-window")
    status, out, err = _run(monkeypatch, capsys, "whoami")
    assert (status, out) == (3, "")
    assert err.startswith("explicit_identity:" if host_marker else "no_window:")
    assert "board join NAME --resume HANDLE --kind KIND" in err
    assert "person who launched you" in err
    assert "board --as NAME@HANDLE <command>" in err


def test_unknown_join_team_names_who_command(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    status, out, err = _run(monkeypatch, capsys, "join", "--kind", "codex", "--team", "absent")
    assert (status, out) == (3, "")
    assert err.startswith("no_team") and "board who --channel CHANNEL" in err


def test_missing_team_on_task_move_names_who_command(http_board, monkeypatch, capsys):
    event = http_board.create()
    status, out, err = _run(
        monkeypatch, capsys, "--as", _selector(http_board, COORDINATOR),
        "task", "move", event["task_id"], "--team", "absent", "--cause", event["id"],
    )
    assert (status, out) == (3, "")
    assert err.startswith("no_team") and "board who --channel CHANNEL" in err


def test_wrong_team_names_who_command(http_board, monkeypatch, capsys):
    status, out, err = _run(
        monkeypatch, capsys, "--as", _selector(http_board, BUILDER), "team", "take", CHANNEL, "codex",
    )
    assert (status, out) == (3, "")
    assert err.startswith("not_in_team") and "board who --channel CHANNEL" in err


@pytest.mark.parametrize("extra, warns", [
    ([], True),
    (["--focus", "tests"], False),
    (["--role", "reviewer"], False),
    (["--channel", "separate"], False),
])
def test_join_warns_only_for_same_base_in_channel(http_board, monkeypatch, capsys, extra, warns):
    monkeypatch.chdir(http_board.repo)
    args = ("join", "--kind", "codex")
    status, first, err = _run(monkeypatch, capsys, *args)
    assert status == 0 and first.startswith("board --as codex-builder@") and not err
    status, receipt, err = _run(monkeypatch, capsys, "--json", *args, *extra)
    assert status == 0
    result = json.loads(receipt)
    assert set(result) == {"name", "handle", "prefix"}
    assert result["prefix"] != first
    if warns:
        warning = json.loads(err)
        assert warning["code"] == "join_same_role_kind"
        assert "board who" in warning["warning"] and "board join NAME --resume HANDLE --kind KIND" in warning["warning"]
        assert result["handle"] not in err
    else:
        assert not err


def test_join_warns_once_for_numbered_twin_with_same_focus(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    args = ("join", "--kind", "claude", "--focus")
    status, out, err = _run(monkeypatch, capsys, *args, "docs")
    assert status == 0 and out.startswith("board --as claude-builder-docs@") and not err
    status, out, err = _run(monkeypatch, capsys, *args, "auth")
    assert status == 0 and out.startswith("board --as claude-builder-auth@") and not err
    status, out, err = _run(monkeypatch, capsys, *args, "docs")
    assert status == 0 and out.startswith("board --as claude-builder-docs-2@")
    assert len(err.splitlines()) == 1 and "same base name" in err


def test_join_numbered_twin_needs_base_in_current_channel(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    args = ("join", "--kind", "claude", "--focus")
    assert _run(monkeypatch, capsys, *args, "docs")[0] == 0
    assert _run(monkeypatch, capsys, *args, "auth", "--channel", "separate")[0] == 0
    status, out, err = _run(monkeypatch, capsys, *args, "docs", "--channel", "separate")
    assert status == 0 and out.startswith("board --as claude-builder-docs-2@") and not err


@pytest.mark.parametrize("role, spawned", [("builder", True), ("helper", True), ("helper", False)])
def test_join_numbered_helper_never_warns(http_board, monkeypatch, capsys, role, spawned):
    monkeypatch.chdir(http_board.repo)
    mode = ("--as", _selector(http_board, BUILDER), "join", "--helper") if spawned else ("join",)
    args = (*mode, "--kind", "claude", "--role", role, "--focus", "docs")
    assert _run(monkeypatch, capsys, *args)[0] == 0
    status, out, err = _run(monkeypatch, capsys, *args)
    assert status == 0 and out.startswith(f"board --as claude-{role}-docs-2@") and not err


def test_join_does_not_warn_when_base_registration_is_a_helper(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    args = ("--kind", "claude", "--role", "builder", "--focus", "docs", "--channel", CHANNEL)
    assert _run(monkeypatch, capsys, "--as", _selector(http_board, BUILDER), "join", "--helper", *args)[0] == 0
    status, out, err = _run(monkeypatch, capsys, "join", *args)
    assert status == 0 and out.startswith("board --as claude-builder-docs-2@") and not err


def test_join_skips_warning_for_different_kind_and_resume(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    assert _run(monkeypatch, capsys, "join", "--kind", "claude")[2] == ""
    status, out, err = _run(monkeypatch, capsys, "join", "--kind", "codex")
    assert status == 0 and not err
    name, handle = out.removeprefix("board --as ").split("@")
    assert _run(monkeypatch, capsys, "join", "--kind", "codex")[0] == 0
    status, out, err = _run(monkeypatch, capsys, "join", name, "--kind", "codex", "--resume", handle)
    assert status == 0 and out.startswith(f"board --as {name}@") and not err


@pytest.mark.parametrize("later_agents, warns", [
    (["opencode-builder"], True),
    (["opencode-builder", "opencode-reviewer"], False),
])
def test_join_twin_lookup_stops_after_three_who_pages(http_board, monkeypatch, capsys, later_agents, warns):
    monkeypatch.chdir(http_board.repo)
    args = ("join", "--kind", "codex", "--focus", "ui")
    assert _run(monkeypatch, capsys, *args)[0] == 0
    for name in later_agents:
        with monkeypatch.context() as chat:
            chat.setenv("OPENCODE_SESSION_ID", "ses_firstchat00000Aab12")
            assert _run(monkeypatch, capsys, "join", name, "--kind", "opencode")[0] == 0

    who = Store.who
    cursors = []

    def one_agent_per_page(store, actor, channel, *, before, **kwargs):
        cursors.append(before)
        return who(store, actor, channel, before=before, limit=1, **kwargs)

    monkeypatch.setattr(Store, "who", one_agent_per_page)
    status, out, err = _run(monkeypatch, capsys, *args)
    assert status == 0 and out.startswith("board --as codex-builder-ui-2@")
    assert cursors == [None, *sorted(later_agents, reverse=True), "codex-builder-ui-2"][:3]
    assert len(err.splitlines()) == int(warns)


def test_join_preserves_receipt_if_who_fails(http_board, monkeypatch, capsys):
    monkeypatch.chdir(http_board.repo)
    args = ("join", "--kind", "codex", "--focus", "docs")
    assert _run(monkeypatch, capsys, *args)[0] == 0
    request = Client.request
    checks = []

    def unavailable(client, method, path, **fields):
        if (method, path) == ("GET", "/who"):
            checks.append(path)
            raise InvalidResponse("synthetic private response")
        return request(client, method, path, **fields)

    monkeypatch.setattr(Client, "request", unavailable)
    status, out, err = _run(monkeypatch, capsys, *args)
    assert status == 0 and out.startswith("board --as codex-builder-docs-2@") and not err
    assert checks == ["/who"]
    assert Paths().read_session(out.removeprefix("board --as ")).name == "codex-builder-docs-2"
