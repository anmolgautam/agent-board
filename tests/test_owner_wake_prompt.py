"""The typed confirmation behind ``board wake approve NAME``, on a real pseudo-terminal."""

from contextlib import closing
import json
import os
from pathlib import Path
import pty
import selectors
import sqlite3
import subprocess
import sys
from time import monotonic

import pytest

from agent_board import cli, cli_lifecycle, cli_owner, cli_pickup, store_wake
from agent_board.client import Client
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OWNER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401

_THREAD = "11111111-2222-3333-4444-5555555589ab"
_NEXT_THREAD = "21111111-2222-3333-4444-5555555589ac"
_PROMPT = "to approve: "
_APPEARS = "as if you typed them"
# The child makes its terminal the controlling one, as a login shell does, then runs the installed command.
_CHILD = """
import fcntl, runpy, sys, termios
if sys.argv[1] == "--detached":
    del sys.argv[1]
else:
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.argv[0] = "board"
runpy.run_module("agent_board.cli", run_name="__main__")
"""


class _Window:
    """One command on its own terminal, with stdout on a second terminal so the two can be told apart."""

    def __init__(self, *args):
        self.screen, terminal = pty.openpty()
        self.stdout, stdout = pty.openpty()
        source = str(Path(cli.__file__).resolve().parents[1])
        self.child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, *args], stdin=terminal, stdout=stdout, stderr=subprocess.PIPE,
            start_new_session=True, env={**os.environ, "PYTHONPATH": source},
        )
        os.close(terminal)
        os.close(stdout)
        self.text = {self.screen: "", self.stdout: ""}

    def _read(self, seconds, until=None):
        """Read both terminals together: macOS holds an exiting child until its output is read."""
        deadline = monotonic() + seconds
        with selectors.DefaultSelector() as ready:
            for fd in self.text:
                ready.register(fd, selectors.EVENT_READ)
            while ready.get_map() and (until is None or until not in self.text[self.screen]):
                found = ready.select(max(0, deadline - monotonic()))
                assert found, f"no more output after {self.text!r}"
                for key, _ in found:
                    try:
                        data = os.read(key.fd, 4096)
                    except OSError:  # Linux reports a closed terminal as an error.
                        data = b""
                    if not data:
                        ready.unregister(key.fd)
                    self.text[key.fd] += data.decode()

    @property
    def shown(self):
        return self.text[self.screen]

    def until_prompt(self):
        self._read(15, _PROMPT)
        assert self.shown.endswith(_PROMPT), self.text
        return self.shown

    def press(self, keys):
        os.write(self.screen, keys)

    def finish(self):
        self._read(15)
        _, err = self.child.communicate(timeout=10)
        return self.child.returncode, self.text[self.stdout].replace("\r\n", "\n"), err.decode()

    def close(self):
        if self.child.poll() is None:
            self.child.kill()
            self.child.wait(timeout=5)
        self.child.stderr.close()
        os.close(self.screen)
        os.close(self.stdout)


@pytest.fixture
def approve(http_board, monkeypatch):
    queued, windows = [], []
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda _: True))
    monkeypatch.setattr(PickupRuntime, "enqueue_handshake", lambda _runtime, job: queued.append(job) or True)
    Paths().save_owner_token(http_board.tokens[OWNER])
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute("INSERT OR REPLACE INTO board_control(singleton,channel) VALUES (1,?)", (CHANNEL,))

    def start(*args):
        windows.append(_Window(*args))
        return windows[-1]

    yield http_board, queued, start
    for window in windows:
        window.close()


def _handle(board, agent):
    return board.tokens[agent].split("@", 1)[1].split(".", 1)[0]


def _enable(board, agent=BUILDER, method="codex_queue", thread=_THREAD):
    with closing(Store(board.database, clock=board.clock)) as store, store._write() as now:
        store_wake.enable(store._db, agent, _handle(board, agent), thread, now, method=method)


def _wake(board, agent=BUILDER):
    with closing(sqlite3.connect(board.database)) as db:
        return db.execute("SELECT state,approved_by FROM wake_targets WHERE agent=?", (agent,)).fetchone()


@pytest.mark.parametrize("as_json", [False, True])
def test_typing_the_name_approves_the_request_on_screen(approve, as_json):
    board, queued, start = approve
    _enable(board)
    board.clock.advance(150)
    window = start(*(["--json"] if as_json else []), "wake", "approve", BUILDER.upper())
    shown = window.until_prompt()
    for part in (BUILDER, "codex", "Codex chat …89ab", CHANNEL, "2 minutes", _APPEARS):
        assert part in shown
    assert _wake(board) == ("pending", None)

    window.press(f"{BUILDER}\n".encode())
    status, out, err = window.finish()
    assert (status, err) == (0, "")
    if as_json:
        assert json.loads(out) == {"agent": BUILDER, "state": "approved", "handshake": "queued"}
    else:
        assert out == f"wake approved for {BUILDER}; handshake queued\n"
    assert _wake(board) == ("approved", OWNER) and len(queued) == 1
    for secret in (_THREAD, _handle(board, BUILDER), board.tokens[OWNER], queued[0].nonce):
        assert secret not in window.shown + out + err


def test_a_claude_terminal_request_has_no_typed_message_warning(approve):
    board, _, start = approve
    _enable(board, REVIEWER, "claude_channel")
    window = start("wake", "approve", REVIEWER)
    shown = window.until_prompt()
    assert "Claude terminal" in shown and _APPEARS not in shown and "89ab" not in shown
    window.press(f"{REVIEWER}\n".encode())
    assert window.finish()[0] == 0
    assert _wake(board, REVIEWER) == ("approved", OWNER)


@pytest.mark.parametrize("keys", [
    b"yes\n", b"\n", f"{BUILDER} \n".encode(), f"{BUILDER.upper()}\n".encode(), f"{BUILDER}-2\n".encode(), "ünïcode\n".encode(),
    b"\x04", f"{BUILDER}\x04\x04".encode(), b"\x03",
], ids=["wrong", "empty", "trailing space", "upper case", "longer", "not ascii", "end of input", "name without return", "interrupt"])
@pytest.mark.parametrize("as_json", [False, True])
def test_any_other_answer_approves_nothing(approve, keys, as_json):
    board, queued, start = approve
    _enable(board)
    window = start(*(["--json"] if as_json else []), "wake", "approve", BUILDER)
    window.until_prompt()
    window.press(keys)
    status, out, err = window.finish()
    assert status == 3 and out == ""
    message = json.loads(err)["message"] if as_json else err
    assert message.startswith("wake_not_confirmed ") and "Nothing was approved" in message
    assert _wake(board) == ("pending", None) and queued == []


def test_keys_typed_before_the_prompt_do_not_answer_it(approve):
    board, queued, start = approve
    _enable(board)
    window = start("wake", "approve", BUILDER)
    window.press(f"{BUILDER}\n".encode())
    window.until_prompt()
    window.press(b"\n")
    assert window.finish()[0] == 3
    assert _wake(board) == ("pending", None) and queued == []


@pytest.mark.parametrize("change", ["replaced", "approved by the lead"])
def test_a_request_changed_during_the_prompt_is_refused(approve, change):
    board, queued, start = approve
    _enable(board)
    window = start("wake", "approve", BUILDER)
    window.until_prompt()
    if change == "replaced":
        _enable(board, thread=_NEXT_THREAD)
    else:
        board.ok("POST", "/wake/approve", as_agent=COORDINATOR, body={"agent": BUILDER})
    before, jobs = _wake(board), list(queued)
    window.press(f"{BUILDER}\n".encode())
    status, out, err = window.finish()
    assert (status, out) == (3, "") and err.startswith("wake_request_changed ")
    assert _wake(board) == before and queued == jobs


def test_nothing_pending_says_so_without_a_prompt(approve):
    _, _, start = approve
    window = start("wake", "approve", BUILDER)
    status, out, err = window.finish()
    assert (status, out) == (3, "") and err.startswith("wake_not_pending ")
    assert _PROMPT not in window.shown


def test_a_shell_without_a_controlling_terminal_cannot_answer(approve):
    board, queued, start = approve
    _enable(board)
    window = start("--detached", "wake", "approve", BUILDER)
    status, out, err = window.finish()
    assert (status, out) == (3, "") and err.startswith("owner_terminal_only")
    assert _wake(board) == ("pending", None) and queued == []


@pytest.mark.parametrize("marker", [*cli_lifecycle.AGENT_MARKERS[:-1], None])
def test_an_agent_window_or_a_script_is_refused_before_any_request(monkeypatch, capsys, marker):
    """``None`` is a shell without a terminal; ``BOARD_AS`` selects a window and is covered below."""
    if marker is not None:
        monkeypatch.setenv(marker, "1")
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: marker is not None)
    monkeypatch.setattr(Paths, "owner_token", lambda _: pytest.fail("read the owner proof"))
    monkeypatch.setattr(Client, "request", lambda *_, **__: pytest.fail("sent a request"))
    monkeypatch.setattr(sys, "argv", ["board", "wake", "approve", BUILDER])
    assert cli.main() == 3
    err = capsys.readouterr().err
    assert err.startswith("owner_terminal_only") and "board wake approve NAME" in err


@pytest.mark.parametrize("flag", [False, True])
def test_a_selected_window_always_takes_the_agent_path(http_board, monkeypatch, capsys, flag):
    """An unauthorized agent keeps its refusal even in the owner's terminal."""
    _enable(http_board)
    selector = http_board.tokens[REVIEWER].split(".", 1)[0]
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(Paths, "owner_token", lambda _: pytest.fail("read the owner proof"))
    monkeypatch.setattr(cli_owner, "typed_answer", lambda _: pytest.fail("asked the owner"))
    if not flag:
        monkeypatch.setenv("BOARD_AS", selector)
    monkeypatch.setattr(sys, "argv", ["board", *(["--as", selector] if flag else []), "wake", "approve", BUILDER])
    assert cli.main() == 3
    assert capsys.readouterr().err == (
        "not_allowed: This agent cannot approve wake requests. Fix: The owner runs board wake approve NAME in their own terminal.\n")
    assert _wake(http_board) == ("pending", None)


def test_there_is_no_flag_to_skip_the_prompt(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["board", "wake", "approve", BUILDER, "--yes"])
    with pytest.raises(SystemExit) as refused:
        cli.main()
    assert refused.value.code == 2 and capsys.readouterr().out == ""


@pytest.mark.parametrize("lead", [COORDINATOR, None])
@pytest.mark.parametrize("action", ["enable", "show"])
def test_pending_texts_name_the_owner_command(lead, action):
    phase = {"state": "pending"} if action == "enable" else {"wake": "pending", "parent_route": None}
    route = {"approval_lead": lead} if lead else {}
    view = {"agent": BUILDER, "thread": "…89ab", "handshake": None, "control_channel": CHANNEL, **phase, **route}
    line, _ = cli_pickup._wake_format(action, view)
    assert f"The owner can run board wake approve {BUILDER} in their own terminal." in line
