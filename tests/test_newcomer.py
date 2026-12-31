"""What a first-time user meets: a taken port, the second day, a stopped board, an overlap, and the removal order."""

from contextlib import closing
from pathlib import Path
import socket
import sqlite3
import subprocess
from uuid import UUID

import pytest

import test_wake_join_claude as wake_claude_tests

from agent_board import cli_errors, cli_lifecycle
from agent_board.cli_parser import parser
from agent_board.client import Unreachable
from agent_board.errors import BoardError
from agent_board.paths import Paths
from agent_board.store import Store
from agent_board.store_schema import SCHEMA_VERSION
from conftest import BUILDER, COORDINATOR, OBSERVER
from helpers_server import CHANNEL, http_board  # noqa: F401  (fixture)
from test_cli import cli  # noqa: F401  (fixture)
from test_wake_join_claude import board as live_board  # noqa: F401  (fixture)
from test_up_owner import browser, no_agent_markers, run_cli  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
_SERVE_ON = """
import sys
from agent_board import cli_lifecycle

serve = cli_lifecycle.serve
cli_lifecycle.DEFAULT_PORT = {port}
cli_lifecycle.serve = lambda db, **fields: serve(db, port={port}, **fields)
sys.exit(cli_lifecycle._detached())
"""


_FAIL = """
import sys
from agent_board import cli_lifecycle
from agent_board.errors import BoardRunning, MigrationFailed, SchemaOld, SocketPathTooLong
from agent_board.paths import LocalFiles, OwnerFilePermissions

def fail(*args, **kwargs):
    {failure}

cli_lifecycle.serve = fail
sys.exit(cli_lifecycle._detached())
"""


def _child(monkeypatch, failure):
    original = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda args, *positional, **values: original(
        [*args[:-2], "-c", _FAIL.format(failure=failure)], *positional, **values))


def test_up_names_a_taken_port_and_the_way_out(monkeypatch, browser):  # noqa: F811
    original, children = subprocess.Popen, []
    with closing(socket.socket()) as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]

        def spawn(args, *positional, **values):
            children.append(original([*args[:-2], "-c", _SERVE_ON.format(port=port)], *positional, **values))
            return children[-1]

        monkeypatch.setattr(subprocess, "Popen", spawn)
        monkeypatch.setattr(cli_lifecycle, "DEFAULT_PORT", port, raising=False)
        status, out, err = run_cli(monkeypatch, "up", tty=True)
    line = (f"port_in_use: Another program uses port {port}. Fix: Run board serve --port N with a free port in its own "
            "terminal and keep it open. Then run board open in a second terminal.\n")
    assert (status, out, err) == (3, "", line) and browser == []
    assert len(children) == 1 and children[0].poll() is not None
    logged = "".join(path.read_text() for path in Paths().state.glob("*.log"))
    assert line in logged and "local_files" not in logged


def test_up_says_that_the_database_is_from_a_later_version(monkeypatch, browser):  # noqa: F811
    paths = Paths()
    paths.prepare_home()
    with closing(sqlite3.connect(paths.db)) as db:
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    assert run_cli(monkeypatch, "up", tty=True) == (
        3, "", "schema_new Start the board with a version that supports this database.\n")
    assert "schema_new" in paths.logfile.read_text() and browser == []


def test_up_never_suggests_a_fresh_database_for_an_old_one(monkeypatch, browser):  # noqa: F811
    paths = Paths()
    paths.prepare_home()
    with closing(sqlite3.connect(paths.db)) as db:
        db.execute("PRAGMA user_version=1")
    before = paths.db.read_bytes()
    assert run_cli(monkeypatch, "up", tty=True) == (3, "", (
        "schema_old This version cannot upgrade the board's database, and nothing in it changed. "
        "Keep the file and use the Agent Board version that last opened it.\n"))
    assert paths.db.read_bytes() == before


@pytest.mark.parametrize("error", ["SchemaOld", "MigrationFailed", "SocketPathTooLong", "LocalFiles", "OwnerFilePermissions", "OSError"])
def test_up_passes_on_a_known_startup_reason(monkeypatch, browser, error):  # noqa: F811
    _child(monkeypatch, f"raise {error}('PRIVATE-DETAIL')")
    status, out, err = run_cli(monkeypatch, "up", tty=True)
    code = "local_files" if error == "OSError" else getattr(cli_lifecycle, error).code
    assert (status, out) == (3, "") and err.startswith(code + " ") and "PRIVATE" not in err


@pytest.mark.parametrize("failure", ["raise RuntimeError('PRIVATE-DETAIL')", "raise BoardRunning()"])
def test_up_names_the_log_for_any_other_failed_start(monkeypatch, browser, failure):  # noqa: F811
    monkeypatch.setattr(cli_lifecycle, "OWNER_READY_SECONDS", 1.5)
    _child(monkeypatch, failure)
    assert run_cli(monkeypatch, "up", tty=True) == (
        3, "", f"unreachable: The board did not start. Fix: Read the last lines of {Paths().logfile.absolute()}.\n")


def test_foreground_serve_names_the_taken_port(cli, http_board):  # noqa: F811
    port = http_board.origin.rsplit(":", 1)[1]
    refused = cli.call(None, "serve", "--port", port, extra={"BOARD_STATE": cli.env["BOARD_STATE"] + "/other"})
    assert refused.returncode == 3 and f"Another program uses port {port}." in refused.stderr


def _control(store):
    store._db.execute("INSERT OR REPLACE INTO board_control(singleton, channel) VALUES (1, ?)", (CHANNEL,))
    return store._db.execute("SELECT generation FROM channels WHERE channel=?", (CHANNEL,)).fetchone()[0]


def _refusal(call, *args, **values):
    with pytest.raises(BoardError) as refused:
        call(*args, **values)
    return refused.value


def test_a_new_chat_is_told_how_to_go_on_as_lead(board):
    generation = _control(board.store)
    taken = _refusal(board.store.lead_take, OBSERVER, CHANNEL)
    handover = _refusal(board.store.lead_take, OBSERVER, CHANNEL, replace=True, expect=f"{COORDINATOR}:{generation}")
    assert (taken.code, handover.code) == ("lead_taken", "not_allowed")
    for error in (taken, handover):
        line = cli_errors.fix_line(error, None)
        assert "still counts as active" in line and "Continue that chat." in line
        assert "board join NAME --resume HANDLE --kind KIND" in line and "new channel" in line
        assert "--replace" not in line


@pytest.fixture
def lead_board(live_board, cli):  # noqa: F811
    """A running board whose first channel is led by a chat, with its live wake registry."""
    board = live_board
    with closing(Store(board.http.database, clock=board.http.clock)) as store:
        board.generation = _control(store)
    board.cli = cli
    return board


def _tell_new_chat(lead):
    """Return what a new chat reads when it takes the lead, plainly and as a handover."""
    lines = {lead.cli.call(OBSERVER, "lead", "take", CHANNEL, *extra).stderr.partition(": ")[2]
             for extra in ((), ("--replace", "--expect", f"{COORDINATOR}:{lead.generation}"))}
    assert len(lines) == 1
    return lines.pop()


def _resume_lead(lead, kind):
    handle = wake_claude_tests._session(lead.http, COORDINATOR).handle
    return lead.cli.call(None, "join", COORDINATOR, "--resume", handle, "--kind", kind)


def _pin_codex(lead):
    handle = wake_claude_tests._session(lead.http, COORDINATOR).handle
    with closing(Store(lead.http.database, clock=lead.http.clock)) as store, store._write() as now:
        store._db.execute("UPDATE agents SET kind='codex' WHERE name=?", (COORDINATOR,))
        store._db.execute(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,approved_by,set_at,
               generation,generation_floor,channel,repo_id,expires_at)
               SELECT ?,'codex_queue',?,'verified',?,?,?,1,1,channel,repo_id,? FROM channels WHERE channel=?""",
            (COORDINATOR, str(UUID(int=7)), handle, COORDINATOR, now, now + 7200, CHANNEL),
        )


def test_without_wake_the_named_resume_makes_the_new_chat_the_lead(lead_board):
    line = _tell_new_chat(lead_board)
    assert "Fix: Continue that chat." in line and "board join NAME --resume HANDLE --kind KIND" in line

    resumed = _resume_lead(lead_board, "claude")

    assert resumed.returncode == 0, resumed.stderr
    selector = resumed.stdout.strip().removeprefix("board --as ").split()[0]
    taken = lead_board.cli.call(None, "--as", selector, "lead", "take", CHANNEL)
    assert taken.returncode == 0 and COORDINATOR in taken.stdout


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_with_wake_only_the_earlier_chat_is_named_and_it_still_leads(lead_board, kind):
    if kind == "claude":
        wake_claude_tests._connect(lead_board, COORDINATOR)
    else:
        _pin_codex(lead_board)
    line = _tell_new_chat(lead_board)
    assert "Fix: Continue that chat." in line and "new channel" in line and "--resume" not in line

    refused = _resume_lead(lead_board, kind)

    assert refused.returncode == 2 and "identity_conflict: pinned" in refused.stderr
    lead_board.cli.ok(COORDINATOR, "lead", "take", CHANNEL)


def test_a_lapsed_connector_names_the_resume_again(lead_board):
    wake_claude_tests._connect(lead_board, COORDINATOR)
    assert "--resume" not in _tell_new_chat(lead_board)
    lead_board.lease_clock.now += 3600
    assert "--resume" in _tell_new_chat(lead_board)
    assert _resume_lead(lead_board, "claude").returncode == 0


@pytest.mark.parametrize("place", ["nowhere", "here", "worktree"])
def test_the_guide_brings_the_working_branch_up_to_date(tmp_path, place):
    repo, other = tmp_path / "repo", tmp_path / "other"

    def git(*args, cwd=repo, ok=True):
        result = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                                cwd=cwd, capture_output=True, text=True, timeout=10)
        assert (result.returncode == 0) is ok, result.stderr
        return result.stdout

    repo.mkdir()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "one")
    git("branch", "demo-work")
    git("commit", "-q", "--allow-empty", "-m", "two")
    git("fetch", ".", "main:demo-work")
    git("switch", "demo-work")
    git("commit", "-q", "--allow-empty", "-m", "own")
    git("switch", "main")
    git("commit", "-q", "--allow-empty", "-m", "three")
    checkout = repo
    if place == "here":
        git("switch", "demo-work")
    elif place == "worktree":
        git("worktree", "add", "-q", str(other), "demo-work")
        git("switch", "demo-work", ok=False)
        checkout = next(Path(line.split()[0]) for line in git("worktree", "list").splitlines() if "[demo-work]" in line)
        assert checkout.name == "other"
    git("fetch", ".", "main:demo-work", ok=False)
    if place == "nowhere":
        assert "[demo-work]" not in git("worktree", "list")
        git("switch", "demo-work")
    git("merge", "--no-edit", "main", cwd=checkout)
    git("merge-base", "--is-ancestor", "main", "demo-work")
    guide = (ROOT / "docs/guide.md").read_text()
    assert "run `git worktree list`" in guide and "run `git merge main` in that folder" in guide


def test_an_opencode_lead_is_continued_only_from_its_own_chat(board):
    lead = board.store.join("opencode-lead", "opencode", channels=[CHANNEL], opencode_chat="ses_firstchat0001")
    role = board.store.lead_take(COORDINATOR, CHANNEL)
    board.store.lead_take(lead.name, CHANNEL, replace=True, expect=f"{COORDINATOR}:{role.generation}")
    generation = _control(board.store)
    taken = _refusal(board.store.lead_take, OBSERVER, CHANNEL)
    handover = _refusal(board.store.lead_take, OBSERVER, CHANNEL, replace=True, expect=f"{lead.name}:{generation}")
    assert (taken.code, handover.code) == ("lead_taken", "not_allowed")
    for error in (taken, handover):
        line = cli_errors.fix_line(error, None)
        assert "still counts as active" in line and "Continue that chat." in line and "Your owner then moves the agent" in line
        assert "board join NAME --resume HANDLE --kind opencode" in line and "--replace" not in line


def test_a_replaceable_lead_keeps_the_handover_hint(board):
    assert board.store._db.execute("SELECT channel FROM board_control").fetchone() is None
    assert "why" not in _refusal(board.store.lead_take, OBSERVER, CHANNEL).details


def test_the_lead_text_reaches_the_command_line(cli, http_board):  # noqa: F811
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        generation = _control(store)
    for extra in ((), ("--replace", "--expect", f"{COORDINATOR}:{generation}")):
        refused = cli.call(OBSERVER, "lead", "take", CHANNEL, *extra)
        assert refused.returncode == 3 and "still counts as active" in refused.stderr


@pytest.mark.parametrize("command", [["open"], ["down"], ["who"]])
@pytest.mark.parametrize("flags", [{"socket_refused": True}, {"socket_absent": True}])
def test_a_stopped_board_names_the_next_step(monkeypatch, command, flags):
    args = parser().parse_args(command)
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    assert cli_errors.fix_line(Unreachable(**flags), args).endswith("Fix: Run board up.")
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: False)
    assert "ask the owner to run board up" in cli_errors.fix_line(Unreachable(**flags), args)
    assert "ask the owner to run board up" in cli_errors.fix_line(Unreachable(**flags), None)


def test_an_overlap_names_the_other_task(cli, http_board, tmp_path):  # noqa: F811
    brief = tmp_path / "brief.md"
    brief.write_text("Change one sentence")
    command = ("task", "create", CHANNEL, "--brief", str(brief), "--team", "claude", "--builder", BUILDER, "--owned-file", "README.md")
    first = cli.data(COORDINATOR, *command)["task_id"]
    refused = cli.call(COORDINATOR, *command)
    assert refused.returncode == 3
    assert f"files_overlap: Unfinished task {first} owns a file of this task." in refused.stderr
    assert "board task cancel T --reason R" in refused.stderr
    cli.ok(COORDINATOR, "task", "cancel", first, "--reason", "Answered on the thread")
    cli.ok(COORDINATOR, *command)


def test_the_readme_covers_the_steps_after_the_first_task():
    text = (ROOT / "README.md").read_text()
    assert text.index("cancel the suggestion task") < text.index("git merge FULL_COMMIT_ID") < text.index("git fetch . main:demo-work")
    assert text.index("run `board down`") < text.index("then `board uninstall`") < text.index("`pipx uninstall agent-board-cli`")
    assert "If Codex answers `sandbox_denied`" in text and "run `board up` again" in text
    start = text[text.index("Start in Terminal.app"):text.index("**Open the board.**")]
    assert "You also need at least two of Claude Code, Codex, Grok Build and OpenCode, installed and signed in." in start
    assert "git switch demo-work" not in text and "docs/guide.md#after-you-merge" in text
    assert "docs/guide.md#continue-on-the-next-day" in text and "## Continue on the next day" in (ROOT / "docs/guide.md").read_text()
    assert "docs/guide.md#close-a-task-with-one-tool" in start
    assert "No matching distribution found" in start and "pipx install --python python3.13 agent-board-cli" in start
    assert "git fetch . main:demo-work" in (ROOT / "docs/guide.md").read_text()
