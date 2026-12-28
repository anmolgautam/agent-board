"""CLI tests for reviewer pools and review acceptance over a test server."""

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board  # noqa: F401  (fixture)
from test_cli import cli  # noqa: F401  (fixture)

def _requested(http_board, commit):
    task, claim = http_board.start()
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"claim_id": claim, "commit": commit})
    return task, request


def test_cli_pool_member_records_the_verdict(cli, http_board):
    commit = http_board.make_commit("Change for pooled review")
    task, request = _requested(http_board, commit)
    pool = cli.data(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER}, {OBSERVER.upper()}")
    assert pool["action"] == "assigned" and pool["type"] == "review.pool" and pool["data"]["members"] == [REVIEWER, OBSERVER]
    verdict = cli.ok(OBSERVER, "review", "verdict", task, "--commit", commit, "--cause", request["id"], "pass", "delta ok")
    assert f"verdict pass {commit} delta ok" in verdict


def test_cli_pool_line_and_refusals(cli, http_board):
    task, _ = http_board.start()
    line = cli.ok(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    assert line.startswith("assigned e-") and f"reviewer pool {REVIEWER}, {OBSERVER}" in line
    mixed = cli.call(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}", "--builder", BUILDER)
    assert mixed.returncode == 2 and mixed.stderr.startswith("usage: board task assign ")
    assert "A reviewer list is set on its own. Change the builder or team in a second command." in mixed.stderr
    assert REVIEWER not in mixed.stderr and BUILDER not in mixed.stderr  # the parser hides argument values
    refused = cli.call(OBSERVER, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    assert refused.returncode != 0 and "not_allowed" in refused.stderr


def test_cli_lead_accepts_a_delta_reviewed_in_a_post(cli, http_board):
    commit = http_board.make_commit("Change for pooled review")
    task, request = _requested(http_board, commit)
    cli.ok(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    post = cli.data(OBSERVER, "post", task, "Delta reviewed, no findings")
    accepted = cli.data(COORDINATOR, "review", "accept", task, "--commit", commit, "--reason", "Small delta")
    assert accepted["type"] == "review.accept" and accepted["cause"] == request["id"]
    assert accepted["data"]["review_post"] == post["id"]
    assert f"accepted {commit}" in cli.ok(COORDINATOR, "review", "accept", task, "--commit", commit, "--reason", "Small delta")
    entries = cli.data(BUILDER, "wait", "--for-me", "--type", "review.accept", "--timeout", "0")["entries"]
    assert [entry["id"] for entry in entries] == [accepted["id"]]
    merged = http_board.make_commit("Merge the change", parent=commit)
    done = cli.data(COORDINATOR, "task", "done", task, "--merged", merged, "--cause", accepted["id"])
    assert done["type"] == "task.done"


def test_cli_accept_refuses_a_stale_commit(cli, http_board):
    old_commit = http_board.make_commit("Old change")
    commit = http_board.make_commit("Change for pooled review", parent=old_commit)
    task, _ = _requested(http_board, commit)
    cli.ok(REVIEWER, "post", task, "looked at it")
    stale = cli.call(COORDINATOR, "review", "accept", task, "--commit", old_commit, "--reason", "Small delta")
    assert stale.returncode != 0 and "stale_verdict" in stale.stderr
