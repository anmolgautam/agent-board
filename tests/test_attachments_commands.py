"""CLI attachment grammar, request routing and event presentation."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_board import cli, cli_show, cli_wait
from agent_board.cli_parser import parser, validate


@pytest.mark.parametrize(("command", "route", "fields"), [
    (["post", "T1", "Update"], "/tasks/T1/post", {"text": "Update", "claim_id": "c-1"}),
    (["ask", "T1", "reviewer", "Thoughts?"], "/tasks/T1/ask", {"text": "Thoughts?", "target": "reviewer"}),
    (["answer", "Q-1", "Looks good"], "/questions/Q-1/answer", {"text": "Looks good"}),
    (["review", "verdict", "T1", "--commit", "0123456", "pass", "Checked"], "/tasks/T1/review/verdict",
     {"commit": "0123456", "result": "pass", "text": "Checked"}),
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
    ["review", "request", "T1", "--commit", "0123456"],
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
        {"id": "a-1", "filename": "report.md", "availability": "available"},
        {"id": "a-2", "filename": "archive.md", "availability": "pruned"},
    ]

    assert cli._event(event).startswith(plain)
    assert shown.split("\n\n")[-1] in cli_show.render(event)
    waited, _ = cli_wait.render({"entries": [event]})
    assert waited.startswith("e-12 info T1 builder post Review the report Details follow.")
    for rendered in (cli._event(event), cli_show.render(event), waited):
        assert "a-1 report.md" in rendered
        assert "a-2 archive.md (pruned)" in rendered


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
    client.request.assert_called_once_with("POST", "/attachments/prune", task="T1", confirm=None)
    result = capsys.readouterr().out
    assert "a-1" in result and "42" in result and "b" * 64 in result


def test_prune_refuses_an_agent_before_reading_owner_credentials():
    args = parser().parse_args(["--as", "builder@abc12345", "attachments", "prune", "T1"])
    paths = Mock()

    with pytest.raises(cli.cli_owner.OwnerTerminalOnly):
        cli._execute(args, paths, cli._Output(False))
    paths.pending_owner.assert_not_called()
    paths.owner_token.assert_not_called()
