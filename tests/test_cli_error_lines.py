"""J1 CLI error formatting through the existing command entry point."""

import errno
from io import BytesIO
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector

import pytest

from agent_board import cli, cli_lifecycle
from agent_board.client import Client
from agent_board.errors import BranchRequired, InvalidInput, NotAllowed
from agent_board.paths import Paths
from conftest import BUILDER
from helpers_server import http_board  # noqa: F401


def _reject(monkeypatch, **payload):
    def open_request(_self, request, *, timeout):
        raise HTTPError(request.full_url, 403, "test response", None, BytesIO(json.dumps(payload).encode()))

    monkeypatch.setattr(OpenerDirector, "open", open_request)


def _command(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.setattr(sys, "argv", ["board", "whoami"])


def test_client_preserves_allowed_reason_and_legacy_details(monkeypatch):
    _reject(monkeypatch, error="not_allowed", reason="not_lead", control_channel="board")
    with pytest.raises(NotAllowed) as refused:
        Client().request("GET", "/whoami")
    assert refused.value.details == {"reason": "not_lead", "control_channel": "board"}


@pytest.mark.parametrize("reason", [None, "unknown\nprivate-path", {"value": "not_lead"}, ["same_builder"]])
def test_client_ignores_unknown_or_untyped_reasons(monkeypatch, reason):
    _reject(monkeypatch, error="not_allowed", reason=reason, control_channel="board")
    with pytest.raises(NotAllowed) as refused:
        Client().request("GET", "/whoami")
    assert refused.value.details == {"control_channel": "board"}


def test_reason_cannot_cross_error_codes(monkeypatch):
    _reject(monkeypatch, error="invalid_input", reason="not_lead")
    with pytest.raises(InvalidInput) as refused:
        Client().request("GET", "/whoami")
    assert refused.value.details == {}


@pytest.mark.parametrize("extra", [{}, {"reason": "private-path\nprivate-token", "message": "private-detail"}])
def test_unknown_and_missing_wire_reason_use_original_cli_fallback(monkeypatch, tmp_path, capsys, extra):
    _command(monkeypatch, tmp_path)
    _reject(monkeypatch, error="not_allowed", **extra)
    monkeypatch.setattr(
        cli, "_execute", lambda _args, paths, _output: Client(paths.socket).request("GET", "/whoami"),
    )
    assert cli.main() == 3
    assert capsys.readouterr().err == "not_allowed Check your board identity and role.\n"


@pytest.mark.parametrize(
    "reason, message",
    [
        ("not_lead", "Only the channel lead can do this. Fix: Ask the channel lead to run the command"),
        ("same_builder", "The replacement is the current builder. Fix: Assign a different builder"),
        ("other_worktree", "That checkout overlaps the current claim. "
                           "Fix: board takeover T --from c-N --worktree <a different path>"),
        ("reviewer_kind", "The replacement builder must differ in kind from the reviewer. "
                          "Fix: Assign a builder of a different kind from the reviewer"),
    ],
)
def test_approved_reason_gets_actionable_cli_line(monkeypatch, tmp_path, capsys, reason, message):
    _command(monkeypatch, tmp_path)
    _reject(monkeypatch, error="not_allowed", reason=reason, detail="arbitrary input")
    monkeypatch.setattr(
        cli, "_execute", lambda _args, paths, _output: Client(paths.socket).request("GET", "/whoami"),
    )
    assert cli.main() == 3
    assert capsys.readouterr().err == f"not_allowed: {message}\n"


@pytest.mark.parametrize("task, claim, shown", [
    ("T17", "c-42", "T17 --from c-42"),
    ("T17\nprivate-path", "secret", "T --from c-N"),
])
def test_takeover_error_shows_only_validated_cli_ids(monkeypatch, tmp_path, capsys, task, claim, shown):
    _command(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "argv", [
        "board", "takeover", task, "--from", claim, "--worktree", "/private/worktree",
    ])
    _reject(monkeypatch, error="not_allowed", reason="other_worktree")
    monkeypatch.setattr(
        cli, "_execute", lambda _args, paths, _output: Client(paths.socket).request("POST", "/tasks/T17/takeover"),
    )
    assert cli.main() == 3
    assert capsys.readouterr().err == (
        f"not_allowed: That checkout overlaps the current claim. Fix: board takeover {shown} "
        "--worktree <a different path>\n"
    )


def test_generated_takeover_uses_the_claim_sent_by_the_client(monkeypatch, tmp_path, capsys):
    _command(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "argv", ["board", "takeover", "T17", "--new-worktree", "--cause", "e-42"])
    _reject(monkeypatch, error="not_allowed", reason="other_worktree", from_claim="c-900")
    monkeypatch.setattr(
        cli, "_execute", lambda _args, paths, _output: Client(paths.socket).request(
            "POST", "/tasks/T17/takeover", from_claim="c-42",
        ),
    )
    assert cli.main() == 3
    assert capsys.readouterr().err == (
        "not_allowed: That checkout overlaps the current claim. Fix: board takeover T17 --from c-42 "
        "--worktree <a different path>\n"
    )


@pytest.mark.parametrize("command, accepts_branch", [
    (("up",), True),
    (("repo", "attach"), True),
    (("task", "claim", "T17", "--worktree", "checkout"), False),
    (("takeover", "T17", "--worktree", "checkout"), False),
])
def test_branch_required_fix_line_names_only_shipped_commands(
    monkeypatch, tmp_path, capsys, command, accepts_branch,
):
    _command(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "argv", ["board", *command])

    def execute(_args, _paths, _output):
        raise BranchRequired()

    monkeypatch.setattr(cli, "_execute", execute)
    assert cli.main() == 3
    expected = (
        "branch_required: A working branch is required. Fix: pass --branch B (not main)."
        if accepts_branch else "branch_required Check the channel's bound working branch."
    )
    assert capsys.readouterr().err == expected + "\n"


@pytest.mark.parametrize("number, absent", [(errno.ENOENT, True), (errno.ECONNREFUSED, True), (errno.ETIMEDOUT, False)])
@pytest.mark.parametrize("wrapped", [False, True])
def test_connection_hint_distinguishes_missing_socket_from_timeout(monkeypatch, tmp_path, capsys, number, absent, wrapped):
    _command(monkeypatch, tmp_path)

    def reject(_self, _request, *, timeout):
        error = OSError(number, "fixture-connection-failure")
        raise URLError(error) if wrapped else error

    monkeypatch.setattr(OpenerDirector, "open", reject)
    monkeypatch.setattr(cli, "_execute", lambda _args, paths, _output: Client(paths.socket).request("GET", "/whoami"))
    assert cli.main() == 3
    expected = (
        "unreachable: No board is running in this state directory. Fix: ask the owner to run board up, or check BOARD_STATE."
        if absent else "unreachable Check that the board is running in this state directory."
    )
    assert capsys.readouterr().err == expected + "\n"

@pytest.mark.parametrize("branch_required", [False, True], ids=["same-builder", "branch-required"])
def test_generated_takeover_refusal_keeps_checkout_guidance(http_board, monkeypatch, capsys, branch_required):
    task, claim = http_board.start()
    http_board.clock.advance(601)
    handoff = http_board.ok("GET", f"/tasks/{task}/handoff", as_agent=BUILDER)
    assert handoff["state"] == "stale"
    events = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    cause = events[-1]["id"]
    selector = http_board.tokens[BUILDER].split(".", 1)[0]
    monkeypatch.chdir(http_board.repo)
    monkeypatch.setattr(sys, "argv", [
        "board", "--as", selector, "takeover", task, "--new-worktree", "--from", claim, "--cause", cause,
    ])
    checkout = http_board.repo / ".board" / "worktrees" / f"{task}-{BUILDER}"
    if branch_required:
        original = Client.request

        def request(client, method, path, **fields):
            if (method, path) == ("POST", f"/tasks/{task}/takeover"):
                assert checkout.is_dir()
                raise BranchRequired()
            return original(client, method, path, **fields)

        monkeypatch.setattr(Client, "request", request)

    assert cli.main() == 3
    assert checkout.is_dir()
    expected = (
        "branch_required Check the channel's bound working branch."
        if branch_required else "not_allowed: The replacement is the current builder. Fix: Assign a different builder"
    )
    assert capsys.readouterr().err == f"{expected} Inspect the checkout at {checkout} before manual cleanup.\n"


def test_owner_down_without_a_socket_uses_missing_socket_guidance(monkeypatch, tmp_path, capsys):
    _command(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "argv", ["board", "down"])
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _paths: "synthetic_owner_proof")
    monkeypatch.setattr(Paths, "pending_owner", lambda _paths: None)
    assert cli.main() == 3
    assert capsys.readouterr().err == (
        "unreachable: No board is running in this state directory. Fix: ask the owner to run board up, or check BOARD_STATE.\n"
    )
