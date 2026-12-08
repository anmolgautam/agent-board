"""CLI tests for reviewer pools and review acceptance over a test server."""

from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import http_board  # noqa: F401  (fixture)
from test_cli import cli  # noqa: F401  (fixture)

COMMIT = "a1b2c30"


def _requested(http_board):
    task, claim = http_board.start()
    request = http_board.ok("POST", f"/tasks/{task}/review/request", as_agent=BUILDER,
                            body={"claim_id": claim, "commit": COMMIT})
    return task, request


def test_cli_pool_member_records_the_verdict(cli, http_board):
    task, request = _requested(http_board)
    pool = cli.data(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER}, {OBSERVER.upper()}")
    assert pool["action"] == "assigned" and pool["type"] == "review.pool" and pool["data"]["members"] == [REVIEWER, OBSERVER]
    verdict = cli.ok(OBSERVER, "review", "verdict", task, "--commit", COMMIT, "--cause", request["id"], "pass", "delta ok")
    assert "verdict pass a1b2c30 delta ok" in verdict


def test_cli_pool_line_and_refusals(cli, http_board):
    task, _ = http_board.start()
    line = cli.ok(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    assert line.startswith("assigned e-") and f"reviewer pool {REVIEWER}, {OBSERVER}" in line
    mixed = cli.call(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}", "--builder", BUILDER)
    assert mixed.returncode == 2 and "board --help" in mixed.stderr  # the parser hides argument values
    refused = cli.call(OBSERVER, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    assert refused.returncode != 0 and "not_allowed" in refused.stderr


def test_cli_lead_accepts_a_delta_reviewed_in_a_post(cli, http_board):
    task, request = _requested(http_board)
    cli.ok(COORDINATOR, "task", "assign", task, "--reviewer", f"{REVIEWER},{OBSERVER}")
    post = cli.data(OBSERVER, "post", task, "Delta reviewed, no findings")
    accepted = cli.data(COORDINATOR, "review", "accept", task, "--commit", COMMIT, "--reason", "Small delta")
    assert accepted["type"] == "review.accept" and accepted["cause"] == request["id"]
    assert accepted["data"]["review_post"] == post["id"]
    assert "accepted a1b2c30" in cli.ok(COORDINATOR, "review", "accept", task, "--commit", COMMIT, "--reason", "Small delta")
    entries = cli.data(BUILDER, "wait", "--for-me", "--type", "review.accept", "--timeout", "0")["entries"]
    assert [entry["id"] for entry in entries] == [accepted["id"]]
    done = cli.data(COORDINATOR, "task", "done", task, "--merged", "d4e5f60", "--cause", accepted["id"])
    assert done["type"] == "task.done"


def test_cli_accept_refuses_a_stale_commit(cli, http_board):
    task, _ = _requested(http_board)
    cli.ok(REVIEWER, "post", task, "looked at it")
    stale = cli.call(COORDINATOR, "review", "accept", task, "--commit", "d4e5f60", "--reason", "Small delta")
    assert stale.returncode != 0 and "stale_verdict" in stale.stderr
