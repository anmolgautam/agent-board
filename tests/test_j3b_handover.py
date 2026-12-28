from contextlib import closing
import sqlite3

import pytest

from agent_board.store import LEASE_SECONDS, Store
from conftest import legacy_channels, BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import CHANNEL, http_board
from test_cli import cli
from test_j2_cli import command
from test_join_cli import join


@pytest.mark.parametrize("http_board", [("docs", "private", "empty")], indirect=True)
def test_tasks_lists_member_channels_with_counts(http_board, cli, tmp_path):
    viewer = join("join", "codex-reviewer", "--kind", "codex", "--channel", CHANNEL, cwd=http_board.repo)
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        legacy_channels(store, "codex-reviewer", [CHANNEL, "docs", "empty"])
        for channel in ("docs", "private"):
            store.coordinator_take(COORDINATOR, channel)
        task = store.create_task(COORDINATOR, CHANNEL, "Build the feature\nFull brief", builder=BUILDER,
                                 reviewer=REVIEWER).task_id
        store.claim(BUILDER, task, worktree=cli.worktree)
        closed = store.ask(BUILDER, task, "@coordinator", "Closed question")
        store.answer(COORDINATOR, closed.data["question_id"], "Answered")
        question = store.ask(BUILDER, task, "@coordinator", "Open question")
        store.ask(REVIEWER, task, "@coordinator", "Second open question")
        store.decision_ask(COORDINATOR, task, "Choose?", "A", ["A", "B"], cause=question.id)
        docs = store.create_task(COORDINATOR, "docs", "Write docs").task_id
        store.create_task(COORDINATOR, "private", "Private task")

    expected = {"team": "claude", "group": None, "id": task, "state": "blocked_owner", "title": "Build the feature", "builder": BUILDER,
                "reviewer": REVIEWER, "open_questions": 2, "open_decisions": 1, "findings_rounds": 0}
    listing = command(viewer, tmp_path, "tasks")
    assert listing == {"tasks": [
        {"team": "claude", "group": None, "id": docs, "state": "ready", "title": "Write docs", "builder": None, "reviewer": None,
         "open_questions": 0, "open_decisions": 0, "findings_rounds": 0},
        expected,
    ]}
    assert cli.data(OBSERVER, "tasks", "--channel", CHANNEL) == {"tasks": [expected]}
    assert cli.ok(OBSERVER, "tasks") == (
        f"{task} blocked_owner Build the feature | builder {BUILDER} | reviewer {REVIEWER} | "
        "open questions 2 | open decisions 1 | findings rounds: 0"
    )
    assert command(viewer, tmp_path, "tasks", "--channel", "empty") == {"tasks": []}
    rejected = cli.call(OBSERVER, "tasks", "--channel", "private", "--all")
    assert rejected.returncode == 3 and rejected.stderr.startswith("not_allowed ")


def test_tasks_filters_before_limit_and_does_not_persist_expiry(http_board, cli):
    commit = http_board.make_commit("Completed change")
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        ready = [store.create_task(COORDINATOR, CHANNEL, f"Ready {i}").task_id for i in range(50)]
        done = store.create_task(COORDINATOR, CHANNEL, "Finished", builder=BUILDER, reviewer=REVIEWER).task_id
        claim = store.claim(BUILDER, done, worktree=cli.worktree)
        request = store.review_request(BUILDER, done, claim.id, commit)
        passed = store.verdict(REVIEWER, done, commit, "pass", "Looks good", cause=request.id)
        store.mark_done(COORDINATOR, done, merged=commit, cause=passed.id)
        expiring = store.create_task(COORDINATOR, CHANNEL, "Expiring").task_id
        live = store.claim(BUILDER, expiring, worktree=cli.worktree)

    http_board.clock.advance(LEASE_SECONDS)
    visible = cli.data(OBSERVER, "tasks")["tasks"]
    included = cli.data(OBSERVER, "tasks", "--all")["tasks"]
    assert [row["id"] for row in visible] == [expiring, *ready[:0:-1]]
    assert [row["id"] for row in included] == [expiring, done, *ready[:1:-1]]
    assert (visible[0]["state"], included[1]["state"]) == ("stale", "done")
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT state FROM tasks WHERE id = ?", (int(expiring[1:]),)).fetchone() == ("building",)
        assert db.execute("SELECT lease_until FROM claims WHERE id = ?", (int(live.id[2:]),)).fetchone() == (
            live.lease_until,
        )
        assert db.execute("SELECT COUNT(*) FROM events WHERE type = 'state.stale'").fetchone() == (0,)


def test_decision_on_ready_task_blocks_claim_until_relay(http_board, cli):
    created = http_board.create()
    task = created["task_id"]
    ask = ("decision", "ask", task, "Choose?", "--rec", "A", "--option", "A", "--option", "B",
           "--cause", created["id"])
    asked = cli.data(COORDINATOR, *ask)
    assert asked["state"] == "blocked_owner"
    assert cli.data(COORDINATOR, *ask) == asked
    assert cli.data(BUILDER, "task", "next")["tasks"] == []
    blocked = cli.call(BUILDER, "task", "claim", task, "--worktree", str(cli.worktree))
    assert blocked.returncode == 3 and blocked.stderr.startswith("invalid_transition ")
    second = cli.call(COORDINATOR, *ask[:-1], asked["id"])
    assert second.stderr == "invalid_transition Check the current task state with board handoff T.\n"

    http_board.clock.advance(2 * LEASE_SECONDS)
    answer = ("decision", "answer", asked["data"]["decision_id"], "--relayed", "Owner says C.")
    answered = cli.data(COORDINATOR, *answer)
    assert answered["state"] == "ready"
    assert cli.data(COORDINATOR, *answer) == answered
    assert cli.data(COORDINATOR, *ask) == asked
    assert cli.data(BUILDER, "handoff", task)["open_decisions"] == []
    assert cli.data(BUILDER, "task", "claim", task, "--worktree", str(cli.worktree))["task_id"] == task


def test_decision_on_expired_task_reports_transition_hint(http_board, cli):
    task, _ = http_board.start()
    created = cli.data(COORDINATOR, "read", task)["events"][0]
    http_board.clock.advance(LEASE_SECONDS)
    reply = cli.call(COORDINATOR, "decision", "ask", task, "Choose?", "--rec", "A", "--option", "A",
                     "--option", "B", "--cause", created["id"])
    assert reply.returncode == 3
    assert reply.stderr == "invalid_transition Check the current task state with board handoff T.\n"
    assert cli.data(COORDINATOR, "handoff", task)["open_decisions"] == []


def test_coordinator_retake_confirms_without_event_or_requeue(http_board, cli):
    task = http_board.create()["task_id"]
    question = cli.data(BUILDER, "ask", task, "@coordinator", "Open question")
    cli.ok(COORDINATOR, "ack", question["id"])
    with closing(sqlite3.connect(http_board.database)) as db:
        before = db.execute("SELECT COUNT(*) FROM events").fetchone()
        reply = cli.call(COORDINATOR, "coordinator", "take", CHANNEL)
        assert reply.returncode == 0, reply.stderr
        assert reply.stdout == f"{CHANNEL} coordinator {COORDINATOR}:1 (already held)\n"
        assert cli.data(COORDINATOR, "coordinator", "take", CHANNEL) == {
            "channel": CHANNEL, "coordinator": COORDINATOR, "holder": COORDINATOR, "generation": 1, "already_held": True,
        }
        assert db.execute("SELECT COUNT(*) FROM events").fetchone() == before
        assert db.execute("SELECT acked_at FROM inbox WHERE agent = ? AND event_id = ?",
                          (COORDINATOR, int(question["id"][2:]))).fetchone()[0] is not None
