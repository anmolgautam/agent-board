"""Cancellation ends guarded commands and refuses further claim operations."""

from agent_board.store_repo import head
from conftest import BUILDER, COORDINATOR, REPLACEMENT
from helpers_server import http_board  # noqa: F401
from test_cli_run import _assert_dead, _child_pid, _finish, _start_waiting_child
from test_cli_run import run_session  # noqa: F401


def test_cancelling_task_stops_and_reaps_guarded_child(run_session):
    cli, task, _, server, _ = run_session
    process, started, finished = _start_waiting_child(cli, task)
    try:
        pid = _child_pid(started)
        event = server.store.task_cancel("reviewer", task, "Superseded")
        assert event.type == "task.cancel"
        _, stderr = process.communicate(timeout=3)
        assert process.returncode == 1
        assert stderr.startswith("claim_lost")
        _assert_dead(pid)
        assert not finished.exists()
    finally:
        _finish(process, started)


def test_cancelled_task_refuses_renew_claim_and_takeover(http_board):
    task, claim = http_board.start()
    base = f"/tasks/{task}"
    http_board.ok("POST", base + "/cancel", as_agent=COORDINATOR, body={"reason": "Superseded"})

    renewed = http_board.call("POST", base + "/renew", as_agent=BUILDER, body={"claim_id": claim})
    assert (renewed.status, renewed.data["error"]) == (409, "claim_lost")

    claimed = http_board.call("POST", "/claim", as_agent=BUILDER, body=http_board.claim_body(task))
    assert (claimed.status, claimed.data["error"]) == (409, "invalid_transition")

    takeover = http_board.call(
        "POST", base + "/takeover", as_agent=REPLACEMENT,
        body={"from_claim": claim, "worktree": str(http_board.replacement), "base": head(http_board.repo)},
    )
    assert (takeover.status, takeover.data["error"]) == (409, "claim_changed")
    assert http_board.ok("GET", base + "/handoff", as_agent=COORDINATOR)["state"] == "cancelled"
