"""Owner start: `board up` runs the service anywhere and only an owner terminal gets a sign-in key."""

from collections.abc import Iterator
from contextlib import contextmanager
from errno import EBADF
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from agent_board import auth, cli, cli_lifecycle, cli_owner
from agent_board.client import UnixConnection
from agent_board.errors import InvalidInput
from agent_board.paths import Paths
from agent_board.server import create_server
from helpers_server import CHANNEL, http_board
from conftest import COORDINATOR
from test_join_cli import invoke

MARKERS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT")
HINT = "Owner: run board open in your own terminal."
_OPENED = "Opened the board.\n"
_DEFAULT_QUOTA = 1_000_000_000
_EPHEMERAL_SERVER = """
import sys
from agent_board import cli_lifecycle

serve = cli_lifecycle.serve
cli_lifecycle.serve = lambda db, **fields: serve(db, port=0, **fields)
sys.exit(cli_lifecycle._detached())
"""
_CAPACITY_FAILURE = """
import sys
from agent_board import cli_lifecycle, server_capacity

def fail_capacity(*args, **kwargs):
    server_capacity._open_fd_count = lambda: 72
    server_capacity.resource.getrlimit = lambda _: (128, 587)
    print("PRIVATE-STARTUP-LOG", file=sys.stderr)
    server_capacity.connection_limits()

cli_lifecycle.serve = fail_capacity
sys.exit(cli_lifecycle._detached())
"""
_FD_LIMIT_ERROR = (
    "invalid_input: fd_limit_too_low. Need 624 open file descriptors"
    " (soft limit 128, hard limit 587). Lower BOARD_MAX_WAITERS or BOARD_MAX_REQUESTS.\n"
)


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture(autouse=True)
def no_agent_markers(monkeypatch):
    for marker in MARKERS:
        monkeypatch.delenv(marker, raising=False)


@pytest.fixture
def minted(monkeypatch):
    """Tag every URL-safe token issued after the fixture starts so leaks can be scanned for."""
    issued: list[str] = []
    real = auth.secrets.token_urlsafe

    def tagged(size=None):
        value = "SENTINEL" + real(size)
        issued.append(value)
        return value

    tagged.issued = issued
    monkeypatch.setattr(auth.secrets, "token_urlsafe", tagged)
    return issued


@pytest.fixture
def browser(monkeypatch):
    opened: list[str] = []

    def record(args, **kwargs):
        assert args[0] == "/usr/bin/open"
        opened.append(args[1])

    monkeypatch.setattr(cli_owner, "subprocess", SimpleNamespace(run=record, DEVNULL=subprocess.DEVNULL))
    return opened


@contextmanager
def running_server() -> Iterator[str]:
    paths = Paths()
    paths.prepare_home()
    with create_server(paths.db, port=0) as listener:
        worker = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            # Tokens issued during startup, such as the owner bootstrap token, are not under test.
            auth_tokens = getattr(auth.secrets.token_urlsafe, "issued", None)
            if auth_tokens is not None:
                auth_tokens.clear()
            yield listener.origin
        finally:
            listener.shutdown()
            worker.join(timeout=5)


def run_cli(monkeypatch, *args: str, tty: bool) -> tuple[int, str, str]:
    stdin, stdout, stderr = _Stream(tty), _Stream(tty), _Stream(False)
    monkeypatch.setattr(sys, "argv", ["board", *args])
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    status = cli.main()
    return status, stdout.getvalue(), stderr.getvalue()


def unix_post(path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    connection = UnixConnection(Paths().socket, timeout=5)
    try:
        connection.request("POST", path, json.dumps(body or {}),
                           {"Content-Type": "application/json", **(headers or {})})
        reply = connection.getresponse()
        payload = reply.read()
        return reply.status, json.loads(payload) if payload else {}
    finally:
        connection.close()


def get(origin: str, target: str, headers: dict | None = None):
    from http.client import HTTPConnection

    address = urlsplit(origin)
    connection = HTTPConnection(address.hostname, address.port, timeout=5)
    try:
        connection.request("GET", target, headers=headers or {})
        reply = connection.getresponse()
        reply.read()
        return reply
    finally:
        connection.close()


def test_owner_up_starts_then_confirms_the_service_from_a_non_repo_directory(tmp_path, monkeypatch, browser):
    monkeypatch.delenv("BOARD_ATTACHMENT_QUOTA_BYTES", raising=False)
    elsewhere = tmp_path / "not-a-repo"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    paths = Paths()
    original_popen = subprocess.Popen
    children = []

    def ephemeral_popen(args, *positional, **kwargs):
        if args[-2:] != ["-m", "agent_board.cli_lifecycle"]:
            return original_popen(args, *positional, **kwargs)
        process = original_popen([*args[:-2], "-c", _EPHEMERAL_SERVER], *positional, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", ephemeral_popen)
    try:
        first = run_cli(monkeypatch, "up", tty=True)
        again = run_cli(monkeypatch, "up", tty=True)

        assert first == again == (0, _OPENED + "Attachment quota: 1.0 GB\n", "")
        assert len(children) == 1 and children[0].poll() is None
        assert len(browser) == 2
        first_url, next_url = map(urlsplit, browser)
        url = f"{first_url.scheme}://{first_url.netloc}"
        assert first_url.hostname == "127.0.0.1" and first_url.port not in (0, 7400)
        assert first_url.netloc == next_url.netloc and first_url.query != next_url.query
        assert not paths.sessions.exists()
        page = get(url, "/")
        assert page.status == 303 and page.getheader("Location") == "/login-required"
        assert "code=" not in paths.logfile.read_text()
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=5)


@pytest.mark.parametrize("invalid_setting", [False, True], ids=["fd_limit", "env_limit"])
def test_owner_up_reports_detached_capacity_failure_without_relaying_logs(monkeypatch, browser, invalid_setting):
    monkeypatch.delenv("BOARD_MAX_WAITERS", raising=False)
    monkeypatch.delenv("BOARD_MAX_REQUESTS", raising=False)
    expected = _FD_LIMIT_ERROR
    if invalid_setting:
        monkeypatch.setenv("BOARD_MAX_REQUESTS", "PRIVATE-ENV-INPUT")
        expected = "invalid_input: invalid_connection_limit. Set BOARD_MAX_REQUESTS to an integer from 1 to 256.\n"
    original_popen = subprocess.Popen
    children = []

    def failing_popen(args, *positional, **kwargs):
        assert args[-2:] == ["-m", "agent_board.cli_lifecycle"]
        process = original_popen([*args[:-2], "-c", _CAPACITY_FAILURE], *positional, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", failing_popen)
    assert run_cli(monkeypatch, "up", tty=True) == (3, "", expected)
    assert browser == []
    assert len(children) == 1 and children[0].poll() is not None


def test_foreground_serve_reports_capacity_failure_using_the_same_hint(monkeypatch, browser):
    def fail(*args, **kwargs):
        raise InvalidInput("PRIVATE-ERROR-TEXT", why="fd_limit_too_low", required=624, soft=128, hard=587)

    monkeypatch.setattr(cli, "serve", fail)
    assert run_cli(monkeypatch, "serve", tty=False) == (3, "", _FD_LIMIT_ERROR)
    assert browser == []


def test_startup_pipe_descriptors_are_closed_if_spawn_fails(monkeypatch):
    original_pipe = os.pipe
    descriptors = []

    def track_pipe():
        descriptors.extend(original_pipe())
        return tuple(descriptors)

    def fail_spawn(*args):
        raise OSError("simulated spawn failure")

    monkeypatch.setattr(cli_lifecycle, "_reachable", lambda *_: False)
    with monkeypatch.context() as patch:
        patch.setattr(cli_lifecycle.os, "pipe", track_pipe)
        patch.setattr(cli_lifecycle, "_spawn", fail_spawn)
        with pytest.raises(OSError, match="simulated spawn failure"):
            cli_lifecycle.start(Paths())
    assert len(descriptors) == 2
    for fd in descriptors:
        with pytest.raises(OSError) as caught:
            os.fstat(fd)
        assert caught.value.errno == EBADF


@pytest.mark.parametrize("payload", [
    b'{"why":"fd_limit_too_low","required":true,"soft":128,"hard":295}',
    b'{"why":"invalid_connection_limit","setting":"PRIVATE","minimum":1,"maximum":256}',
    b"x" * 513,
])
def test_startup_pipe_rejects_malformed_details_and_ignores_open_writer(payload):
    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(read_fd, False)
        assert cli_lifecycle._capacity_startup_error(read_fd) is None
        os.write(write_fd, payload)
        assert cli_lifecycle._capacity_startup_error(read_fd) is None
    finally:
        os.close(write_fd)
        os.close(read_fd)


@pytest.mark.parametrize("marker", [None, *MARKERS])
@pytest.mark.parametrize("as_json", [False, True])
def test_agent_or_non_tty_up_refuses_before_start(
    tmp_path, monkeypatch, caplog, minted, browser, marker, as_json,
):
    caplog.set_level(logging.DEBUG)
    monkeypatch.chdir(tmp_path)
    if marker is not None:
        monkeypatch.setenv(marker, "1")
    monkeypatch.setattr(cli_lifecycle, "_ensure_listener", lambda *_: pytest.fail("unexpected startup"))
    status, out, err = run_cli(monkeypatch, *(["--json"] if as_json else []), "up", tty=marker is not None)
    assert status == 3
    line = "owner_terminal_only Ask the owner to run board open, board up, or board down from a real terminal app."
    assert out == ""
    if as_json:
        assert json.loads(err) == {"error": "owner_terminal_only", "reason": None, "message": line}
    else:
        assert err == line + "\n"
    assert minted == [] and browser == []
    for text in (out, err, caplog.text):
        assert "code=" not in text and "SENTINEL" not in text


@pytest.mark.parametrize("as_json", [False, True])
def test_owner_terminal_opens_the_browser_with_one_fresh_key_it_never_prints(
    tmp_path, monkeypatch, caplog, minted, browser, as_json,
):
    caplog.set_level(logging.DEBUG)
    monkeypatch.delenv("BOARD_ATTACHMENT_QUOTA_BYTES", raising=False)
    monkeypatch.chdir(tmp_path)
    with running_server() as origin:
        status, out, err = run_cli(monkeypatch, *(["--json"] if as_json else []), "up", tty=True)
        assert status == 0, err
        assert len(minted) == 1 and len(browser) == 1
        login = urlsplit(browser[0])
        assert f"{login.scheme}://{login.netloc}" == origin and login.path == "/login"
        assert login.query == "code=" + minted[0]
        signed_in = get(origin, f"/login?{login.query}")
        assert signed_in.status == 303 and signed_in.getheader("Set-Cookie").startswith("board_owner_")
        reused = get(origin, f"/login?{login.query}")
        assert reused.status == 303 and reused.headers["Location"] == "/login-required"
        assert reused.headers["Set-Cookie"] is None

    if as_json:
        assert json.loads(out) == {"opened": True, "attachment_quota_bytes": _DEFAULT_QUOTA}
    else:
        assert out == _OPENED + "Attachment quota: 1.0 GB\n"
    for text in (out, err, caplog.text):
        assert minted[0] not in text and "code=" not in text


def test_owner_up_shows_the_running_servers_quota_and_open_keeps_its_output(monkeypatch, browser):
    monkeypatch.setenv("BOARD_ATTACHMENT_QUOTA_BYTES", "750000000")
    with running_server():
        # The service keeps its startup quota when the parent's environment changes.
        monkeypatch.setenv("BOARD_ATTACHMENT_QUOTA_BYTES", "2000000000")
        assert run_cli(monkeypatch, "up", tty=True) == (0, _OPENED + "Attachment quota: 750.0 MB\n", "")
        status, out, err = run_cli(monkeypatch, "--json", "up", tty=True)
        assert (status, json.loads(out), err) == (0, {"opened": True, "attachment_quota_bytes": 750_000_000}, "")
        assert run_cli(monkeypatch, "open", tty=True) == (0, _OPENED, "")
        status, out, err = run_cli(monkeypatch, "--json", "open", tty=True)
        assert (status, json.loads(out), err) == (0, {"opened": True}, "")
    assert len(browser) == 4


@pytest.mark.parametrize("json_output", [False, True])
def test_owner_up_still_works_with_an_older_server_without_a_quota(monkeypatch, browser, json_output):
    monkeypatch.setattr(cli_lifecycle, "start", lambda _paths: None)
    monkeypatch.setattr(cli_owner, "owner_operation", lambda *_: {"origin": "http://127.0.0.1:9100", "code": "a" * 43})
    status, out, err = run_cli(monkeypatch, *(["--json"] if json_output else []), "up", tty=True)
    assert status == 0 and err == ""
    assert out == (json.dumps({"opened": True}) + "\n" if json_output else _OPENED)
    assert len(browser) == 1


def test_print_link_option_is_removed(monkeypatch):
    with pytest.raises(SystemExit) as stopped:
        run_cli(monkeypatch, "up", "--print-link", tty=True)
    assert stopped.value.code == 2


def test_an_inherited_board_as_selects_agent_mode_and_gets_no_link(http_board, monkeypatch, minted, browser):
    monkeypatch.setenv("BOARD_AS", http_board.tokens[COORDINATOR].split(".", 1)[0])
    subprocess.run(["git", "-C", str(http_board.repo), "branch", "working"], check=True, timeout=5)
    monkeypatch.chdir(http_board.repo)
    status, out, err = run_cli(monkeypatch, "up", "--branch", "working", tty=True)
    assert status == 0, err
    assert minted == [] and browser == []
    assert "code=" not in out + err and HINT in out
    assert f"board --as {COORDINATOR}@" in out


def test_up_route_never_returns_a_login_url(http_board):
    coordinator = http_board.tokens[COORDINATOR]
    status, service = unix_post("/up")
    assert status == 200, service
    assert service == {"url": http_board.origin + "/",
                       "login_hint": HINT}

    repo = Path(http_board.repo)
    from agent_board.store_repo import Repository

    checkout = Repository.inspect(repo)
    subprocess.run(["git", "-C", str(repo), "branch", "working"], check=True, timeout=5)
    body = {"channel": CHANNEL, "branch": "working", "repo": checkout.root, "git_dir": checkout.git_dir,
            "current_branch": checkout.branch}
    status, lead = unix_post("/up", body, {"Authorization": "Bearer " + coordinator})
    assert status == 200, lead
    # The binding made this caller the control lead, which used to receive the login URL.
    assert "login_url" not in lead and lead["login_hint"].endswith(HINT)
    status, again = unix_post("/up", body, {"Authorization": "Bearer " + coordinator})
    assert status == 200 and "login_url" not in again


def test_retired_owner_login_route_returns_no_credentials(http_board):
    status, refused = unix_post("/owner-login")
    assert (status, refused) == (404, {"error": "not_found", "login_hint": HINT})


def test_legacy_lead_up_still_binds_and_gives_no_link_to_a_non_tty(http_board):
    selector = http_board.tokens[COORDINATOR].split(".", 1)[0]
    subprocess.run(["git", "-C", str(http_board.repo), "branch", "working"], check=True, timeout=5)

    reply = invoke("--json", "up", "--channel", CHANNEL, "--branch", "working",
                   identity=selector, cwd=http_board.repo)
    assert reply.returncode == 0, reply.stderr
    result = json.loads(reply.stdout)
    assert (result["channel"], result["branch"], result["lead"]) == (CHANNEL, "working", COORDINATOR)
    assert "login_url" not in result and result["login_hint"].endswith(HINT)
    assert "code=" not in reply.stdout + reply.stderr

    text = invoke("up", "--channel", CHANNEL, "--branch", "working", identity=selector, cwd=http_board.repo)
    assert text.returncode == 0, text.stderr
    assert HINT in text.stdout and "code=" not in text.stdout + text.stderr


def test_an_explicit_window_in_an_owner_terminal_gets_no_link(http_board, monkeypatch, minted, browser):
    selector = http_board.tokens[COORDINATOR].split(".", 1)[0]
    subprocess.run(["git", "-C", str(http_board.repo), "branch", "working"], check=True, timeout=5)
    monkeypatch.chdir(http_board.repo)
    status, out, err = run_cli(monkeypatch, "--as", selector, "up", "--channel", CHANNEL, "--branch", "working",
                               tty=True)
    assert status == 0, err
    assert minted == [] and browser == [] and HINT in out


def test_legacy_registration_up_still_elects_and_binds_without_a_link(http_board):
    subprocess.run(["git", "-C", str(http_board.repo), "branch", "working"], check=True, timeout=5)
    reply = invoke("--json", "up", "codex-lead-fresh", "--kind", "codex", "--channel", "fresh", "--branch", "working",
                   cwd=http_board.repo)
    assert reply.returncode == 0, reply.stderr
    result = json.loads(reply.stdout)
    assert (result["name"], result["lead"], result["branch"]) == ("codex-lead-fresh", "codex-lead-fresh", "working")
    assert {"secret", "login_url"}.isdisjoint(result) and result["login_hint"].endswith(HINT)
    text = invoke("--as", f"codex-lead-fresh@{result['handle']}", "up", cwd=http_board.repo)
    assert text.returncode == 0, text.stderr
    assert HINT in text.stdout and "code=" not in text.stdout + text.stderr


def test_legacy_registration_in_a_marker_free_tty_mints_nothing(http_board, monkeypatch, minted, browser):
    subprocess.run(["git", "-C", str(http_board.repo), "branch", "working"], check=True, timeout=5)
    monkeypatch.chdir(http_board.repo)
    status, out, err = run_cli(monkeypatch, "up", "codex-lead-tty", "--kind", "codex", "--channel", "tty",
                               "--branch", "working", tty=True)
    assert status == 0, err
    assert minted == [] and browser == []
    assert "code=" not in out + err and HINT in out
    assert "board --as codex-lead-tty@" in out
