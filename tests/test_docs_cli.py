from test_cli import cli
from helpers_server import http_board
from conftest import BUILDER
from agent_board.errors import BoardError
import sys
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import agent_board
from agent_board.api import dispatch
from agent_board.cli_parser import parser, validate
from agent_board.errors import TooLarge


@dataclass
class Row:
    doc_id: str = "DOC-1"


@pytest.mark.parametrize(
    ("command", "action", "pos", "kw"),
    [
        (
            "create --board board --title name --file file.md --reason why --space design --cause Q-1",
            "create",
            ("board", "name", "# α\r\n", "why"),
            dict(space="design", cause="Q-1"),
        ),
        ("update DOC-1 --file file.md --base 1 --reason why", "update", ("DOC-1", "# α\r\n", 1, "why"), {}),
        ("read DOC-1 --version 1", "read", ("DOC-1",), dict(version=1)),
        ("diff DOC-1 --from 1 --to 2", "diff", ("DOC-1", 1, 2), {}),
        ("versions DOC-1 --before 3", "versions", ("DOC-1",), dict(before=3)),
        ("restore DOC-1 --version 1 --base 2", "restore", ("DOC-1", 1, 2), {}),
        ("list --board board --status draft", "list_docs", (), dict(board="board", status="draft")),
        ("comments DOC-1 --parent C-1 --after C-2", "comments", ("DOC-1",), dict(parent="C-1", after="C-2")),
        ("comment DOC-1 --text <β> --at p1 --reply C-1", "comment", ("DOC-1", "<β>"), dict(at="p1", reply="C-1")),
        ("resolve C-1", "resolve", ("C-1",), {}),
        ("review request DOC-1 --version 2 --reviewer someone", "request_review", ("DOC-1", 2, "someone"), {}),
        ("review verdict DOC-1 --version 2 findings explain", "verdict", ("DOC-1", 2, "findings", "explain"), {}),
    ],
)
def test_cli_to_store(tmp_path, monkeypatch, command, action, pos, kw):
    p = parser()
    args = p.parse_args(["doc", *command.split()])
    validate(p, args)
    from agent_board.cli_docs import execute

    monkeypatch.chdir(tmp_path)
    (tmp_path / "file.md").write_bytes("# α\r\n".encode())
    result = [Row()] if action in ("versions", "comments", "list_docs") else "diff" if action == "diff" else Row()
    fn = Mock(return_value=result)
    module = SimpleNamespace(**{action: fn})
    monkeypatch.setitem(sys.modules, "agent_board.store_docs", module)
    monkeypatch.setattr(agent_board, "store_docs", module, raising=False)

    def request(method, route, **fields):
        return dispatch(None, SimpleNamespace(name="actor"), method, route, fields)

    assert execute(args, SimpleNamespace(request=request))
    assert fn.call_args.args == (None, "actor", *pos)
    assert kw.items() <= fn.call_args.kwargs.items()


def test_upload_cap(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"a" * 262145)
    args = parser().parse_args(["doc", "update", "DOC-1", "--file", str(path), "--base", "1", "--reason", "x"])
    from agent_board.cli_docs import execute

    with pytest.raises(TooLarge):
        execute(args, Mock())


def test_update_requires_base():
    with pytest.raises(SystemExit):
        parser().parse_args(["doc", "update", "DOC-1", "--file", "x", "--reason", "y"])


def test_repo_snapshot_uses_bound_store(monkeypatch):
    from agent_board.cli_docs import execute

    fn = Mock(return_value=Row())
    monkeypatch.setattr(agent_board, "store_docs", SimpleNamespace(update=fn), raising=False)
    args = parser().parse_args(
        [
            "doc",
            "update",
            "DOC-1",
            "--base",
            "1",
            "--reason",
            "sync",
            "--repo-file",
            "absent.md",
            "--commit",
            "abc",
        ]
    )

    def request(method, route, **fields):
        return dispatch(None, SimpleNamespace(name="actor"), method, route, fields)

    execute(args, SimpleNamespace(request=request))
    fn.assert_called_once_with(
        None, "actor", "DOC-1", None, 1, "sync", cause=None, path="absent.md", commit_sha="abc"
    )


class Conflict(BoardError):
    code = "doc_conflict"


def test_socket_limit_and_conflict(http_board, monkeypatch, capsys):
    from agent_board.client import Client
    from agent_board.cli import _Output

    details = dict(base=1, current_version=2, diff="-old\n+new")
    fn = Mock(side_effect=Conflict(**details))
    monkeypatch.setattr(agent_board, "store_docs", SimpleNamespace(update=fn, DocConflict=Conflict), raising=False)
    body = dict(doc_id="DOC-1", base="1", reason="why", body="\x01" * 262144)
    response = http_board.call("POST", "/docs/update", as_agent=BUILDER, body=body)
    assert response.status == 409
    assert response.data == dict(error="doc_conflict", details=details)
    err = Client()._domain_error(response.data)
    assert err.details == details
    _Output(False).error(err)
    assert details["diff"] in capsys.readouterr().err


@pytest.mark.parametrize("action", ["create", "update", "restore", "comment", "unknown"])
def test_route_limit(http_board, action):
    limit = 6 * 262144 + 65536 if action in ("create", "update", "restore") else 65536
    for size in (limit, limit + 1):
        # Malformed JSON at the limit passes size validation. Above it the
        # server refuses the declared length before reading the body.
        response = http_board.call(
            "POST",
            "/docs/" + action,
            unix=True,
            headers={"Content-Type": "application/json", "Content-Length": str(size)},
            body=b" " * size if size == limit else b"",
        )
        assert response.status == (400 if size == limit else 413)


def test_installed_doc_create(cli, monkeypatch, tmp_path):
    create = Mock(return_value=Row())
    monkeypatch.setattr(agent_board, "store_docs", SimpleNamespace(create=create), raising=False)
    path = tmp_path / "large.md"
    body = "# sample\n" * 20000
    path.write_text(body)
    assert cli.data(
        BUILDER, "doc", "create", "--board", "board", "--title", "draft", "--reason", "notes", "--file", str(path)
    ) == {"doc_id": "DOC-1"}
    assert create.call_args.args[1:] == (BUILDER, "board", "draft", body, "notes")


def test_cli_store_roundtrip(cli, tmp_path):
    from helpers_server import CHANNEL
    from conftest import REVIEWER
    import json

    body = "# Heading\n" + "a" * (262144 - 15) + "\nold\n"
    assert len(body.encode()) == 262144
    path = tmp_path / "article.md"
    path.write_text(body)
    source = ["--file", str(path), "--reason", "publish"]
    doc_id = cli.data(BUILDER, "doc", "create", "--board", CHANNEL, "--title", "Article", *source)["data"][
        "doc_id"
    ]

    def data(action, *args):
        return cli.data(BUILDER, "doc", action, doc_id, *args)

    assert data("read")["body"] == body
    path.write_text(body[:-4] + "new\n")
    data("update", "--base", "1", *source)
    diff = data("diff", "--from", "1", "--to", "2")["diff"]
    assert "-old\n+new\n" in diff
    stale = cli.call(BUILDER, "--json", "doc", "update", doc_id, "--base", "1", *source)
    assert stale.returncode == 3
    assert json.loads(stale.stderr) == dict(
        error="doc_conflict", details=dict(base=1, current_version=2, diff=diff)
    )
    duplicate = cli.call(BUILDER, "doc", "update", doc_id, "--base", "2", *source)
    assert duplicate.returncode == 3 and "no_change" in duplicate.stderr
    assert data("versions", "--before", "2")["versions"][0]["version"] == 1
    comment = data("comment", "--text", "question")["data"]["comment_id"]
    data("comment", "--text", "answer", "--reply", comment)
    assert len(data("comments", "--parent", comment)["comments"]) == 1
    cli.data(BUILDER, "doc", "resolve", comment)
    cli.data(BUILDER, "doc", "review", "request", doc_id, "--version", "2", "--reviewer", REVIEWER)
    cli.data(REVIEWER, "doc", "review", "verdict", doc_id, "--version", "2", "pass", "looks good")
    assert cli.data(BUILDER, "doc", "list", "--board", CHANNEL, "--status", "approved")["docs"][0]["id"] == doc_id
    data("restore", "--base", "2", "--version", "1")
    restored = data("read")
    assert restored["summary"]["status"] == "draft"
    assert restored["summary"]["approved_version"] == 2
    assert restored["body"] == body


def test_cli_snapshot_uses_bound_repo_and_exact_commit(cli, http_board):
    import subprocess

    def git(*args):
        result = subprocess.run(
            ["git", "-C", str(http_board.repo), *args], timeout=5, check=True, text=True, capture_output=True,
        )
        return result.stdout.strip()

    from helpers_server import CHANNEL
    path = "docs/one [guide].md"
    file = http_board.repo / path
    file.parent.mkdir(exist_ok=True)

    def commit(body):
        file.write_bytes(body)
        git("add", "--", path)
        git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-m", "Snapshot")
        return git("rev-parse", "HEAD")

    first = commit(b"Initial\r\n\n")
    second = commit(b"Revised\n")
    assert not (cli.worktree / path).exists()
    source = ["--repo-file", path, "--reason", "Fetch", "--commit"]
    key = cli.data(BUILDER, "doc", "create", "--board", CHANNEL, "--title", "Guide", *source, first)["subject"]
    cli.data(BUILDER, "doc", "update", key, "--base", "1", *source, second)
    for version, sha, body in (("1", first, "Initial\r\n\n"), ("2", second, "Revised\n")):
        selected = cli.data(BUILDER, "doc", "read", key, "--version", version)
        info = selected["version"]
        assert selected["body"] == body
        assert (info["source"], info["repo"], info["path"], info["commit_sha"]) == (
            "repo", str(http_board.repo), path, sha,
        )
