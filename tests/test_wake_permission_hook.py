"""The Claude permission hook reaches the board quietly and only for its own binding."""

from contextlib import closing
from io import BytesIO, TextIOWrapper
import json
import logging
import os
import shlex
import sqlite3
import subprocess
import sys

import pytest

from conftest import BUILDER, COORDINATOR, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401

from agent_board import cli, wake_claude
from agent_board.client import Client
from agent_board.errors import NotAllowed
from agent_board.paths import Paths
from agent_board.store_identity import Session

BINDING = "01c4b2ed-2aff-42f5-b62c-6392f400aa81"
OTHER_BINDING = "02c4b2ed-2aff-42f5-b62c-6392f400aa82"
SELECTOR = "claude-reviewer@123abc"
FAKE_SESSION = Session("claude-reviewer", "123abc", "9" * 64)
SENTINEL = "PROMPT-TEXT-SENTINEL-7f3a /private/path rm -rf"
HOOK_INPUT = json.dumps({
    "session_id": "abc123", "transcript_path": f"/{SENTINEL}.jsonl", "cwd": f"/{SENTINEL}",
    "hook_event_name": "Notification", "message": f"Claude needs your permission to use Bash: {SENTINEL}",
    "notification_type": "permission_prompt",
})


def _hook(monkeypatch, args, stdin=HOOK_INPUT):
    monkeypatch.setattr(sys, "argv", ["board", *args])
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(stdin.encode())))
    return cli.main()


def test_setup_adds_quiet_permission_hooks_to_the_printed_launch(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["board", "--as", SELECTOR, "wake", "channel-setup", "--json"])
    assert cli.main() == 0
    result = json.loads(capsys.readouterr().out)
    binding = result["binding"]
    launch = shlex.split(result["launch"])
    settings = json.loads(launch[launch.index("--settings") + 1])
    assert settings == result["settings"]
    assert set(settings) == {"hooks"}  # No permission rules or other keys are added.
    hooks = settings["hooks"]
    assert set(hooks) == {"Notification", "Stop", "StopFailure", "Interrupt"}
    (notify,), (stop,), (failure,), (interrupt,) = (hooks[name] for name in ("Notification", "Stop", "StopFailure", "Interrupt"))
    assert notify["matcher"] == "permission_prompt"
    assert all("matcher" not in entry for entry in (stop, failure, interrupt))
    base = ["board", "--as", SELECTOR, "wake", "permission", "--binding", binding]
    for entry, extra in ((notify, []), (stop, ["--clear"]), (failure, ["--clear"]), (interrupt, ["--clear"])):
        (hook,) = entry["hooks"]
        assert hook["type"] == "command" and 0 < hook["timeout"] <= 10
        command = shlex.split(hook["command"])
        assert command == [*base, *extra, ">/dev/null", "2>&1", "||", "true"]


def test_hook_sends_only_the_binding_and_kind_and_never_prints(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)
    def request(self, method, path, *, deadline=None, **fields):
        calls.append((method, path, fields))  # The deadline bounds the local call and is not sent.
        return {}

    monkeypatch.setattr(Client, "request", request)
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING]) == 0
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING, "--clear"]) == 0
    assert calls == [
        ("POST", "/wake/permission", {"binding": BINDING, "state": "waiting"}),
        ("POST", "/wake/permission", {"binding": BINDING, "state": "clear"}),
    ]
    output = capsys.readouterr()
    assert output.out == output.err == ""


@pytest.mark.parametrize("failure", [NotAllowed(), ConnectionRefusedError(), FileNotFoundError()])
def test_hook_failure_exits_zero_without_output(monkeypatch, capsys, failure):
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)

    def fail(*_args, **_fields):
        raise failure

    monkeypatch.setattr(Client, "request", fail)
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING]) == 0
    output = capsys.readouterr()
    assert output.out == output.err == ""


@pytest.mark.parametrize("args", [
    ["wake", "permission", "--binding", BINDING],                     # no explicit selector
    ["--as", "other; echo hi@123abc", "wake", "permission", "--binding", BINDING],
])
def test_hook_without_a_usable_selector_is_silent_and_sends_nothing(monkeypatch, capsys, args):
    monkeypatch.setenv("BOARD_AS", SELECTOR)
    monkeypatch.setattr(Client, "request", lambda *_a, **_k: pytest.fail("nothing may be sent"))
    assert _hook(monkeypatch, args) == 0
    output = capsys.readouterr()
    assert output.out == output.err == ""


def test_hook_without_local_credentials_is_silent(monkeypatch, capsys):
    def missing(*_args):
        raise FileNotFoundError()

    monkeypatch.setattr(Paths, "read_session", missing)
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING]) == 0
    output = capsys.readouterr()
    assert output.out == output.err == ""


def _bind(board, agent=REVIEWER, binding=BINDING):
    with closing(sqlite3.connect(board.database)) as db, db:
        handle = db.execute("SELECT handle FROM sessions WHERE name=? AND ended_at IS NULL", (agent,)).fetchone()[0]
        db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,
               generation_floor,channel,repo_id,expires_at)
               SELECT ?,'claude_channel',?,'verified',?,100,1,1,channel,repo_id,?
               FROM channels WHERE channel=?
               ON CONFLICT(agent) DO UPDATE SET method=excluded.method,thread_uuid=excluded.thread_uuid,
               state=excluded.state,session_handle=excluded.session_handle,generation=1,generation_floor=1,
               channel=excluded.channel,repo_id=excluded.repo_id,expires_at=excluded.expires_at""",
            (agent, binding, handle, board.clock.now() + 3600, CHANNEL),
        )
        return handle


def _held(board, agent=REVIEWER):
    with closing(sqlite3.connect(board.database)) as db:
        row = db.execute("SELECT state FROM wake_dispatch WHERE agent=?", (agent,)).fetchone()
    return None if row is None else row[0]


def _dump(board):
    with closing(sqlite3.connect(board.database)) as db:
        return "\n".join(db.iterdump())


def test_route_marks_the_callers_binding_and_status_shows_it(http_board):
    _bind(http_board)
    reply = http_board.ok("POST", "/wake/permission", as_agent=REVIEWER, body={"binding": BINDING})
    assert reply == {"agent": REVIEWER, "state": "waiting"}
    assert _held(http_board) == "needs_permission"
    assert http_board.ok("GET", "/wake", as_agent=REVIEWER)["delivery_state"] == "needs permission"
    view = http_board.ok("GET", f"/wake?agent={REVIEWER}", as_agent=COORDINATOR)
    assert view["delivery_state"] == "needs permission"
    reply = http_board.ok("POST", "/wake/permission", as_agent=REVIEWER, body={"binding": BINDING, "state": "clear"})
    assert reply == {"agent": REVIEWER, "state": "clear"}
    assert _held(http_board) == "idle"


def test_route_refuses_another_agents_binding_and_stores_no_content(http_board, caplog):
    _bind(http_board)
    caplog.set_level(logging.DEBUG)
    for caller, body in [
        (COORDINATOR, {"binding": BINDING}),           # someone else's binding
        (BUILDER, {"binding": BINDING}),
        (REVIEWER, {"binding": OTHER_BINDING}),         # not this chat's binding
        (REVIEWER, {"binding": SENTINEL}),
    ]:
        assert http_board.call("POST", "/wake/permission", as_agent=caller, body=body).status == 403
    for body in ({"binding": BINDING, "state": "maybe"}, {"binding": BINDING, "message": SENTINEL}, {}):
        assert http_board.call("POST", "/wake/permission", as_agent=REVIEWER, body=body).status == 400
    assert _held(http_board) is None
    assert SENTINEL not in caplog.text and SENTINEL not in _dump(http_board)


def test_real_hook_command_marks_the_board_without_content(http_board, monkeypatch, capsys, caplog):
    handle = _bind(http_board)
    caplog.set_level(logging.DEBUG)
    selector = f"{REVIEWER}@{handle}"
    assert _hook(monkeypatch, ["--as", selector, "wake", "permission", "--binding", BINDING]) == 0
    assert _held(http_board) == "needs_permission"
    assert _hook(monkeypatch, ["--as", selector, "wake", "permission", "--binding", BINDING, "--clear"]) == 0
    assert _held(http_board) == "idle"
    assert _hook(monkeypatch, ["--as", selector, "wake", "permission", "--binding", OTHER_BINDING]) == 0
    assert _held(http_board) == "idle"
    output = capsys.readouterr()
    assert output.out == output.err == ""
    assert SENTINEL not in caplog.text and SENTINEL not in _dump(http_board)


def test_printed_hook_command_is_silent_and_succeeds_in_a_shell_even_if_board_fails(tmp_path):
    result, _ = wake_claude.setup(SELECTOR)
    stub = tmp_path / "bin" / "board"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\necho refused; echo broken >&2; exit 2\n")
    stub.chmod(0o700)
    env = {**os.environ, "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}"}
    for event in ("Notification", "Stop", "StopFailure", "Interrupt"):
        command = result["settings"]["hooks"][event][0]["hooks"][0]["command"]
        done = subprocess.run(["/bin/sh", "-c", command], input=HOOK_INPUT, capture_output=True, text=True, env=env,
                              timeout=10, check=False)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_text_setup_also_prints_the_bare_hooks_block_to_merge_into_a_profile(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["board", "--as", SELECTOR, "wake", "channel-setup"])
    assert cli.main() == 0
    text = capsys.readouterr().out
    note = ("If you already launch Claude with your own --settings file, merge this hooks block into that file "
            "and drop the inline --settings flag. The hooks carry this launch's binding id, "
            "so a profile with them merged in goes stale at the next channel-setup:")
    head, _, tail = text.partition(note + "\n")
    assert tail, text
    launch = shlex.split(head.splitlines()[0])
    assert json.loads(tail) == json.loads(launch[launch.index("--settings") + 1])


def test_hook_request_has_a_short_deadline(monkeypatch):
    from time import monotonic

    seen = []
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)

    def request(self, method, path, *, deadline=None, **fields):
        seen.append(None if deadline is None else deadline - monotonic())
        return {}

    monkeypatch.setattr(Client, "request", request)
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING]) == 0
    (left,) = seen
    assert left is not None and 0 < left <= 3


@pytest.mark.parametrize(("env", "binding"), [
    ("other-reviewer@123abc", BINDING),          # BOARD_AS names another window
    (None, "not-a-uuid"),
    (None, BINDING.upper()),
])
def test_hook_refuses_a_mismatched_window_or_malformed_binding_before_sending(monkeypatch, capsys, env, binding):
    if env is not None:
        monkeypatch.setenv("BOARD_AS", env)
    monkeypatch.setattr(Paths, "read_session", lambda *_: FAKE_SESSION)
    monkeypatch.setattr(Client, "request", lambda *_a, **_k: pytest.fail("nothing may be sent"))
    assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", binding]) == 0
    output = capsys.readouterr()
    assert output.out == output.err == ""


def test_route_refuses_an_empty_state(http_board):
    _bind(http_board)
    assert http_board.call("POST", "/wake/permission", as_agent=REVIEWER, body={"binding": BINDING, "state": ""}).status == 400
    assert _held(http_board) is None


def test_hook_gives_up_quickly_on_a_board_that_never_answers(monkeypatch, capsys):
    import socket
    from time import monotonic

    paths = Paths()
    paths.save_session(FAKE_SESSION)
    paths.socket.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as hung:
        hung.bind(str(paths.socket))
        hung.listen(8)  # Accepts connections in the backlog and never replies.
        started = monotonic()
        assert _hook(monkeypatch, ["--as", SELECTOR, "wake", "permission", "--binding", BINDING, "--clear"]) == 0
        elapsed = monotonic() - started
    assert elapsed < 4
    output = capsys.readouterr()
    assert output.out == output.err == ""
