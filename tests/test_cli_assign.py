"""`task assign` picks its action by the visible task state (spec 3.1), over a real CLI and server."""

from argparse import Namespace
from contextlib import closing
import shutil

import pytest

from agent_board import cli_claim, store_repo
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli  # noqa: F401
from test_cli_claim import bind_branch, go_stale, refused, state

TEAM = "next"


def events(cli, task):
    return [event["type"] for event in cli.data(COORDINATOR, "read", task, "--all", cwd=cli.worktree.parent)["events"]]


def stale_task(cli, board, *, commit=True):
    """A task whose BUILDER claim in the fixture worktree went stale, with a commit there."""
    created = board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    if commit:
        init_committed_git(cli.worktree)
    go_stale(board)
    return task, created["id"]


def unchanged(cli, task, before):
    assert events(cli, task) == before


# --- ready --------------------------------------------------------------------------------


def test_ready_new_builder_is_assigned_and_rearms_the_pickup(cli, http_board):
    task = http_board.create()["task_id"]
    line = cli.ok(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT)
    assert line.startswith("assigned e-") and f"builder {REPLACEMENT}" in line
    event = cli.data(COORDINATOR, "task", "assign", task, "--builder", BUILDER)
    assert (event["action"], event["type"], event["data"]["builder"]) == ("assigned", "task.assign", BUILDER)
    pending = cli.data(BUILDER, "wait", "--for-me", "--task", task, "--type", "task.assign", "--timeout", "0")
    assert [entry["id"] for entry in pending["entries"]][-1] == event["id"]


def test_ready_same_builder_refuses_noop_without_writing(cli, http_board):
    task = http_board.create()["task_id"]
    before = events(cli, task)
    text = refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", BUILDER),
                   "invalid_input: Nothing would change.")
    assert "Fix: Name a different builder, team or reviewer." in text
    unchanged(cli, task, before)


def test_ready_team_routes_with_a_cause_and_refuses_without(cli, http_board):
    cli.ok(COORDINATOR, "team", "create", CHANNEL, TEAM)
    created = http_board.create()
    task = created["task_id"]
    before = events(cli, task)
    refused(cli.call(COORDINATOR, "task", "assign", task, "--team", TEAM),
            "invalid_input: A stale or team change needs a cause.")
    unchanged(cli, task, before)
    event = cli.data(COORDINATOR, "task", "assign", task, "--team", TEAM, "--cause", created["id"])
    assert (event["action"], event["type"], event["data"]["team"]) == ("assigned", "task.assign", TEAM)
    refused(cli.call(COORDINATOR, "task", "assign", task, "--team", TEAM, "--cause", created["id"] + "0"),
            "not_found")
    again = cli.call(COORDINATOR, "task", "assign", task, "--team", TEAM, "--cause", event["id"])
    refused(again, "invalid_input: Nothing would change.")


def test_reviewer_change_is_assigned(cli, http_board):
    task = http_board.create()["task_id"]
    event = cli.data(COORDINATOR, "task", "assign", task, "--reviewer", OBSERVER)
    assert (event["action"], event["data"]["reviewer"]) == ("assigned", OBSERVER)


# --- busy builders ------------------------------------------------------------------------


def test_live_claim_refuses_builder_active(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    before = events(cli, task)
    text = refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT),
                   "invalid_transition: The builder holds a live claim.")
    assert "board task cancel T --reason R" in text
    unchanged(cli, task, before)


def test_in_review_refuses_builder_paused(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    cli.ok(BUILDER, "review", "request", task, "--commit", http_board.make_commit("Change under review"))
    refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT),
            "invalid_transition: The task is in review or waiting on the owner.")


# --- stale --------------------------------------------------------------------------------


def test_stale_same_builder_is_a_recovery_reset_and_reclaim_works_past_the_limit(cli, http_board):
    task, cause = stale_task(cli, http_board, commit=False)
    selector = None
    for _ in range(3):
        args = ("--as", selector) if selector else ()
        result = cli.data(None if selector else BUILDER, *args, "task", "claim", task)
        selector = f"{BUILDER}@{result['session']['handle']}"
        go_stale(http_board)
    refused(cli.call(None, "--as", selector, "task", "claim", task), "not_allowed: This review cycle used")
    line = cli.ok(COORDINATOR, "task", "assign", task, "--builder", BUILDER, "--cause", cause)
    assert line.startswith("recovery reset e-")
    assert cli.data(None, "--as", selector, "task", "claim", task)["action"] == "reclaimed"


def test_stale_same_builder_after_a_reviewer_change_still_reclaims(cli, http_board):
    task, cause = stale_task(cli, http_board, commit=False)
    assert cli.data(COORDINATOR, "task", "assign", task, "--reviewer", OBSERVER)["action"] == "assigned"
    reset = cli.data(COORDINATOR, "task", "assign", task, "--builder", BUILDER, "--cause", cause)
    assert reset["action"] == "recovery reset" and reset["data"]["recovery"] == "reset"
    assert cli.data(BUILDER, "task", "claim", task)["action"] == "reclaimed"


def test_stale_same_builder_restart_gets_a_new_generated_checkout(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    head = store_repo.head(first["worktree"])
    go_stale(http_board)
    moved = cli.data(COORDINATOR, "task", "assign", task, "--builder", BUILDER, "--restart", "--cause", created["id"])
    assert (moved["action"], moved["type"]) == ("restarted", "task.move")
    assert state(cli, task) == "ready"
    claim = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", moved["id"])
    assert claim["worktree"].endswith(f"{task}-{BUILDER}-2") and store_repo.head(claim["worktree"]) == head


def test_stale_other_builder_is_handed_over_and_must_continue_from_the_old_head(cli, http_board):
    bind_branch(http_board)
    task, cause = stale_task(cli, http_board)
    head = store_repo.head(cli.worktree)
    line = cli.ok(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT, "--cause", cause)
    assert line.startswith("handed over e-")
    moved = cli.data(COORDINATOR, "handoff", task)["last_move"]
    fresh = add_worktree(http_board.repo, http_board.replacement.parent / "without-head")
    refused(cli.call(REPLACEMENT, "task", "claim", task, "--worktree", str(fresh)), "claim_changed")
    claim = cli.data(REPLACEMENT, "task", "claim", task, "--new-worktree", "--cause", moved["id"])
    assert store_repo.head(claim["worktree"]) == head


def test_stale_team_is_moved(cli, http_board):
    cli.ok(COORDINATOR, "team", "create", CHANNEL, TEAM)
    task, cause = stale_task(cli, http_board)
    event = cli.data(COORDINATOR, "task", "assign", task, "--team", TEAM, "--cause", cause)
    assert (event["action"], event["type"], event["data"]["team"]) == ("moved", "task.move", TEAM)
    assert cli.ok(COORDINATOR, "task", "assign", task, "--reviewer", OBSERVER).startswith("assigned ")


def test_stale_with_an_unreadable_checkout_refuses_source_unreadable(cli, http_board):
    task, cause = stale_task(cli, http_board)
    before = events(cli, task)
    shutil.rmtree(cli.worktree)
    text = refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT, "--cause", cause,
                            cwd=http_board.repo),
                   "claim_changed: The stale checkout has no readable commit.")
    assert "board task cancel T --reason R" in text
    unchanged(cli, task, before)


def test_stale_without_a_cause_refuses_cause_required(cli, http_board):
    task, _ = stale_task(cli, http_board)
    before = events(cli, task)
    refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT),
            "invalid_input: A stale or team change needs a cause.")
    unchanged(cli, task, before)


def test_team_coordinator_on_a_stale_task_refuses_not_lead(cli, http_board):
    task, cause = stale_task(cli, http_board)
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        holder, generation = store._db.execute(
            "SELECT coordinator,generation FROM teams WHERE channel=? AND name=?", (CHANNEL, "claude"),
        ).fetchone()
    cli.ok(REPLACEMENT, "team", "take", CHANNEL, "claude", "--replace", "--expect", f"{holder}:{generation}")
    before = events(cli, task)
    for builder in (BUILDER, OBSERVER):
        refused(cli.call(REPLACEMENT, "task", "assign", task, "--builder", builder, "--cause", cause),
                "not_allowed: Only the channel lead can do this.")
    unchanged(cli, task, before)


def test_closed_task_refuses_invalid_transition(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    cli.ok(COORDINATOR, "task", "cancel", task, "--reason", "not needed")
    refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT), "invalid_transition")


# --- flag combinations --------------------------------------------------------------------


@pytest.mark.parametrize(("flags", "start"), [
    (("--builder", REPLACEMENT, "--restart"), "invalid_input: --restart is for the same builder."),
    (("--builder", BUILDER, "--restart", "--team", TEAM), "invalid_input: --restart keeps the team."),
    (("--restart",), "invalid_input: --restart needs the builder."),
])
def test_restart_combinations_refuse_on_a_stale_task(cli, http_board, flags, start):
    cli.ok(COORDINATOR, "team", "create", CHANNEL, TEAM)
    task, cause = stale_task(cli, http_board)
    before = events(cli, task)
    refused(cli.call(COORDINATOR, "task", "assign", task, *flags, "--cause", cause), start)
    unchanged(cli, task, before)


def test_restart_on_a_ready_task_refuses_restart_not_stale(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    before = events(cli, task)
    refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", BUILDER, "--restart", "--cause", created["id"]),
            "invalid_transition: Only a stale task can restart.")
    unchanged(cli, task, before)


def test_team_equal_to_the_current_team(cli, http_board):
    created = http_board.create()
    ready = created["task_id"]
    refused(cli.call(COORDINATOR, "task", "assign", ready, "--team", "claude", "--cause", created["id"]),
            "invalid_input: Nothing would change.")
    task, cause = stale_task(cli, http_board)
    before = events(cli, task)
    refused(cli.call(COORDINATOR, "task", "assign", task, "--team", "claude", "--cause", cause),
            "invalid_input: The task is already on that team.")
    unchanged(cli, task, before)


@pytest.mark.parametrize("flags", [
    (), ("--cause", "e-1"),
    ("--reviewer", f"{REVIEWER},{OBSERVER}", "--builder", BUILDER),
    ("--reviewer", f"{REVIEWER},{OBSERVER}", "--team", TEAM),
    ("--reviewer", f"{REVIEWER},{OBSERVER}", "--restart"),
    ("--builder", BUILDER, "--claim", "c-1"),
    ("--reviewer-pool", f"{REVIEWER},{OBSERVER}"),
])
def test_parse_errors(cli, flags):
    result = cli.call(COORDINATOR, "task", "assign", "T1", *flags)
    assert result.returncode == 2 and result.stdout == ""


# --- compare-and-set ----------------------------------------------------------------------


class _Recorder:
    def __init__(self, handoff):
        self.handoff = handoff
        self.sent = []

    def task_request(self, method, task, action, **fields):
        if action == "handoff":
            return {"task_id": task, **self.handoff}
        self.sent.append((method, task, action, {k: v for k, v in fields.items() if v is not None}))
        return {"id": "e-9", "type": "task.assign", "data": {}}


@pytest.mark.parametrize(("handoff", "expected"), [
    ({"state": "ready", "claim_id": None}, {"expected_state": "ready"}),
    ({"state": "stale", "claim_id": "c-4"}, {"expected_state": "stale", "expected_claim": "c-4"}),
])
def test_assign_sends_the_observed_state_and_claim(handoff, expected):
    session = _Recorder(handoff)
    args = Namespace(task="T2", builder=BUILDER, team=None, reviewer=None, restart=False, release_coordinator=False, cause="e-3")
    cli_claim.assign(session, args)
    [(method, task, action, fields)] = session.sent
    assert (method, task, action) == ("POST", "T2", "assign")
    assert {key: fields[key] for key in fields if key.startswith("expected_")} == expected
    assert fields["builder"] == BUILDER and fields["cause"] == "e-3" and "claim_id" not in fields


def test_assign_sends_a_pool_without_routing_fields():
    session = _Recorder({"state": "ready", "claim_id": None})
    args = Namespace(task="T2", builder=None, team=None, reviewer=f"{REVIEWER}, {OBSERVER.upper()}", restart=False,
                     cause=None)
    cli_claim.assign(session, args)
    [(_, _, action, fields)] = session.sent
    assert (action, fields) == ("reviewer-pool", {"members": [REVIEWER, OBSERVER]})


def test_assign_reports_a_changed_snapshot_with_the_handoff_fix(cli, http_board):
    task, cause = stale_task(cli, http_board)
    reply = http_board.call("POST", f"/tasks/{task}/assign", as_agent=COORDINATOR,
                            body={"builder": REPLACEMENT, "cause": cause, "expected_state": "ready"})
    assert reply.data["error"] == "claim_changed"
    from agent_board.cli_errors import fix_line
    from agent_board.errors import ClaimChanged
    line = fix_line(ClaimChanged(), Namespace(command="task", action="assign"))
    assert "board handoff T" in line


def test_reviewer_pool_with_a_cause_refuses_pool_cause(cli, http_board):
    # The pool route does not replay causes, so a retried caused command would add a second pool.
    created = http_board.create()
    task = created["task_id"]
    text = refused(cli.call(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}",
                            "--cause", created["id"]), "invalid_input: A reviewer pool takes no cause.")
    assert "Fix: Drop --cause. Set the pool with board task assign T --reviewer A,B." in text
    assert "review.pool" not in events(cli, task)
