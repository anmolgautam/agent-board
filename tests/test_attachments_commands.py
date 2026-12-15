"""CLI attachment grammar, request routing and event presentation."""

from pathlib import Path
import shlex
from unittest.mock import Mock, call

import pytest

from agent_board import cli, cli_show, cli_wait
from agent_board.cli_parser import parser, validate


COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(("command", "route", "fields"), [
    (["post", "T1", "Update"], "/tasks/T1/post", {"text": "Update", "claim_id": "c-1"}),
    (["ask", "T1", "reviewer", "Thoughts?"], "/tasks/T1/ask", {"text": "Thoughts?", "target": "reviewer"}),
    (["answer", "Q-1", "Looks good"], "/questions/Q-1/answer", {"text": "Looks good"}),
    (["review", "verdict", "T1", "--commit", COMMIT, "pass", "Checked"], "/tasks/T1/review/verdict",
     {"commit": COMMIT, "result": "pass", "text": "Checked"}),
])
def test_attachment_actions_keep_file_order_cause_and_claim(tmp_path, monkeypatch, command, route, fields):
    first = tmp_path / "report.md"
    second = tmp_path / "checklist.md"
    first.write_bytes(b"# Report\n")
    second.write_bytes(b"# Checklist\n")
    options = [*command, "--cause", "e-2"]
    parser_ = parser()
    args = parser_.parse_args([*options, "--attach", str(first), "--attach", str(second)])
    validate(parser_, args)
    client = Mock()
    session = cli._Session(client, Mock())
    monkeypatch.setattr(session, "claim_id", lambda task: "c-1")

    assert cli._action(args, session) is client.request_with_attachments.return_value
    client.request_with_attachments.assert_called_once_with(
        route, {**fields, "cause": "e-2"}, (("report.md", b"# Report\n"), ("checklist.md", b"# Checklist\n")),
    )
    client.request.assert_not_called()

    assert cli._action(parser_.parse_args(options), session) is client.request.return_value
    client.request.assert_called_once_with("POST", route, **fields, cause="e-2", **({"deadline": None} if command[0] != "answer" else {}))


@pytest.mark.parametrize("command", [
    ["review", "request", "T1", "--commit", COMMIT],
    ["decision", "answer", "D-1", "--relayed", "Confirmed"],
    ["read", "T1"],
])
def test_unrelated_commands_reject_attach(command):
    with pytest.raises(SystemExit) as error:
        parser().parse_args([*command, "--attach", "report.md"])
    assert error.value.code == 2


def test_attachment_get_and_owner_prune_grammar():
    parser_ = parser()
    get = parser_.parse_args(["attachment", "get", "a-1", "--out", "output"])
    validate(parser_, get)
    assert (get.command, get.action, Path(get.out)) == ("attachment", "get", Path("output"))
    assert parser_.parse_args(["attachment", "get", "a-1"]).out is None
    prune = parser_.parse_args(["attachments", "prune", "T1", "--confirm", "plan"])
    validate(parser_, prune)
    assert (prune.command, prune.action, prune.task, prune.confirm) == ("attachments", "prune", "T1", "plan")


def test_attachment_labels_preserve_event_text_and_wait_prefix():
    event = {
        "id": "e-12", "task_id": "T1", "type": "post", "author": "builder", "delivery": "info",
        "data": {"text": "Review the report\nDetails follow."},
    }
    plain = cli._event(event)
    shown = cli_show.render(event)
    assert "attachments:" not in plain and "attachments:" not in shown
    event["attachments"] = [
        {"id": "a-1", "filename": "report.md", "media_type": "text/markdown", "byte_size": 42, "availability": "available"},
        {"id": "a-2", "filename": "archive.md", "media_type": "text/markdown", "byte_size": 90, "availability": "pruned"},
    ]

    assert cli._event(event).startswith(plain)
    assert shown.split("\n\n")[-1] in cli_show.render(event)
    waited, _ = cli_wait.render({"entries": [event]})
    assert waited.startswith("e-12 info T1 builder post Review the report Details follow.")
    for rendered in (cli._event(event), cli_show.render(event), waited):
        assert "a-1 report.md (text/markdown, 42 bytes)" in rendered
        assert "a-2 archive.md (text/markdown, 90 bytes) (pruned)" in rendered


def test_prune_runs_through_owner_operation(monkeypatch, capsys):
    parser_ = parser()
    args = parser_.parse_args(["attachments", "prune", "T1"])
    client = Mock()
    client.request.return_value = {"references": ["a-1"], "logical_bytes": 42, "token": "b" * 64, "next_cursor": None}
    paths = Mock()

    def owner_operation(paths_, selected, action):
        assert paths_ is paths and selected is None
        return action(client)

    monkeypatch.setattr(cli.cli_owner, "owner_operation", owner_operation)
    assert cli._execute(args, paths, cli._Output(False)) == 0
    client.request.assert_called_once_with("POST", "/attachments/prune", task="T1", cursor=None, confirm=None)
    result = capsys.readouterr().out
    assert "a-1" in result and "42" in result and "b" * 64 in result
    assert result.splitlines()[-1] == "board attachments prune T1 --confirm " + "b" * 64
    assert "--cursor" not in result


def test_prune_refuses_an_agent_before_reading_owner_credentials():
    args = parser().parse_args(["--as", "builder@abc12345", "attachments", "prune", "T1"])
    paths = Mock()

    with pytest.raises(cli.cli_owner.OwnerTerminalOnly):
        cli._execute(args, paths, cli._Output(False))
    paths.pending_owner.assert_not_called()
    paths.owner_token.assert_not_called()


def test_prune_prints_a_cursor_that_can_be_reused_for_preview_and_confirm(monkeypatch, capsys):
    parser_ = parser()
    paths = Mock()
    client = Mock()
    token = "c" * 64
    client.request.side_effect = [
        {"references": [], "logical_bytes": 0, "token": token, "next_cursor": [31, 0]},
        {"references": ["a-2"], "logical_bytes": 17, "token": token, "next_cursor": [40, 5]},
        {"references": ["a-2"], "logical_bytes": 17, "token": token, "next_cursor": [40, 5]},
    ]
    monkeypatch.setattr(cli.cli_owner, "owner_operation", lambda _paths, _selected, action: action(client))

    def prune(*args):
        options = parser_.parse_args(args)
        assert cli._execute(options, paths, cli._Output(False)) == 0
        return capsys.readouterr().out

    first = prune("attachments", "prune", "T1")
    assert first.startswith("Preview: 0 attachments")
    continuation = first.splitlines()[-1]
    assert continuation == "board attachments prune T1 --cursor 31:0"
    next_page = shlex.split(continuation)[1:]
    later_preview = prune(*next_page).splitlines()
    assert later_preview[-1] == "board attachments prune T1 --cursor 40:5"
    confirmation = later_preview[-2]
    assert confirmation == f"board attachments prune T1 --cursor 31:0 --confirm {token}"
    confirmed = prune(*shlex.split(confirmation)[1:])
    assert confirmed.startswith("Pruned: 1 attachment,")
    assert confirmed.splitlines()[-1] == "board attachments prune T1 --cursor 40:5"
    assert "--confirm" not in confirmed
    assert client.request.call_args_list == [
        call("POST", "/attachments/prune", task="T1", cursor=None, confirm=None),
        call("POST", "/attachments/prune", task="T1", cursor=[31, 0], confirm=None),
        call("POST", "/attachments/prune", task="T1", cursor=[31, 0], confirm=token),
    ]


@pytest.mark.parametrize("cursor", ["42", "42.5:1", "42:6", f"{2**63}:0"])
def test_prune_rejects_invalid_cursor_coordinates(cursor):
    with pytest.raises(SystemExit) as error:
        parser().parse_args(["attachments", "prune", "T1", "--cursor", cursor])
    assert error.value.code == 2


@pytest.mark.parametrize(("media_type", "size"), [
    ("text/" + "plain" * 40, 42), ("text/unknown", 42), ("text/markdown", True), ("text/markdown", 10_000_001),
])
def test_attachment_labels_omit_malformed_type_or_size(media_type, size):
    event = {"attachments": [{"id": "a-1", "filename": "report.md", "media_type": media_type, "byte_size": size}]}
    assert cli_show.attachment_labels(event) == ["a-1 report.md"]


def test_prune_command_quotes_task_as_one_shell_argument():
    task = "task draft"
    result = {"references": [], "logical_bytes": 0, "token": "d" * 64, "next_cursor": [48, 3]}
    text = cli_show.prune_plan(result, task=task, confirmed=False)
    confirmation, continuation = text.splitlines()[-2:]
    assert shlex.split(confirmation) == ["board", "attachments", "prune", task, "--confirm", "d" * 64]
    assert shlex.split(continuation) == ["board", "attachments", "prune", task, "--cursor", "48:3"]
