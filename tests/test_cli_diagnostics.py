from io import BytesIO, TextIOWrapper
import sys

import pytest

from agent_board import cli, client, server
from agent_board.errors import BoardError
from helpers_server import http_board as http_board


def test_ascii_output_escapes_unencodable_text_on_both_streams(monkeypatch):
    stdout = BytesIO()
    stderr = BytesIO()

    def execute(*_args):
        print("café")
        print("path-\udcff", file=sys.stderr)
        return 0

    with TextIOWrapper(stdout, encoding="ascii") as out, TextIOWrapper(stderr, encoding="ascii") as err:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", ["board", "whoami"])
            patch.setattr(sys, "stdout", out)
            patch.setattr(sys, "stderr", err)
            patch.setattr(cli, "_execute", execute)
            result = cli.main()
        out.flush()
        err.flush()
        assert result == 0
        assert stdout.getvalue() == b"caf\\xe9\n"
        assert stderr.getvalue() == b"path-\\udcff\n"


def test_unix_response_identifies_running_build(http_board):
    reply = http_board.call("GET", "/missing", unix=True)
    value = reply.headers.get("Agent-Board-Build")
    assert value and len(value) == 16 and int(value, 16) >= 0


@pytest.mark.parametrize("peer", ["match", "different", "legacy"])
def test_build_warning_once_per_cli_command(http_board, monkeypatch, capsys, peer):
    if peer == "different":
        monkeypatch.setattr(client, "build_id", lambda: "different", raising=False)
    if peer == "legacy":
        send = server._Handler.send_header

        def omit_build(self, name, value):
            if name != "Agent-Board-Build":
                send(self, name, value)

        monkeypatch.setattr(server._Handler, "send_header", omit_build)

    def execute(_args, paths, _output):
        # A command can talk to more than one client, including an error response.
        for _ in range(2):
            with pytest.raises(BoardError):
                client.Client(paths.socket).request("GET", "/missing")
        print("{}")
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    monkeypatch.setattr(sys, "argv", ["board", "--json", "whoami"])
    for _ in range(2):
        assert cli.main() == 0
        out, err = capsys.readouterr()
        assert out == "{}\n"
        if peer == "match":
            assert err == ""
        else:
            assert len(err.splitlines()) == 1
            assert "board down" in err and "board up" in err


def test_build_warning_preserves_successful_join(http_board, monkeypatch, capsys):
    monkeypatch.setattr(client, "build_id", lambda: "different", raising=False)
    monkeypatch.setattr(sys, "argv", ["board", "join", "codex-builder-diagnostic", "--kind", "codex"])
    assert cli.main() == 0
    out, err = capsys.readouterr()
    assert out.startswith("board --as codex-builder-diagnostic@")
    assert err.count("board down") == 1
