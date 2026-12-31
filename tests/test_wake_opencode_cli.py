"""``board wake`` for an OpenCode chat: what is sent, what is printed, and which chat a shell belongs to."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_board import cli, cli_lifecycle, cli_opencode, cli_owner
from agent_board.client import Client
from agent_board.paths import Paths
from agent_board.window import KindMismatch, detect_window
from conftest import BUILDER, OWNER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_wake_opencode_binding import CHAT, NAME, OTHER_CHAT, TITLE, _enable, _row, _session, desk  # noqa: F401

_AGAIN = "board wake enable --codex-thread UUID (Claude Code: --claude-channel UUID; OpenCode: --opencode)"
_CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "aaaaaaaa-1111-2222-3333-444444444444"}


@pytest.fixture
def shell(desk, monkeypatch, capsys):  # noqa: F811
    """Run one command as the OpenCode agent's shell does."""
    desk.host.pid = os.getppid()
    Paths().save_session(_session(desk.board, NAME))
    Paths().save_owner_token(desk.board.tokens[OWNER])
    monkeypatch.setenv("OPENCODE_SESSION_ID", CHAT)
    selector = desk.board.tokens[NAME].split(".", 1)[0]

    def run(*arguments, selected=True):
        monkeypatch.setattr(sys, "argv", ["board", *(["--as", selector] if selected else []), *arguments])
        status = cli.main()
        out, err = capsys.readouterr()
        return status, out, err

    return run


@pytest.fixture
def owner(shell, monkeypatch):
    """Run ``wake approve`` as the owner does, with the given answer to the question."""
    def approve(answer=NAME):
        asked = []
        monkeypatch.delenv("OPENCODE_SESSION_ID")
        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
        monkeypatch.setattr(cli_owner, "typed_answer", lambda text: asked.append(text) or answer)
        return (*shell("wake", "approve", NAME, selected=False), "".join(asked))

    return approve


def test_enable_names_the_chat_and_the_owner_command(shell, desk):  # noqa: F811
    status, out, err = shell("wake", "enable", "--opencode")
    assert (status, err) == (0, "")
    assert out == (
        f"wake pending approval for {NAME} (OpenCode chat …ab12)\n"
        "This chat ends in ab12. Show your owner these four characters.\n"
        f"The owner runs board wake approve {NAME} in their own terminal.\n"
    )
    assert _row(desk.board)[0][2] == CHAT
    status, out, _ = shell("wake", "show")
    assert status == 0 and f"{NAME} wake pending (OpenCode chat …ab12)" in out
    assert f"The owner runs board wake approve {NAME} in their own terminal." in out and CHAT not in out


@pytest.mark.parametrize("value", [None, "", "ses_short", "11111111-2222-3333-4444-5555555589ab"])
def test_a_shell_without_a_chat_id_sends_nothing(shell, desk, monkeypatch, value):  # noqa: F811
    monkeypatch.delenv("OPENCODE_SESSION_ID")
    if value is not None:
        monkeypatch.setenv("OPENCODE_SESSION_ID", value)
    monkeypatch.setattr(Client, "request", lambda *_, **__: pytest.fail("sent a request"))
    status, out, err = shell("wake", "enable", "--opencode")
    assert (status, out) == (3, "")
    assert err == ("invalid_transition: This shell has no OpenCode chat id. "
                   "Fix: Run this command from the OpenCode chat itself.\n")


@pytest.mark.parametrize(("change", "text"), [
    ({"pid": 10**9}, "This chat runs in its own private OpenCode server, which the board cannot reach. "
                 "Fix: Reopen it without --standalone, then enable again."),
    ({"sub_agent": True}, "This is a sub-agent's chat. Fix: Enable wake from the main chat."),
    ({"folder": "/"}, "This chat works in another project than your channel. "
                      "Fix: Open a chat in the channel's project and enable there."),
    ({"reason": "opencode_stopped"}, "OpenCode is not running, so the board cannot tell which chat this is. "
                                     "Fix: Open OpenCode and run this again."),
])
def test_a_refused_enable_says_what_to_do(shell, desk, change, text):  # noqa: F811
    for name, value in change.items():
        setattr(desk.host, name, value)
    assert shell("wake", "enable", "--opencode") == (3, "", f"invalid_transition: {text}\n")


def test_the_owner_reads_the_whole_question(shell, desk, owner):  # noqa: F811
    shell("wake", "enable", "--opencode")
    desk.board.clock.advance(150)
    status, out, err, asked = owner()
    assert (status, err) == (0, "")
    assert out == f"wake approved for {NAME}; handshake queued\n"
    assert asked == (
        f"Wake request from {NAME}\n  Tool: opencode\n"
        f'  Wakes: OpenCode chat "{TITLE}" (…ab12)\n  Folder: {desk.host.folder}\n  Channels: {CHANNEL}\n  Waiting: 2 minutes\n'
        "Check that this is the chat you mean.\n"
        "Notices appear in it labelled Agent Board. Each one can start a paid model turn,\n"
        "also when no OpenCode window is open.\n"
        "WARNING: OpenCode runs every command without asking, unless you set its permissions.\n"
        "A woken chat then works alone with full rights on this Mac.\n"
        f"Type {NAME} to approve: "
    )


def test_a_title_cannot_pretend_to_be_another_chat(shell, desk, owner):  # noqa: F811
    shell("wake", "enable", "--opencode")
    desk.host.title = 'Harmless" (…zz99)\n  Folder: /elsewhere'
    asked = owner()[3]
    assert """  Wakes: OpenCode chat "Harmless' (…zz99)  Folder: /elsewhere" (…ab12)\n""" in asked
    assert asked.count("\n  Folder: ") == 1


def test_the_owner_hears_that_opencode_is_closed(shell, desk, owner):  # noqa: F811
    shell("wake", "enable", "--opencode")
    desk.host.reason = "opencode_stopped"
    status, out, err, asked = owner()
    assert (status, out, asked) == (3, "", "")
    assert err == ("invalid_transition: OpenCode is not running, so the board cannot tell which chat this is. "
                   "Fix: Open OpenCode and run this again.\n")


def test_any_other_answer_approves_nothing(shell, desk, owner):  # noqa: F811
    shell("wake", "enable", "--opencode")
    status, out, err, _ = owner("yes")
    assert (status, out) == (3, "") and err.startswith("wake_not_confirmed")
    assert _row(desk.board)[0][3] == "pending"


def test_a_lead_is_sent_to_the_owner(desk, shell, monkeypatch, capsys):  # noqa: F811
    from conftest import COORDINATOR

    shell("wake", "enable", "--opencode")
    lead = desk.board.tokens[COORDINATOR].split(".", 1)[0]
    monkeypatch.delenv("OPENCODE_SESSION_ID")
    monkeypatch.setattr(sys, "argv", ["board", "--as", lead, "wake", "approve", NAME])
    assert cli.main() == 3
    assert capsys.readouterr().err == (
        "not_allowed: Only the owner can approve an OpenCode chat, because only the owner can recognise it. "
        "Fix: The owner runs board wake approve NAME in their own terminal.\n")


def test_confirm_says_which_chat_it_runs_in(shell, desk, owner, monkeypatch):  # noqa: F811
    shell("wake", "enable", "--opencode")
    owner()
    monkeypatch.setenv("OPENCODE_SESSION_ID", CHAT)
    assert shell("wake", "confirm", desk.queued[-1].nonce) == (0, f"wake verified for {NAME}\n", "")


def test_confirm_in_another_chat_fails_and_names_the_way_back(shell, desk, owner, monkeypatch):  # noqa: F811
    shell("wake", "enable", "--opencode")
    owner()
    monkeypatch.setenv("OPENCODE_SESSION_ID", OTHER_CHAT)
    assert shell("wake", "confirm", desk.queued[-1].nonce) == (1, f"wake confirm failed; request wake again with {_AGAIN}\n", "")


def test_a_codex_enable_sends_what_it_sent_before(shell, monkeypatch):
    sent = []
    monkeypatch.setattr(Client, "request", lambda _self, method, path, **fields: sent.append((method, path, fields)) or {
        "agent": BUILDER, "state": "pending", "handshake": None, "thread": "…89ab"})
    status, out, _ = shell("wake", "enable", "--codex-thread", "11111111-2222-3333-4444-5555555589ab")
    assert (status, out) == (0, f"wake pending approval for {BUILDER} (codex thread …89ab)\n")
    assert sent == [("POST", "/wake/enable", {"codex_thread": "11111111-2222-3333-4444-5555555589ab"})]


def test_only_one_kind_of_chat_can_be_named(shell):
    with pytest.raises(SystemExit) as stopped:
        shell("wake", "enable", "--opencode", "--codex-thread", "11111111-2222-3333-4444-5555555589ab")
    assert stopped.value.code == 2


# The programs above the command.

def test_the_programs_above_a_command_are_found() -> None:
    script = "from agent_board.cli_opencode import process_ids; print(*process_ids())"
    source = str(Path(cli.__file__).resolve().parents[1])
    shown = subprocess.run(["/bin/sh", "-c", f"'{sys.executable}' -c '{script}'; true"], env={**os.environ, "PYTHONPATH": source},
                           capture_output=True, text=True, check=True).stdout
    found = [int(value) for value in shown.split()]
    assert os.getpid() in found[:3] and 1 <= len(found) <= 8 and 1 not in found


def test_without_a_process_list_the_direct_parent_is_sent(monkeypatch) -> None:
    def broken(*_: object, **__: object) -> None:
        raise OSError

    monkeypatch.setattr(subprocess, "run", broken)
    assert cli_opencode.process_ids() == [os.getppid()]


# Which tool a shell belongs to.

def test_an_opencode_shell_is_recognised() -> None:
    info = detect_window({"OPENCODE_SESSION_ID": CHAT})
    assert (info.kind, info.eligible, info.ambiguous) == ("opencode", False, False)
    assert info.key is not None and CHAT not in info.key
    with pytest.raises(KindMismatch):
        detect_window({"OPENCODE_SESSION_ID": CHAT}, "codex")


@pytest.mark.parametrize(("inner", "kind"), [(_CLAUDE, "claude"), ({"CODEX_THREAD_ID": "t"}, "codex"), ({"CURSOR_AGENT": "1"}, "cursor")])
def test_a_chat_started_from_an_opencode_shell_stays_what_it_is(inner, kind) -> None:
    for requested in (None, kind):
        assert detect_window({**inner, "OPENCODE_SESSION_ID": CHAT}, requested) == detect_window(inner, requested)


def test_opencode_started_from_a_claude_shell_can_say_so() -> None:
    info = detect_window({**_CLAUDE, "OPENCODE_SESSION_ID": CHAT}, "opencode")
    assert (info.kind, info.key, info.ambiguous) == ("opencode", None, True)


def test_enable_goes_by_the_agent_and_not_by_the_host_markers(shell, desk, monkeypatch):  # noqa: F811
    for name, value in _CLAUDE.items():
        monkeypatch.setenv(name, value)
    status, out, err = shell("wake", "enable", "--opencode")
    assert (status, err) == (0, "") and "…ab12" in out


def test_an_opencode_shell_is_never_the_owner(monkeypatch) -> None:
    for name in cli_lifecycle.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    assert cli_lifecycle.owner_terminal()
    monkeypatch.setenv("OPENCODE_SESSION_ID", CHAT)
    assert not cli_lifecycle.owner_terminal()


def test_every_reason_the_board_gives_has_a_text() -> None:
    from typing import get_args

    from agent_board.errors import error_reason, why_line
    from agent_board.wake_opencode import Reason

    for reason in get_args(Reason):
        assert error_reason("invalid_transition", reason) == reason
        assert why_line("invalid_transition", reason)
    text = json.dumps([why_line("invalid_transition", reason) for reason in get_args(Reason)])
    assert "interrupted" not in text and "Stop" not in text
