"""Cover the Claude terminal connector against synthetic state and replies."""

from contextlib import suppress
from http.client import RemoteDisconnected
from http.server import BaseHTTPRequestHandler
from io import BytesIO
import json
from queue import Queue
import selectors
import shlex
from socketserver import UnixStreamServer
import subprocess
import sys
from threading import Event, Thread
from urllib.request import OpenerDirector
from uuid import UUID

import pytest

from agent_board import cli
from agent_board.client import Client
from agent_board.errors import BoardError, Busy, InvalidTransition, NotAllowed
from agent_board.paths import Paths
from agent_board.store_identity import Session
from waits import MUST_HAPPEN


BINDING = "01c4b2ed-2aff-42f5-b62c-6392f400aa81"
SELECTOR = "claude-reviewer@123abc"
FAKE_SESSION = Session("claude-reviewer", "123abc", "9" * 64)


def _run_cli(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["board", *args])
    return cli.main()


def test_setup_prints_copyable_commands_and_fresh_config_without_credentials(monkeypatch, capsys):
    def forbid(*args, **kwargs):
        pytest.fail("the print-only helper must not read credentials or call the board")

    monkeypatch.setattr(Paths, "read_session", forbid)
    monkeypatch.setattr(Client, "request", forbid)
    monkeypatch.setenv("BOARD_TOKEN", "sentinel-credential")
    args = ["--as", SELECTOR, "wake", "channel-setup"]
    results = []
    for _ in range(2):
        assert _run_cli(monkeypatch, [*args, "--json"]) == 0
        output = capsys.readouterr()
        assert not output.err and "sentinel-credential" not in output.out
        result = json.loads(output.out)
        binding = result["binding"]
        assert str(UUID(binding, version=4)) == binding
        config = {"mcpServers": {"agent-board": {
            "type": "stdio", "command": "board", "args": ["--as", SELECTOR, "wake", "channel", "--binding", binding],
        }}}
        launch = shlex.split(result["launch"])
        assert launch[:2] == ["claude", "--mcp-config"]
        assert json.loads(launch[2]) == result["mcp_config"] == config
        assert launch[3] == "--settings" and json.loads(launch[4]) == result["settings"]
        assert launch[5:] == ["--dangerously-load-development-channels", "server:agent-board"]
        assert shlex.split(result["enable"]) == ["board", "--as", SELECTOR, "wake", "enable", "--claude-channel", binding]
        results.append(binding)
    assert results[0] != results[1]
    assert _run_cli(monkeypatch, args) == 0
    first, second, *rest = capsys.readouterr().out.splitlines()
    assert first.startswith("claude ") and second.startswith("board ")
    config = rest[:next(index for index, line in enumerate(rest) if line.startswith("If you already launch"))]
    assert json.loads("\n".join(config)) == json.loads(shlex.split(first)[2])


@pytest.mark.parametrize(("args", "with_env"), [
    (["wake", "channel-setup"], False),
    (["wake", "channel-setup"], True),
    (["wake", "channel", "--binding", BINDING], True),
])
def test_channel_commands_require_the_explicit_selector(monkeypatch, capsys, args, with_env):
    if with_env:
        monkeypatch.setenv("BOARD_AS", SELECTOR)
    assert _run_cli(monkeypatch, args) == 3
    output = capsys.readouterr()
    assert not output.out and "--as NAME@HANDLE" in output.err


@pytest.mark.parametrize("proof", [
    Session("other-reviewer", FAKE_SESSION.handle, FAKE_SESSION.secret),
    Session(FAKE_SESSION.name, "other123", FAKE_SESSION.secret),
])
def test_channel_refuses_mismatched_local_credentials_before_mcp(monkeypatch, capsys, proof):
    monkeypatch.setattr(Paths, "read_session", lambda *_: proof)
    assert _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "channel", "--binding", BINDING]) == 2
    output = capsys.readouterr()
    assert output.out == "" and output.err.startswith("identity_conflict")
    assert proof.name + "@" + proof.handle not in output.err and proof.secret not in output.err


@pytest.mark.parametrize("selector", [SELECTOR + " --other", "other; echo hi@123abc", SELECTOR + "\n"])
def test_channel_refuses_invalid_launch_selectors_before_mcp(monkeypatch, capsys, selector):
    def refuse(*args):
        pytest.fail("an invalid selector must be refused before reading credentials")

    monkeypatch.setattr(Paths, "read_session", refuse)
    assert _run_cli(monkeypatch, ["--as", selector, "wake", "channel", "--binding", BINDING]) == 3
    output = capsys.readouterr()
    assert output.out == "" and output.err.startswith("invalid_input")
    assert selector not in output.err


def test_channel_option_is_exclusive_and_legacy_enable_stays_separate(monkeypatch, capsys):
    with pytest.raises(SystemExit) as refused:
        _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "enable", "--claude-channel", BINDING, "--codex-thread", BINDING])
    assert refused.value.code == 2
    assert BINDING not in capsys.readouterr().err

    calls = []
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)

    def request(self, method, path, **fields):
        calls.append((method, path, fields))
        if path == "/wake/enable":
            return {"agent": FAKE_SESSION.name, "state": "pending", "method": "claude_channel", "thread": None}
        return {"agent": FAKE_SESSION.name, "wake": "unavailable", "thread": None, "method": "claude_channel",
                "handshake": None, "parent_route": None, "unavailable_reason": "channel_disconnected"}

    monkeypatch.setattr(Client, "request", request)
    assert _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "enable", "--claude-channel", BINDING]) == 0
    assert capsys.readouterr().out == "wake pending approval for claude-reviewer (Claude terminal channel)\n"
    assert _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "show"]) == 0
    show = capsys.readouterr().out
    assert "Claude terminal channel" in show and BINDING not in show
    assert "Channel disconnected. In Claude Code, open /mcp and reconnect agent-board." in show
    assert calls == [("POST", "/wake/enable", {"claude_channel": BINDING}), ("GET", "/wake", {"agent": None})]



@pytest.mark.parametrize(("reason", "text"), [
    ("terminal_channel_required", "Start this agent in Claude Code in a terminal with the board channel to wake it."),
    ("unsupported_tool", "This tool cannot be woken while idle yet."),
    ("codex_unavailable", "Codex wake is off on this machine. See board wake show."),
])
def test_wake_show_explains_unavailable_backends(monkeypatch, capsys, reason, text):
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)
    reply = {"agent": FAKE_SESSION.name, "wake": "unavailable", "thread": None, "handshake": None,
             "parent_route": None, "unavailable_reason": reason}
    monkeypatch.setattr(Client, "request", lambda *_args, **_fields: reply)
    assert _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "show"]) == 0
    assert capsys.readouterr().out.rstrip().endswith(text)
    assert _run_cli(monkeypatch, ["--as", SELECTOR, "wake", "show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == reply


def test_only_channel_poll_gets_the_extended_socket_timeout_and_does_not_replay(monkeypatch):
    calls = []

    def open_request(self, request, *, timeout):
        calls.append((request.selector, timeout))
        if request.selector == "/wake/channel/next":
            raise RemoteDisconnected()
        return BytesIO(b"{}")

    monkeypatch.setattr(OpenerDirector, "open", open_request)
    client = Client(session=FAKE_SESSION)
    with pytest.raises(Busy) as caught:
        client.request("POST", "/wake/channel/next", binding=BINDING, instance=BINDING)
    assert caught.value.details.get("ambiguous_write") is True
    assert client.request("GET", "/wake") == {}
    assert calls == [("/wake/channel/next", 40.0), ("/wake", 10.0)]


@pytest.fixture
def unix_replies():
    paths = Paths()
    paths.save_session(FAKE_SESSION)
    received = Queue()
    answers = Queue()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.put((self.path, self.headers["Authorization"], json.loads(body)))
            reply = answers.get(timeout=MUST_HAPPEN)
            if reply is None:
                return
            raw = json.dumps(reply).encode()
            with suppress(OSError):
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

    with UnixStreamServer(str(paths.socket), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield received, answers
        finally:
            answers.put(None)
            server.shutdown()
            thread.join(timeout=2)


def _receive(stream):
    with selectors.DefaultSelector() as ready:
        ready.register(stream, selectors.EVENT_READ)
        assert ready.select(MUST_HAPPEN), "timed out waiting for a frame"
    return json.loads(stream.readline())


def _send(stream, **frame):
    stream.write(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")
    stream.flush()


def _start_connector(process, received):
    _send(process.stdin, method="initialize", id="setup", params={
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "synthetic", "version": "1"},
    })
    init = _receive(process.stdout)
    assert init["jsonrpc"] == "2.0" and init["id"] == "setup"
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["capabilities"] == {"experimental": {"claude/channel": {}}}
    assert f"`board --as {SELECTOR} pending`" in init["result"]["instructions"]
    assert "fixed pickup" in init["result"]["instructions"]
    assert received.empty()
    _send(process.stdin, method="notifications/initialized")


def _connector():
    return subprocess.Popen(
        [sys.executable, "-m", "agent_board.cli", "--as", SELECTOR, "wake", "channel", "--binding", BINDING],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    )


def test_stdio_keeps_one_poll_in_flight_and_reconnects_with_a_new_instance(unix_replies):
    received, answers = unix_replies
    previous_instance = None
    for reuse in (False, True):
        with _connector() as process:
            try:
                _start_connector(process, received)
                path, authorization, body = received.get(timeout=MUST_HAPPEN)
                assert (path, authorization) == ("/wake/channel/next", f"Bearer {SELECTOR}.{FAKE_SESSION.secret}")
                assert set(body) == {"binding", "instance"} and body["binding"] == BINDING
                instance = body["instance"]
                assert str(UUID(instance, version=4)) == instance and instance != previous_instance
                previous_instance = instance
                _send(process.stdin, method="notifications/initialized")
                _send(process.stdin, method="ping", id=42)
                assert _receive(process.stdout) == {"jsonrpc": "2.0", "id": 42, "result": {}}
                assert received.empty()  # The in-flight poll cannot block MCP input or cause another poll.
                if not reuse:
                    for fields, argv in (
                        ({"event_id": "e-107", "brief": "never send me"}, ["pickup", "e-107"]),
                        ({"confirm": "w-0011223344556677", "actor": "never send me"}, ["wake", "confirm", "w-0011223344556677"]),
                    ):
                        fields["selector"] = "other@different"
                        answers.put({"notification": fields, "text": "never send me", "selector": "outside@response"})
                        reply = _receive(process.stdout)
                        command = " ".join(["board", "--as", SELECTOR, *argv])
                        assert reply == {
                            "jsonrpc": "2.0", "method": "notifications/claude/channel", "params": {"content": command},
                        }
                        assert shlex.split(reply["params"]["content"]) == ["board", "--as", SELECTOR, *argv]
                        _, _, next_body = received.get(timeout=MUST_HAPPEN)
                        assert next_body == body
                process.stdin.close()
                assert process.wait(timeout=2) == 0
                assert process.stdout.read() == process.stderr.read() == b""
            finally:
                answers.put(None)
                if process.poll() is None:
                    process.kill()


def test_stdio_rejects_an_oversized_frame_and_closes_without_polling(unix_replies):
    received, _answers = unix_replies
    with _connector() as process:
        try:
            stdout, stderr = process.communicate(b'"' + b"x" * 65536 + b'"\n', timeout=3)
        finally:
            if process.poll() is None:
                process.kill()
    assert process.returncode == 0 and stderr == b"" and received.empty()
    assert json.loads(stdout) == {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}


def test_poll_backs_off_on_errors_and_resets_after_success(monkeypatch):
    from agent_board import wake_claude
    from agent_board.client import InvalidResponse

    class Stop:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return len(self.delays) == 8

        def wait(self, delay):
            self.delays.append(delay)
            return self.is_set()

    class Board:
        def request(self, method, path, **fields):
            assert (method, path, fields) == ("POST", "/wake/channel/next", {"binding": BINDING, "instance": BINDING})
            reply = next(replies)
            if isinstance(reply, BoardError):
                raise reply
            return reply

    stop = Stop()
    replies = iter([
        InvalidTransition(), Busy(), Busy(), Busy(), Busy(), Busy(),
        {"notification": {"event_id": "e-14"}}, {"notification": None}, Busy(),
    ])
    errors = []
    content = []
    monkeypatch.setattr(wake_claude, "monotonic", lambda: 0)
    wake_claude._poll(Board(), SELECTOR, BINDING, BINDING, content.append, stop, errors.append)
    assert stop.delays == [1, 2, 4, 8, 15, 15, 1, 1]
    assert content == [f"board --as {SELECTOR} pickup e-14"]
    assert errors == ["invalid_transition", "busy", "busy"]
    for reply in (
        {}, {"notification": "never send me"}, {"notification": {"event_id": "e-1; arbitrary"}},
        {"notification": {"event_id": "e-1 --commit attacker"}},
        {"notification": {"confirm": "w-0011223344556677\n"}}, {"notification": {"event_id": "e-9223372036854775808"}},
        {"notification": {"event_id": "e-1", "confirm": "w-0011223344556677"}},
    ):
        with pytest.raises(InvalidResponse):
            wake_claude._doorbell(reply, SELECTOR)


def test_poll_stops_on_binding_identity_refusal_without_retrying(monkeypatch):
    from agent_board import wake_claude

    class WrongBinding:
        def request(self, *_args, **_fields):
            calls.append("poll")
            raise NotAllowed("board response text that must stay local")

    def unexpected_retry(delay):
        delays.append(delay)
        stop.set()
        return True

    calls = []
    delays = []
    errors = []
    content = []
    stop = Event()
    monkeypatch.setattr(stop, "wait", unexpected_retry)
    wake_claude._poll(WrongBinding(), SELECTOR, BINDING, BINDING, content.append, stop, errors.append)
    assert calls == ["poll"] and delays == []
    assert content == [] and errors == ["not_allowed"]
    assert stop.is_set()
