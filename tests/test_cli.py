from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import stat
import subprocess
import sys

import pytest

from agent_board import cli as cli_module
from agent_board.errors import Busy
from agent_board.store import Store
from helpers_server import CHANNEL, http_board
from conftest import BUILDER, COORDINATOR, OWNER, REPLACEMENT, REVIEWER, add_worktree
from waits import MUST_HAPPEN


BOARD = Path(sys.executable).with_name("board")


def _env(tmp_path, url):
    env = os.environ.copy()
    env.pop("BOARD_AS", None)
    env.pop("BOARD_TOKEN", None)
    env.pop("BOARD_AGENT", None)
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT"):
        env.pop(name, None)
    env.update(BOARD_HOME=str(tmp_path / "home"), BOARD_STATE=os.environ["BOARD_STATE"], BOARD_URL=url)
    return env


@dataclass
class CLI:
    env: dict
    tokens: dict = field(repr=False)
    worktree: Path

    def call(self, actor, *args, cwd=None, extra=None):
        env = dict(self.env, **(extra or {}))
        if actor is not None:
            env["BOARD_AS"] = self.tokens[actor].partition(".")[0]
        result = subprocess.run([BOARD, *args], env=env, cwd=cwd or self.worktree,
                                capture_output=True, text=True, timeout=10)
        self.check_output(result)
        return result

    def check_output(self, result):
        if any(secret.split(".")[-1] in result.stdout + result.stderr for secret in self.tokens.values()):
            pytest.fail("A command exposed a token", pytrace=False)

    def ok(self, actor, *args, **kwargs):
        result = self.call(actor, *args, **kwargs)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return result.stdout.strip()

    def data(self, actor, *args, **kwargs):
        output = self.ok(actor, "--json", *args, **kwargs)
        assert output, "Command returned no JSON output"
        return json.loads(output)


@pytest.fixture
def cli(tmp_path, http_board):
    worktree = http_board.replacement.parent / "ctx-t2"
    return CLI(_env(tmp_path, http_board.origin), http_board.tokens.copy(), worktree)


def test_session_files_have_private_modes_and_receipt_never_exposes_secret(cli):
    result = cli.call(None, "join", "Codex-Builder-Test", "--kind", "codex", "--channel", "#one")
    assert result.returncode == 0
    directory = Path(cli.env["BOARD_STATE"]) / "sessions"
    selector = result.stdout.strip().removeprefix("board --as ")
    saved = directory / selector
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    original = saved.read_text().strip()
    cli.tokens["codex-builder-test"] = selector + "." + original
    cli.check_output(result)
    assert cli.data("codex-builder-test", "whoami")["channels"] == ["#one"]
    result = cli.call(None, "join", "CODEX-BUILDER-TEST", "--kind", "claude")
    assert result.returncode == 3 and "name_taken" in result.stderr
    assert saved.read_text().strip() == original


def test_removed_launch_cannot_open_a_shell(cli, tmp_path):
    shell = tmp_path / "mock-shell"
    shell.write_text("#!/bin/sh\ntouch ran-shell\n")
    shell.chmod(0o700)
    result = cli.call(BUILDER, "launch", "new-agent", cwd=tmp_path, extra={"SHELL": str(shell)})
    assert result.returncode == 2 and not (tmp_path / "ran-shell").exists()


def test_whoami_accepts_any_directory_before_claim(cli, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(cli.worktree, target_is_directory=True)
    agent = cli.data(BUILDER, "whoami", cwd=link)
    assert (agent["name"], agent["kind"]) == (BUILDER, "codex")
    assert "worktree" not in agent
    assert cli.data(BUILDER, "whoami", cwd=tmp_path)["saved_claims"] == {}


def test_whoami_reports_unreachable_without_reflecting_the_request(cli):
    isolated = Path(cli.env["BOARD_STATE"]) / "disconnected"
    isolated.mkdir()
    shutil.copytree(Path(cli.env["BOARD_STATE"]) / "sessions", isolated / "sessions")
    result = cli.call(BUILDER, "whoami", extra={"BOARD_STATE": str(isolated)})
    assert result.returncode == 3 and result.stderr.startswith("unreachable")


def test_ready_claim_saves_only_session_metadata(cli, http_board):
    task = http_board.create()["task_id"]
    claim = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    assert claim["task_id"] == task
    saved = Path(cli.env["BOARD_STATE"]) / "claims" / BUILDER / f"{task}.json"
    assert json.loads(saved.read_text()) == {
        "claim_id": claim["id"], "worktree": str(cli.worktree.resolve()),
    }
    assert cli.data(BUILDER, "claim", "check", task)["id"] == claim["id"]
    original = cli.data(BUILDER, "renew", task)["lease_until"]
    http_board.clock.advance(1)
    assert cli.data(BUILDER, "renew", task)["lease_until"] > original


def test_takeover_checks_live_worktree_and_refuses_old_state_changes(cli, http_board, tmp_path):
    task, claim_id = http_board.start()
    state = Path(cli.env["BOARD_STATE"]) / "claims" / BUILDER
    state.mkdir(parents=True)
    (state / f"{task}.json").write_text(json.dumps({
        "claim_id": claim_id, "worktree": str(cli.worktree),
    }))
    http_board.clock.advance(601)
    active = tmp_path / "active-worktree"
    add_worktree(http_board.repo, active)
    claim = cli.data(REPLACEMENT, "takeover", task, "--from", claim_id, "--worktree", str(active), cwd=active)
    assert claim["worktree"] == str(active.resolve())
    assert cli.data(REPLACEMENT, "whoami", cwd=active)["saved_claims"][task]["worktree"] == str(active.resolve())
    assert cli.data(REPLACEMENT, "whoami", cwd=tmp_path)["saved_claims"][task]["claim_id"] == claim["id"]
    assert not (state / f"{task}.json").exists()
    check = cli.call(BUILDER, "claim", "check", task)
    assert check.returncode == 3 and check.stderr.startswith("claim_lost")
    assert REPLACEMENT in check.stderr and str(active.resolve()) in check.stderr
    old_request = cli.call(BUILDER, "review", "request", task, "--commit", "a1b2c30")
    assert old_request.returncode == 3 and old_request.stderr.startswith("claim_lost")
    assert cli.data(BUILDER, "post", task, "handoff note")["data"]["text"] == "handoff note"
    assert cli.data(BUILDER, "handoff", task)["state"] == "building"


def test_read_all_follows_the_before_cursor_in_chronological_order(cli, http_board):
    task = http_board.create()["task_id"]
    for index in range(101):
        http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR,
                      body={"text": f"post {index}"})
    recent = cli.data(REVIEWER, "read", task)["events"]
    all_events = cli.data(REVIEWER, "read", task, "--all")["events"]
    assert len(recent) == 20 and all_events[-20:] == recent
    assert all_events[0]["type"] == "task.create"
    assert [item["data"]["text"] for item in all_events[1:]] == [f"post {i}" for i in range(101)]


def test_wait_outputs_timeout_and_returns_entries_without_acking(cli, http_board):
    result = cli.call(BUILDER, "wait", "--for-me", "--timeout", "0s")
    assert result.returncode == 1 and result.stdout.strip() == "timeout"
    http_board.create()
    printed = cli.ok(BUILDER, "wait", "--for-me", "--timeout", "1s")
    entries = cli.data(BUILDER, "wait", "--for-me", "--timeout", "1")["entries"]
    event, = entries
    assert printed == f"{event['id']} {event['task_id']} {COORDINATOR} task.create Clear old tool results"
    assert cli.data(BUILDER, "ack", event["id"])["results"][0]["acked"] == 1
    assert cli.data(BUILDER, "ack", event["id"])["results"][0]["acked"] == 0


def test_wait_type_selects_multiple_event_types_without_acking(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    question = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=COORDINATOR,
                             body={"target": f"@{BUILDER}", "text": "Ready?"})
    post = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR,
                         body={"text": f"@{BUILDER} progress"})
    args = ("wait", "--for-me", "--timeout", "0", "--type", "question.ask,post")

    assert cli.data(BUILDER, *args) == {"entries": [question, post]}
    assert cli.data(BUILDER, *args) == {"entries": [question, post]}
    assert cli.data(BUILDER, "wait", "--for-me", "--timeout", "0") == {
        "entries": [created, question, post],
    }


@pytest.mark.parametrize("event_type", ["question_ask", "claim.stale", "claim.taken_over"])
def test_wait_type_rejects_unknown_and_stored_only_names(cli, event_type):
    result = cli.call(BUILDER, "wait", "--for-me", "--timeout", "0", "--type", event_type)

    assert result.returncode == 3 and result.stderr.startswith("invalid_input ")
    assert not result.stdout


def test_wait_type_does_not_fall_back_when_legacy_server_refuses(cli, http_board, monkeypatch):
    from agent_board import server_wait
    from agent_board.errors import InvalidInput

    seen = []
    timeout = server_wait.wait_timeout

    def legacy_timeout(query):
        seen.append(dict(query))
        if query.keys() - {"timeout"}:
            raise InvalidInput()
        return timeout(query)

    monkeypatch.setattr(server_wait, "wait_timeout", legacy_timeout)
    http_board.create()

    result = cli.call(BUILDER, "wait", "--for-me", "--timeout", "0", "--type", "question.ask,post")

    assert result.returncode == 3 and result.stderr.startswith("invalid_input ")
    assert not result.stdout
    assert seen == [{"timeout": "0.0", "type": "question.ask,post"}]


def test_invalid_arguments_exit_two_without_echoing_supplied_arguments(cli):
    sentinel = cli.tokens[BUILDER]
    result = cli.call(BUILDER, "wait", "--for-me", "--unrecognized", sentinel)
    assert result.returncode == 2 and "usage:" in result.stderr
    assert not result.stdout


def test_replayed_claim_does_not_replace_a_newer_saved_takeover(cli, http_board, tmp_path):
    created = http_board.create()
    task = created["task_id"]
    original_args = ("task", "claim", task, "--worktree", ".", "--cause", created["id"])
    first = cli.data(BUILDER, *original_args)
    http_board.clock.advance(601)
    second = cli.data(REPLACEMENT, "takeover", task, "--from", first["id"], "--worktree", str(http_board.replacement))
    http_board.clock.advance(601)
    newer_tree = tmp_path / "third-worktree"
    add_worktree(http_board.repo, newer_tree)
    newest = cli.data(BUILDER, "takeover", task, "--from", second["id"], "--worktree", str(newer_tree), cwd=newer_tree)

    # A historical replay from the old checkout is now a check of the live claim there, which refuses.
    saved = Path(os.environ["BOARD_STATE"]) / "claims" / BUILDER / f"{task}.json"
    before = saved.read_text()
    replay = cli.call(BUILDER, *original_args)
    assert replay.returncode == 3 and replay.stderr.startswith("worktree_mismatch"), replay.stderr
    assert saved.read_text() == before
    assert cli.data(COORDINATOR, "handoff", task)["claim_id"] == newest["id"]
    assert cli.data(BUILDER, "claim", "check", task, cwd=newer_tree)["id"] == newest["id"]


@pytest.mark.parametrize("command", [
    ("admin", "agent", "add", "unexpected-agent", "--kind", "codex", "--channels", "#test"),
    ("launch", OWNER),
], ids=["admin", "launch"])
def test_removed_commands_cannot_use_owner_file(cli, command):
    tokens = Path(cli.env["BOARD_HOME"]) / "tokens"
    tokens.mkdir(parents=True)
    (tokens / OWNER).write_text(cli.tokens[OWNER] + "\n")
    result = cli.call(None, *command, extra={"BOARD_AGENT": BUILDER, "SHELL": "/usr/bin/true"})
    assert result.returncode == 2 and "usage:" in result.stderr
    assert not result.stdout


@pytest.mark.parametrize("with_bearer", [False, True], ids=["no-bearer", "agent-bearer"])
def test_legacy_shell_guard_does_not_authorize_an_agent(cli, with_bearer):
    env = {"BOARD_AGENT": BUILDER}
    if with_bearer:
        env["BOARD_TOKEN"] = cli.tokens[BUILDER]
    result = cli.call(None, "whoami", extra=env)
    assert result.returncode == 3 and result.stderr.startswith("no_window")


def test_missing_saved_claim_has_its_own_code(cli, http_board):
    task = http_board.create()["task_id"]
    response = cli.call(BUILDER, "claim", "check", task)
    assert response.returncode == 3 and response.stderr.startswith("no_claim")


def test_whoami_accepts_a_directory_before_claim(cli):
    nested = cli.worktree / "src" / "package"
    nested.mkdir(parents=True)
    assert cli.data(BUILDER, "whoami", cwd=nested)["saved_claims"] == {}


def test_whoami_accepts_an_active_takeover_subdirectory(cli, http_board, tmp_path):
    task, claim_id = http_board.start()
    http_board.clock.advance(601)
    active = tmp_path / "takeover"
    nested = active / "src"
    add_worktree(http_board.repo, active)
    nested.mkdir()
    cli.data(REPLACEMENT, "takeover", task, "--from", claim_id, "--worktree", str(active), cwd=active)
    assert cli.data(REPLACEMENT, "whoami", cwd=nested)["saved_claims"][task]["worktree"] == str(active.resolve())


def test_live_claim_can_replace_a_higher_claim_number_from_an_old_board(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    saved = Path(cli.env["BOARD_STATE"]) / "claims" / BUILDER / f"{task}.json"
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps({"claim_id": "c-99", "worktree": str(cli.worktree)}))

    claim = cli.data(BUILDER, "task", "claim", task, "--worktree", ".", "--cause", created["id"])
    assert claim["id"] == "c-1"
    assert cli.data(BUILDER, "claim", "check", task)["id"] == "c-1"


@pytest.mark.parametrize("name", ["missing-agent", REVIEWER], ids=["unknown", "registered"])
def test_missing_local_session(cli, name):
    result = cli.call(None, "--as", name + "@dead", "whoami")
    assert result.returncode == 3 and result.stderr.startswith("no_session")
    assert not result.stdout


def test_serve_reports_port_in_use(cli, http_board):
    port = str(http_board.origin.rsplit(":", 1)[1])
    response = cli.call(None, "serve", "--port", port, extra={"BOARD_STATE": cli.env["BOARD_STATE"] + "/other"})
    assert response.returncode == 3 and response.stderr.startswith("port_in_use")
    assert not response.stdout


def test_join_restricts_existing_state_directory(cli):
    state = Path(cli.env["BOARD_STATE"])
    state.chmod(0o755)
    assert cli.ok(None, "join", "codex-builder-test", "--kind", "codex").startswith("board --as ")
    assert stat.S_IMODE(state.stat().st_mode) == 0o700


def test_verdict_text_names_the_reviewed_commit(cli, http_board):
    task, claim = http_board.start()
    commit = http_board.make_commit("Change with findings")
    review = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                           body={"claim_id": claim, "commit": commit})
    verdict = cli.ok(REVIEWER, "review", "verdict", task, "--commit", commit,
                     "--cause", review["id"], "findings", "P1 details")
    assert f"verdict findings {commit} P1 details" in verdict


def test_read_all_caps_large_threads_and_reports_truncation():
    class Session:
        calls = 0

        def claim_id(self, task):
            return None

        def task_request(self, method, task, action, *, claim_id, limit, before):
            self.calls += 1
            end = int(before[2:]) if before else 1002
            return {"events": [{"id": f"e-{n}"} for n in range(max(1, end - limit), end)]}

    session = Session()
    result = cli_module._read_thread(session, "T1", read_all=True)
    assert result["events"] == [{"id": f"e-{i}"} for i in range(2, 1002)]
    assert result.get("truncated") is True
    assert session.calls == 21


def test_main_does_not_convert_internal_key_error_to_invalid_response(monkeypatch):
    def broken_execute(*args):
        raise KeyError("internal lookup")

    monkeypatch.setattr(sys, "argv", ["board", "whoami"])
    monkeypatch.setattr(cli_module, "_execute", broken_execute)
    with pytest.raises(KeyError, match="internal lookup"):
        cli_module.main()


def test_missing_identity_response_field_is_typed():
    with pytest.raises(cli_module.InvalidResponse):
        cli_module._identity_line({"name": "builder", "channels": [], "worktree": None})


def test_ambiguous_busy_hint_recommends_reading_thread(capsys):
    cli_module._Output(False).error(Busy(ambiguous_write=True))
    assert capsys.readouterr().err == "busy Read the thread before retrying.\n"


@pytest.mark.parametrize("replacement_filter", [(), ("--type", "question.ask")])
def test_cli_does_not_poll_again_after_replaced(cli, http_board, monkeypatch, replacement_filter):
    checks = Queue()
    inbox = Store.inbox

    def tracked(store, actor, **kwargs):
        if actor == BUILDER:
            checks.put(actor)
        return inbox(store, actor, **kwargs)

    monkeypatch.setattr(Store, "inbox", tracked)
    env = dict(cli.env, BOARD_AS=cli.tokens[BUILDER].partition(".")[0])
    with subprocess.Popen(
        [BOARD, "wait", "--for-me", "--timeout", "2s"], env=env, cwd=cli.worktree,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as first:
        try:
            assert checks.get(timeout=MUST_HAPPEN) == BUILDER
            replacement = cli.call(BUILDER, "wait", "--for-me", "--timeout", "1s", *replacement_filter)
            assert replacement.returncode == 1 and replacement.stdout.strip() == "timeout"
            result = subprocess.CompletedProcess(first.args, first.wait(timeout=3), *first.communicate())
            cli.check_output(result)
            assert result.returncode == 1 and result.stdout.strip() == "replaced"
            for _ in range(2):  # The replacement checks when it starts and when its time ends.
                assert checks.get(timeout=MUST_HAPPEN) == BUILDER
            assert checks.empty()
        finally:
            if first.poll() is None:
                first.kill()
