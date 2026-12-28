from contextlib import closing
import multiprocessing
from pathlib import Path
import shutil
from time import monotonic

import pytest

from agent_board import cli, web
from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import LEASE_SECONDS, Store
from agent_board.store_repo import head
from conftest import add_worktree, init_git
from helpers_server import http_board
from test_j2_cli import command, create_task
from test_j2_store import REVIEW_COMMIT, building, collab, create, decision, refused
from test_join_cli import invoke, join, join_as
from waits import MUST_HAPPEN


@pytest.mark.parametrize("action", ["post", "ask-text", "ask-target", "answer-text", "answer-id",
                                   "decision.ask", "claim", "takeover", "review.request", "verdict", "task.done"])
def test_cause_rejects_different_payload(collab, tmp_path, action):
    task, claim = building(collab, tmp_path / "old", reviewer="reviewer")
    tid, cid = task.task_id, task.id

    match action:
        case "post":
            def submit(text):
                return collab.post("worker", tid, text, cause=cid)
            first, changed = "Original post", "Different post"
        case "ask-text" | "ask-target":
            def submit(payload):
                return collab.ask("worker", tid, *payload, cause=cid)
            first = ("@reviewer", "Original question")
            changed = ("@lead", first[1]) if action == "ask-target" else (first[0], "Different question")
        case "answer-text" | "answer-id":
            questions = [collab.ask("worker", tid, "@reviewer", f"Question {i}") for i in range(2)]

            def submit(payload):
                return collab.answer("reviewer", *payload, cause=cid)
            first = (questions[0].data["question_id"], "Original answer")
            changed = (questions[1].data["question_id"], first[1]) if action == "answer-id" else (first[0], "Different answer")
        case "decision.ask":
            def submit(options):
                return collab.decision_ask("captain", tid, "Which?", "A", options, cause=cid)
            first, changed = ["A", "B"], ["A", "C"]
        case "claim":
            def submit(worktree):
                return collab.claim("worker", tid, worktree=worktree, cause=cid)
            first, changed = tmp_path / "old", tmp_path / "another"
        case "takeover":
            collab._clock.advance(LEASE_SECONDS)

            def submit(worktree):
                return collab.takeover("backup", tid, worktree, cause=cid, from_claim=claim.id)
            first, changed = tmp_path / "replacement", tmp_path / "another"
        case "review.request":
            def submit(sha):
                return collab.review_request("worker", tid, claim.id, sha, cause=cid)
            first, changed = REVIEW_COMMIT, "b" * 40
        case "verdict":
            request = collab.review_request("worker", tid, claim.id, REVIEW_COMMIT)

            def submit(text):
                return collab.verdict("reviewer", tid, REVIEW_COMMIT, "pass", text, cause=request.id)
            first, changed = "Reviewed", "Different verdict"
        case "task.done":
            request = collab.review_request("worker", tid, claim.id, REVIEW_COMMIT)
            passed = collab.verdict("reviewer", tid, REVIEW_COMMIT, "pass", "", cause=request.id)

            def submit(sha):
                return collab.mark_done("captain", tid, merged=sha, cause=passed.id)
            first, changed = "b" * 40, "c" * 40
        case _:
            pytest.fail(f"Unknown action {action}")

    original = submit(first)
    before = collab.read_thread("worker", tid)
    refused("cause_reused", submit, changed)
    assert collab.read_thread("worker", tid) == before
    assert submit(first) == original


def test_vacant_coordinator_role_requires_membership(collab):
    refused("not_allowed", collab.coordinator_take, "other", "general")
    assert collab.coordinator("general") is None
    assert collab.coordinator_take("captain", "general") == "captain"


def test_replacement_requires_membership(collab):
    collab.coordinator_take("captain", "general")
    refused("not_allowed", collab.coordinator_take, "other", "general", replace=True, expect="captain:1")
    assert collab.coordinator("general") == "captain"


def test_replacement_event_is_atomic_even_without_tasks(collab):
    collab.coordinator_take("captain", "general")

    def fault(event_id):
        raise BoardError("Injected fault", event_id=event_id)

    collab._event_fault = fault
    refused("board_error", collab.coordinator_take, "successor", "general", replace=True, expect="captain:1")
    collab._event_fault = None
    assert collab.coordinator("general") == "captain"
    assert collab.inbox("captain") == []
    collab.coordinator_take("successor", "general", replace=True, expect="captain:1")
    notice, = collab.inbox("captain")
    assert (notice.type, notice.author, notice.task_id, notice.recipients) == (
        "lead.replaced", "successor", None, ("captain",),
    )
    assert notice.data == {"channel": "general", "previous": "captain", "holder": "successor", "team": None}
    assert notice.state == ""
    assert collab._db.execute(
        "SELECT state FROM events WHERE type = 'lead.replaced'",
    ).fetchone()["state"] == ""
    assert collab.ack("captain", [notice.id]) == 1


def test_replacement_notice_prints_in_wait(http_board, tmp_path):
    lead = join_as("claude", "lead", cwd=http_board.repo)
    successor = join("join", "claude-lead-next", "--kind", "claude", cwd=http_board.repo)
    command(lead, tmp_path, "coordinator", "take", "general")
    command(successor, tmp_path, "coordinator", "take", "general", "--replace", "--expect", "claude-lead:1")
    wait = invoke("wait", "--for-me", "--timeout", "0", cwd=tmp_path, identity=lead)
    assert wait.returncode == 0 and "general claude-lead-next lead.replaced" in wait.stdout


@pytest.mark.parametrize("text", ["", " \t\n\u2003"], ids=["empty", "whitespace"])
@pytest.mark.parametrize("kind", ["post", "ask", "answer", "decision-ask", "relay"])
def test_blank_is_refused_without_changes(collab, tmp_path, kind, text):
    task, _ = building(collab, tmp_path)
    tid = task.task_id
    match kind:
        case "post":
            args = collab.post, "worker", tid
        case "ask":
            args = collab.ask, "worker", tid, "@reviewer"
        case "answer":
            ask = collab.ask("worker", tid, "@reviewer", "Question")
            args = collab.answer, "reviewer", ask.data["question_id"]
        case "decision-ask":
            def ask_owner(question):
                return collab.decision_ask("captain", tid, question, "A", ["A", "B"], cause=task.id)
            args = (ask_owner,)
        case "relay":
            asked = decision(collab, tid, task.id)
            args = collab.decision_answer, "captain", asked.data["decision_id"]
    before = collab.read_thread("worker", tid)
    refused("blank_text", *args, text)
    assert collab.read_thread("worker", tid) == before


@pytest.mark.parametrize("recommendation, options", [
    (" \t\u2003", ["A", "B"]),
    ("A", ["A", " \t\u2003"]),
], ids=["recommendation", "option"])
def test_decision_ask_refuses_whitespace_fields(collab, tmp_path, recommendation, options):
    task, _ = building(collab, tmp_path)
    before = collab.read_thread("worker", task.task_id)
    refused("blank_text", collab.decision_ask, "captain", task.task_id, "Choose?",
            recommendation, options, cause=task.id)
    assert collab.read_thread("worker", task.task_id) == before
    assert collab.handoff("worker", task.task_id).state == "building"


def test_passed_builder_resumes_and_reads_without_checkout(http_board, tmp_path):
    worker = join_as("codex", "builder", cwd=http_board.repo)
    lead = join_as("claude", "lead", cwd=http_board.repo)
    task = create_task(lead, tmp_path)["task_id"]
    command(lead, tmp_path, "task", "assign", task, "--reviewer", "claude-lead")
    place = tmp_path / "build"
    add_worktree(http_board.repo, place)
    command(worker, place, "task", "claim", task, "--worktree", ".")
    commit = head(place)
    review = command(worker, place, "review", "request", task, "--commit", commit)
    command(lead, tmp_path, "review", "verdict", task, "--commit", commit,
            "--cause", review["id"], "pass", "")
    shutil.rmtree(place)
    resumed = join("join", "codex-builder", "--kind", "codex", "--resume", worker.split("@")[1], cwd=tmp_path)
    assert command(resumed, tmp_path, "read", task)["events"][-1]["state"] == "passed_review"
    assert command(resumed, tmp_path, "claim", "check", task)["lease_until"] is None
    run = invoke("run", task, "--", "/usr/bin/true", cwd=tmp_path, identity=resumed)
    assert run.stderr.startswith("worktree_mismatch")


@pytest.mark.parametrize("paused", [False, True], ids=["live", "paused"])
@pytest.mark.parametrize("direction", ["parent", "child"])
@pytest.mark.parametrize("operation", ["claim", "takeover"])
def test_nested_active_checkouts_conflict(collab, tmp_path, paused, direction, operation):
    if operation == "takeover":
        target, old = building(collab, tmp_path / "old", reviewer="reviewer")
        collab._clock.advance(LEASE_SECONDS)
    else:
        target = create(collab)
    parent = tmp_path / "repo"
    child = parent / "nested" / "checkout"
    init_git(parent)
    init_git(child)
    held, pending = (parent, child) if direction == "child" else (child, parent)
    task, claim = building(collab, held, reviewer="reviewer")
    if paused:
        collab.review_request("worker", task.task_id, claim.id, REVIEW_COMMIT)
    if operation == "takeover":
        refused("worktree_in_use", collab.takeover, "backup", target.task_id, pending, from_claim=old.id)
    else:
        refused("worktree_in_use", collab.claim, "backup", target.task_id, worktree=pending)


def test_git_root_accepts_case_alias(tmp_path):
    root = tmp_path / "FixCheckout"
    init_git(root)
    alias = root.with_name("fIXcHECKOUT")
    if not alias.is_dir():
        pytest.skip("The temporary filesystem is case-sensitive")
    assert cli._git_root(str(alias)) == str(root)


@pytest.mark.parametrize("alias", [False, True], ids=["agent", "coordinator-alias"])
def test_self_close_notifies_target(collab, alias):
    task = create(collab)
    collab.ask("worker", task.task_id, "@lead", "Unrelated question")
    ask = collab.ask("worker", task.task_id, "@lead" if alias else "@reviewer", "Question")
    if alias:
        collab.coordinator_take("successor", "general", replace=True, expect="captain:1")
    reply = collab.answer("worker", ask.data["question_id"], "I found it")
    target = "successor" if alias else "reviewer"
    assert reply.recipients == (target,)
    assert [event.id for event in collab.inbox(target)].count(reply.id) == 1


def _race_worker(path, method, args, kwargs, barrier, outcomes):
    with closing(Store(path, clock=FakeClock(100))) as store:
        barrier.wait(timeout=MUST_HAPPEN)
        try:
            result = getattr(store, method)(*args, **kwargs)
        except BoardError as error:
            outcomes.put(error.code)
        else:
            outcomes.put(getattr(result, "id", result))


def _race(db, method, calls):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(calls))
    outcomes = ctx.Queue()
    workers = [ctx.Process(target=_race_worker, args=(db, method, args, kwargs, barrier, outcomes))
               for args, kwargs in calls]
    try:
        for worker in workers:
            worker.start()
        deadline = monotonic() + 20
        for worker in workers:
            worker.join(timeout=max(0, deadline - monotonic()))
            assert worker.exitcode == 0
        return [outcomes.get(timeout=max(0.1, deadline - monotonic())) for _ in workers]
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)
        outcomes.close()


def test_concurrent_coordinator_take_has_one_winner(collab, tmp_path):
    names = [f"candidate-{i}" for i in range(8)]
    for name in names:
        collab.join(name, "claude")
    outcomes = _race(tmp_path / "board.sqlite", "coordinator_take", [((name, "general"), {}) for name in names])
    assert outcomes.count("lead_taken") == 7
    assert collab.coordinator("general") in names
    assert collab.coordinator("general") in outcomes


def test_concurrent_identical_relays_create_one_event(collab, tmp_path):
    task, _ = building(collab, tmp_path)
    asked = decision(collab, task.task_id, task.id)
    calls = [(("captain", asked.data["decision_id"], "One answer"), {})] * 8
    outcomes = _race(tmp_path / "board.sqlite", "decision_answer", calls)
    answer, = [event for event in collab.read_thread("worker", task.task_id) if event.type == "decision.answer"]
    assert set(outcomes) == {answer.id}
    assert [entry.id for entry in collab.inbox("worker")].count(answer.id) == 1


def test_two_tasks_racing_for_one_checkout(collab, tmp_path, git_root):
    first, second = create(collab), create(collab)
    calls = [(("worker", first.task_id), {"worktree": git_root}),
             (("backup", second.task_id), {"worktree": git_root})]
    outcomes = _race(tmp_path / "board.sqlite", "claim", calls)
    assert sorted(outcomes) == ["c-1", "worktree_in_use"]
    assert {collab.handoff("captain", task.task_id).state for task in (first, second)} == {"ready", "building"}


def test_sidebar_query_count_bounded_across_channels_and_events(collab):
    channels = ["general", *(f"group-{i}" for i in range(15))]
    collab.bootstrap_owner()
    from conftest import legacy_channels
    collab.join("multi", "claude")
    legacy_channels(collab, "multi", channels)
    legacy_channels(collab, "worker", channels, team="claude")
    for channel in channels:
        collab.coordinator_take("multi", channel)
        task = collab.create_task("multi", channel, f"Brief for {channel}", team="claude")
        for i in range(10):
            collab.ask("worker", task.task_id, "@coordinator", f"Pending {channel} {i}")
    query_count = []
    collab._db.set_trace_callback(lambda sql: query_count.append(None) if sql.lstrip().split()[0] in {"SELECT", "WITH"} else None)
    try:
        sidebar = web._navigation(collab, web.TaskLists(collab).by_channel())
    finally:
        collab._db.set_trace_callback(None)
    assert "Pending general 0" in sidebar and "Pending group-14 9" in sidebar
    assert len(query_count) <= 6


def test_store_module_size():
    root = Path(cli.__file__).parent
    long_modules = [path.name for path in root.glob("*.py") if len(path.read_text().splitlines()) > 1000]
    assert long_modules == []


def test_join_without_server_only_reports_unreachable(git_root):
    reply = invoke("join", "new-window", "--kind", "codex", cwd=git_root)
    assert reply.returncode == 3 and reply.stderr.startswith("unreachable")
    assert "join under a new name" not in reply.stderr.lower()


def test_join_save_failure_after_reply_keeps_recovery_hint(http_board, monkeypatch, capsys):
    from agent_board.paths import Paths

    def failed_save(*args):
        raise OSError("Injected local save failure")

    monkeypatch.chdir(http_board.repo)
    monkeypatch.setattr(Paths, "save_session", failed_save)
    args = cli._parser().parse_args(["join", "codex-builder-unsaved", "--kind", "codex"])
    output = cli._Output(False)
    with pytest.raises(BoardError) as error:
        cli._join(args, Paths(), None, output)
    output.error(error.value)
    assert "join under a new name" in capsys.readouterr().err.lower()


def test_old_j2_schema_is_refused_without_rewriting_it(tmp_path):
    from sqlite3 import connect

    old = tmp_path / "old-j2.sqlite"
    with connect(old) as db:
        db.executescript("""
            PRAGMA user_version = 2;
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL,
                type TEXT NOT NULL, author TEXT, state TEXT NOT NULL,
                created_at REAL NOT NULL, cause INTEGER, data TEXT NOT NULL
            );
            INSERT INTO events VALUES (1, 7, 'post', NULL, 'ready', 1, NULL, '{}');
        """)
    refused("schema_old", Store, old)
    with connect(old) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT id, task_id FROM events").fetchall() == [(1, 7)]
