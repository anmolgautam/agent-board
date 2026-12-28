from contextlib import contextmanager
import json
from pathlib import Path
import selectors
import signal
import sqlite3
import stat
import subprocess

from agent_board.store_repo import head
from helpers_server import CHANNEL
from conftest import OWNER, REVIEWER, add_worktree, init_committed_git
from test_cli import BOARD, CLI, _env
from waits import MUST_HAPPEN

BUILDER, COORDINATOR, REPLACEMENT = "codex-builder", "claude-lead", "codex-builder-next"


def _stdout_ready(process):
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        return bool(selector.select(timeout=MUST_HAPPEN))


@contextmanager
def running_board(tmp_path, *, as_json=False):
    env = _env(tmp_path, "http://127.0.0.1:7400")
    args = [BOARD, "serve", "--port", "0"]
    if as_json:
        args.append("--json")
    with subprocess.Popen(args, cwd=tmp_path, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            assert _stdout_ready(process), "board serve did not announce a listener"
            output = process.stdout.readline().strip()
            assert (json.loads(output) if as_json else output) == ({"running": True} if as_json else "Board running.")
            yield env, output
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
                raise
            token_path = Path(env["BOARD_HOME"]) / "tokens/owner"
            if token_path.exists():
                assert token_path.read_text().strip() not in stdout + stderr


def _token(env, agent):
    return (Path(env["BOARD_HOME"]) / "tokens" / agent).read_text().strip()


def test_serve_bootstraps_owner_and_preserves_token_on_restart(tmp_path):
    home = tmp_path / "home"
    with running_board(tmp_path) as (env, startup):
        assert (home / "board.db").is_file()
        assert stat.S_IMODE((home / "tokens").stat().st_mode) == 0o700
        assert stat.S_IMODE((home / "tokens/owner").stat().st_mode) == 0o600
        owner = _token(env, OWNER)
        assert owner not in startup
        cli = CLI(env, {OWNER: owner}, tmp_path)
        assert cli.call(None, "--as", "owner", "whoami").stderr.startswith("not_allowed")

    with running_board(tmp_path, as_json=True) as (env, startup):
        assert _token(env, OWNER) == owner
        assert owner not in startup
        cli = CLI(env, {OWNER: owner}, tmp_path)
        assert cli.call(None, "whoami").stderr.startswith("no_window")


def test_pilot_sample_with_crash_before_ack_and_cause_replay(tmp_path):
    worktree = tmp_path / "ctx-t2"
    init_committed_git(worktree)
    initial_commit = head(worktree)
    brief = tmp_path / "brief.md"
    brief.write_text("Clear old tool results", encoding="utf-8")

    with running_board(tmp_path) as (env, startup):
        cli = CLI(env, {OWNER: _token(env, OWNER)}, worktree)
        for name, kind in ((COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude")):
            receipt = cli.ok(None, "join", name, "--kind", kind, "--channel", CHANNEL)
            selector = receipt.removeprefix("board --as ")
            secret = (Path(env["BOARD_STATE"]) / "sessions" / selector).read_text().strip()
            cli.tokens[name] = selector + "." + secret
            assert secret not in receipt

        cli.ok(COORDINATOR, "coordinator", "take", CHANNEL)
        create = cli.data(COORDINATOR, "task", "create", CHANNEL, "--brief", str(brief), "--team", "codex",
                          "--builder", BUILDER, "--reviewer", REVIEWER,
                          "--owned-file", "context/clear.py",
                          "--owned-file", "tests/unit/context/test_clear.py")
        task = create["task_id"]
        claim = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
        cli.ok(BUILDER, "ack", create["id"])
        first_post = cli.data(BUILDER, "post", task, "Red test written, fails as expected.")
        question = cli.data(BUILDER, "post", task, "@coordinator keep last 3 results: per tool or overall?")
        ask = cli.data(COORDINATOR, "decision", "ask", task, "per tool or overall?", "--rec",
                       "overall", "--option", "per tool", "--option", "overall", "--cause", question["id"])
        assert cli.data(BUILDER, "handoff", task)["open_decisions"][0]["event_id"] == ask["id"]
        cli.ok(BUILDER, "ack", ask["id"])

        answer = cli.data(COORDINATOR, "decision", "answer", ask["data"]["decision_id"], "--relayed", "overall")
        assert answer["id"] in {event["id"] for event in
                                cli.data(BUILDER, "wait", "--for-me", "--timeout", "0")["entries"]}
        request = cli.data(BUILDER, "review", "request", task, "--commit", initial_commit,
                           "--cause", answer["id"])
        cli.ok(BUILDER, "ack", answer["id"])
        verdict = cli.data(REVIEWER, "review", "verdict", task, "--commit", initial_commit,
                           "--cause", request["id"], "findings",
                           "P1 clear.py:88 cancel mid-clear leaves half a note")

        # Kill the session after delivery, before an ack can be sent.
        with subprocess.Popen(
            ["/bin/sh", "-c", '"$1" wait --for-me --timeout 1s; exec sleep 30', "_", str(BOARD)],
            cwd=worktree, env=dict(env, BOARD_AS=cli.tokens[BUILDER].partition(".")[0]), text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as session:
            try:
                assert _stdout_ready(session), "wait did not deliver the verdict"
                line = session.stdout.readline()
                assert line.startswith(verdict["id"])
                assert all(secret not in line for secret in cli.tokens.values())
            finally:
                session.kill()
                stdout, stderr = session.communicate(timeout=5)
                assert all(secret not in stdout + stderr for secret in cli.tokens.values())

        assert cli.data(BUILDER, "claim", "check", task)["id"] == claim["id"]
        redelivery = cli.data(BUILDER, "wait", "--for-me", "--timeout", "0")["entries"]
        assert redelivery == [verdict]
        init_committed_git(worktree)
        fixed_commit = head(worktree)
        rerequest_args = ("review", "request", task, "--commit", fixed_commit, "--cause", verdict["id"])
        rerequest = cli.data(BUILDER, *rerequest_args)
        assert cli.data(BUILDER, *rerequest_args) == rerequest
        assert cli.data(BUILDER, "ack", verdict["id"])["results"][0]["acked"] == 1
        assert cli.data(BUILDER, "ack", verdict["id"])["results"][0]["acked"] == 0
        passed = cli.data(REVIEWER, "review", "verdict", task, "--commit", fixed_commit,
                          "--cause", rerequest["id"], "pass", "")
        merge_note = cli.data(COORDINATOR, "post", task,
                              f"Passed review at {fixed_commit}. Merge gate (CI, diff) is mine; @owner PR #NNN when ready.")
        init_committed_git(worktree)
        done = cli.data(COORDINATOR, "task", "done", task, "--merged", head(worktree), "--cause", passed["id"])

        expected = [
            (create, "task.create", "ready", [BUILDER, REVIEWER]),
            (first_post, "post", "building", [COORDINATOR, REVIEWER]),
            (question, "post", "building", [COORDINATOR, REVIEWER]),
            (ask, "decision.ask", "blocked_owner", [BUILDER, REVIEWER]),
            (answer, "decision.answer", "building", [BUILDER, REVIEWER]),
            (request, "review.request", "in_review", [COORDINATOR, REVIEWER]),
            (verdict, "verdict", "fixing", [COORDINATOR, BUILDER]),
            (rerequest, "review.request", "in_review", [COORDINATOR, REVIEWER]),
            (passed, "verdict", "passed_review", [COORDINATOR, BUILDER]),
            (merge_note, "post", "passed_review", [OWNER, BUILDER, REVIEWER]),
            (done, "task.done", "done", [BUILDER, REVIEWER]),
        ]
        thread = cli.data(BUILDER, "read", task, "--all")["events"]
        claim_event = thread[1]
        assert claim_event["data"]["claim_id"] == claim["id"]
        expected.insert(1, (claim_event, "claim", "building", [COORDINATOR, REVIEWER]))
        assert thread == [event for event, *_ in expected]
        for event, kind, state, recipients in expected:
            assert (event["type"], event["state"], sorted(event["recipients"])) == (
                kind, state, sorted(recipients),
            )

        replacement_tree = tmp_path / "replacement-worktree"
        add_worktree(worktree, replacement_tree)
        receipt = cli.ok(None, "join", REPLACEMENT, "--kind", "codex", "--channel", CHANNEL, cwd=replacement_tree)
        selector = receipt.removeprefix("board --as ")
        cli.tokens[REPLACEMENT] = selector + "." + (Path(env["BOARD_STATE"]) / "sessions" / selector).read_text().strip()
        followup = cli.data(COORDINATOR, "task", "create", CHANNEL, "--brief", str(brief), "--team", "codex",
                            "--builder", BUILDER, "--reviewer", REVIEWER)["task_id"]
        old_claim = cli.data(BUILDER, "task", "claim", followup, "--worktree", ".")
        # Drive the ten-minute deadline in the test database without waiting in real time.
        with sqlite3.connect(Path(env["BOARD_HOME"]) / "board.db") as db:
            db.execute("UPDATE claims SET lease_until = 0 WHERE id = ?", (int(old_claim["id"][2:]),))
        cli.data(REPLACEMENT, "takeover", followup, "--from", old_claim["id"], "--worktree", str(replacement_tree),
                 cwd=replacement_tree)
        old_check = cli.call(BUILDER, "claim", "check", followup)
        assert old_check.returncode == 3 and old_check.stderr.startswith("claim_lost")
        assert REPLACEMENT in old_check.stderr and str(replacement_tree.resolve()) in old_check.stderr
        denied = cli.call(BUILDER, "review", "request", followup, "--commit", initial_commit)
        assert denied.returncode == 3 and denied.stderr.startswith("claim_lost")
        cli.ok(BUILDER, "post", followup, "Handoff note")
