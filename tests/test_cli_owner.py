"""Owner CLI behavior with synthetic proofs and a mocked system opener."""

import sys

import pytest

from agent_board import cli, cli_lifecycle
from agent_board.paths import Paths


def test_open_refuses_before_reading_owner_proof(monkeypatch, capsys):
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    monkeypatch.setattr(Paths, "owner_token", lambda _: pytest.fail("non-owner path read owner proof"))
    monkeypatch.setattr(sys, "argv", ["board", "open"])
    assert cli.main() == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "owner_terminal_only" in captured.err


def test_open_rotates_and_keeps_owner_credentials_out_of_output(monkeypatch, capsys):
    from agent_board import cli_owner

    requests = []
    opened = []
    code = "synthetic_code_" + "a" * 28
    token = "synthetic_owner_proof"

    class FakeClient:
        def __init__(self, path, *, owner_token):
            assert path == Paths().socket
            assert owner_token == token

        def request(self, method, path, **fields):
            requests.append((method, path, fields))
            return {"origin": "http://127.0.0.1:9100", "code": code}

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _: token)
    monkeypatch.setattr(cli_owner, "Client", FakeClient)
    monkeypatch.setattr(cli_owner.subprocess, "run", lambda args, **kwargs: opened.append((args, kwargs)))
    monkeypatch.setattr(sys, "argv", ["board", "open", "--rotate"])
    assert cli.main() == 0
    assert requests == [("POST", "/owner/open", {"rotate": True})]
    assert opened[0][0] == ["/usr/bin/open", f"http://127.0.0.1:9100/login?code={code}"]
    captured = capsys.readouterr()
    assert captured.out == "Opened the board.\n"
    assert captured.err == ""
    assert token not in captured.out and code not in captured.out


@pytest.mark.parametrize("origin,code", [
    ("http://127.0.0.1:0", "a" * 43),
    ("http://127.0.0.1:65536", "a" * 43),
    ("http://example.invalid:8000", "a" * 43),
    ("http://127.0.0.1:8000/board", "a" * 43),
    ("http://127.0.0.1:8000", ""),
])
def test_open_requires_a_local_origin_and_ordinary_code(monkeypatch, capsys, origin, code):
    from agent_board import cli_owner

    class FakeClient:
        def request(self, method, path, **fields):
            return {"origin": origin, "code": code}

    monkeypatch.setattr(cli_owner, "owner_operation", lambda _paths, _selected, action: action(FakeClient()))
    monkeypatch.setattr(cli_owner.subprocess, "run", lambda *_, **__: pytest.fail("unexpected opener"))
    monkeypatch.setattr(sys, "argv", ["board", "open"])
    assert cli.main() == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("invalid_response")


def test_open_failure_omits_the_opener_arguments(monkeypatch, capsys):
    import subprocess

    from agent_board import cli_owner

    code = "a" * 43

    class FakeClient:
        def request(self, method, path, **fields):
            return {"origin": "http://127.0.0.1", "code": code}

    def fail_opener(argv, **kwargs):
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(cli_owner, "owner_operation", lambda _paths, _selected, action: action(FakeClient()))
    monkeypatch.setattr(cli_owner.subprocess, "run", fail_opener)
    monkeypatch.setattr(sys, "argv", ["board", "open"])
    assert cli.main() == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("browser_open_failed")
    assert code not in captured.err


@pytest.mark.parametrize("interactive", [True, False])
@pytest.mark.parametrize("as_json", [True, False])
def test_serve_signs_in_only_on_owner_ready(monkeypatch, capsys, interactive, as_json):
    import json

    from agent_board import cli_owner

    actions = []

    def serve(db, *, port, on_ready):
        actions.append("ready")
        on_ready()

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: interactive)
    monkeypatch.setattr(cli_owner, "open_board", lambda *_, **__: actions.append("open"))
    monkeypatch.setattr(sys, "argv", ["board", *(["--json"] if as_json else []), "serve", "--port", "0"])
    assert cli.main() == 0
    assert actions == (["ready", "open"] if interactive else ["ready"])
    captured = capsys.readouterr()
    hint = "To open the owner page, run board open from a real terminal app."
    if as_json:
        assert json.loads(captured.out) == ({"opened": True} if interactive else {"running": True})
    else:
        assert captured.out == ("Opened the board.\n" if interactive else "Board running.\n")
    if interactive:
        assert captured.err == ""
    elif as_json:
        assert json.loads(captured.err) == {"hint": hint}
    else:
        assert captured.err == f"{hint}\n"


def test_owner_down_uses_owner_proof_and_prints_only_status(monkeypatch, capsys):
    from agent_board import cli_owner

    class OwnerClient:
        def request(self, method, path, **fields):
            assert (method, path, fields) == ("POST", "/down", {})
            Paths().socket.unlink()
            return {"stopped": True}

    Paths().socket.touch()
    monkeypatch.setattr(cli_owner, "owner_operation", lambda _paths, _selected, action: action(OwnerClient()))
    monkeypatch.setattr(sys, "argv", ["board", "down"])
    assert cli.main() == 0
    assert capsys.readouterr().out == "Board stopped.\n"


def test_bare_up_checks_terminal_before_start_and_open(monkeypatch, capsys):
    from agent_board import cli_owner

    actions = []
    monkeypatch.setattr(cli_lifecycle, "_ensure_listener", lambda *_: actions.append("start"))
    monkeypatch.setattr(cli_owner, "open_board", lambda *_, **__: actions.append("open"))
    monkeypatch.setattr(sys, "argv", ["board", "up"])

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    assert cli.main() == 3
    assert actions == []
    assert capsys.readouterr().err.startswith("owner_terminal_only")

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    assert cli.main() == 0
    assert actions == ["start", "open"]
    assert capsys.readouterr().out == "Opened the board.\n"


def test_owner_client_sends_only_the_approved_owner_authorization(monkeypatch):
    from agent_board.client import Client

    proof = "synthetic_terminal_proof"
    client = Client(Paths().socket, owner_token=proof)

    def send(request, *, timeout):
        assert request.get_header("Authorization") == f"Owner {proof}"
        assert "synthetic_terminal_proof" not in request.full_url
        assert b"synthetic_terminal_proof" not in request.data
        return {"stopped": True}

    monkeypatch.setattr(client, "_send", send)
    assert client.request("POST", "/down") == {"stopped": True}


@pytest.mark.parametrize("marker", cli_lifecycle.AGENT_MARKERS)
def test_open_rejects_every_marker_even_with_an_empty_value(monkeypatch, capsys, marker):
    for name in cli_lifecycle.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(marker, "")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _: pytest.fail("marked path read owner proof"))
    monkeypatch.setattr(sys, "argv", ["board", "open"])
    assert cli.main() == 3
    assert capsys.readouterr().err.startswith("owner_terminal_only")


@pytest.mark.parametrize("command", ["open", "up", "down"])
def test_owner_proof_refusal_uses_owner_hint(monkeypatch, capsys, command):
    from agent_board import cli_owner
    from agent_board.auth import Unauthorized

    class OldListener:
        def request(self, *args, **kwargs):
            raise Unauthorized()

    Paths().socket.touch()
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(cli_lifecycle, "start", lambda *_: None)
    monkeypatch.setattr(Paths, "owner_token", lambda _: "synthetic_proof")
    monkeypatch.setattr(cli_owner, "Client", lambda *_, **__: OldListener())
    monkeypatch.setattr(sys, "argv", ["board", command])
    assert cli.main() == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("owner_refused Restart the board server if it predates board open;")
    assert "board join" not in captured.err


def test_foreground_serve_keeps_serving_after_opener_failure(monkeypatch, capsys):
    from agent_board import cli_owner

    actions = []

    def serve(db, *, port, on_ready):
        on_ready()
        actions.append("served")

    def fail_opener(*args, **kwargs):
        raise cli_owner.BrowserOpenFailed()

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(cli_owner, "open_board", fail_opener)
    monkeypatch.setattr(sys, "argv", ["board", "serve", "--port", "0"])
    assert cli.main() == 0
    assert actions == ["served"]
    captured = capsys.readouterr()
    assert captured.out == "Board running.\n"
    assert captured.err.splitlines() == [
        "browser_open_failed Check the local browser and run board open again.",
        "To open the owner page, run board open from a real terminal app.",
    ]


@pytest.mark.parametrize("command", ["open", "down"])
@pytest.mark.parametrize("transition", ["published", "unchanged", "other", "missing_pending", "ambiguous", "refused_twice"])
def test_owner_proof_retries_only_a_published_pending_generation(monkeypatch, capsys, command, transition):
    from agent_board import cli_owner
    from agent_board.auth import Unauthorized
    from agent_board.errors import Busy

    stored = ["old"]
    pending = None if transition == "missing_pending" else "pending"
    attempted = []

    class FakeClient:
        def __init__(self, path, *, owner_token):
            self.token = owner_token

        def request(self, method, path, **fields):
            attempted.append(self.token)
            if self.token == "old":
                stored[0] = {"unchanged": "old", "other": "different"}.get(transition, "pending")
                if transition == "ambiguous":
                    raise Busy(ambiguous_write=True)
                raise Unauthorized()
            if transition == "refused_twice":
                raise Unauthorized()
            if command == "down":
                Paths().socket.unlink()
                return {"stopped": True}
            return {"origin": "http://127.0.0.1:9100", "code": "a" * 43}

    Paths().socket.touch()
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _: stored[0])
    monkeypatch.setattr(Paths, "pending_owner", lambda _: pending)
    monkeypatch.setattr(cli_owner, "Client", FakeClient)
    monkeypatch.setattr(cli_owner.subprocess, "run", lambda *_, **__: None)
    monkeypatch.setattr(sys, "argv", ["board", command])
    if transition == "published":
        assert cli.main() == 0
        assert attempted == ["old", "pending"]
    else:
        assert cli.main() == 3
        assert attempted == (["old", "pending"] if transition == "refused_twice" else ["old"])
        expected = "busy" if transition == "ambiguous" else "owner_refused"
        assert capsys.readouterr().err.startswith(expected)


@pytest.mark.parametrize("wire,expected", [
    ("rotation_failed", "rotation_failed Rotation did not happen; old sign-ins stay valid. Run board open --rotate again."),
    ("rotation_pending", "rotation_pending Rotation saved; run board open to finish."),
    ("owner_file_permissions", "owner_file_permissions Run chmod 600 on the owner token files."),
    ("unauthorized", "owner_refused Restart the board server if it predates board open; otherwise check the owner token file."),
])
def test_terminal_explains_decoded_owner_failures(monkeypatch, capsys, wire, expected):
    from agent_board.client import Client

    def refuse(self, *args, **kwargs):
        raise self._domain_error({"error": wire})

    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _: "synthetic")
    monkeypatch.setattr(Client, "request", refuse)
    monkeypatch.setattr(sys, "argv", ["board", "open"])
    assert cli.main() == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == expected
