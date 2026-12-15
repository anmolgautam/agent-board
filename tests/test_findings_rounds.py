"""Findings counts survive subsequent requests, replays and passing verdicts."""

from dataclasses import asdict
import json

from agent_board import cli
from conftest import BUILDER, COORDINATOR, REVIEWER


REVIEW_COMMIT = "a" * 40


def _request(board, task, claim, commit):
    return board.store.review_request(BUILDER, task, claim.id, commit)


def _verdict(board, request, result="findings"):
    return board.store.verdict(
        REVIEWER, request.task_id, request.data["commit"], result, "Review", cause=request.id,
    )


def _wire(record):
    return json.loads(json.dumps(asdict(record)))


def _assert_rounds(store, task, count):
    handoff = store.handoff(COORDINATOR, task, snapshot=True)
    overview = next(row for row in store.task_overview(COORDINATOR) if row.id == task)
    assert handoff.findings_rounds == overview.findings_rounds == count
    text = cli._handoff(_wire(handoff))
    assert f"findings rounds: {count}" in text
    assert f"findings rounds: {count}" in cli._task_line(_wire(overview))
    assert text.count("different builder or model") == int(count >= 2)
    assert text.count("lead should record why") == int(count >= 2)


def test_counts_distinct_findings_verdicts_for_each_task_and_advises_from_second_round(board):
    store = board.store
    task, claim = board.start()
    other, other_claim = board.start()
    _verdict(board, _request(board, other, other_claim, REVIEW_COMMIT))
    _assert_rounds(store, task, 0)
    for count in range(1, 4):
        request = _request(board, task, claim, f"{count:040x}")
        _assert_rounds(store, task, count - 1)
        verdict = _verdict(board, request)
        assert _verdict(board, request) == verdict
        _assert_rounds(store, task, count)
    _verdict(board, _request(board, task, claim, "b" * 40), "pass")
    _assert_rounds(store, task, 3)
    _assert_rounds(store, other, 1)
    assert not store.handoff(COORDINATOR, task).open_findings


def test_unrouted_listing_keeps_findings_history(board):
    task, claim = board.start()
    _verdict(board, _request(board, task, claim, REVIEW_COMMIT))
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    row, = board.store.unrouted_tasks(COORDINATOR, "#ctx-fix")
    assert row.findings_rounds == 1


def test_task_overview_reads_findings_for_multiple_fixing_tasks_in_one_statement(board):
    db = board.store._db

    def start():
        task, claim = board.start()
        _verdict(board, _request(board, task, claim, REVIEW_COMMIT))

    def read(size):
        statements = []
        before = db.total_changes
        db.set_trace_callback(statements.append)
        try:
            rows = board.store.task_overview(COORDINATOR)
        finally:
            db.set_trace_callback(None)
        assert len(rows) == size
        assert all(row.findings_rounds == 1 for row in rows)
        assert db.total_changes == before
        assert sum("verdicts" in sql.lower() for sql in statements) == 1
        return len(statements)

    start()
    first = read(1)
    for _ in range(7):
        start()
    assert read(8) == first


def test_older_server_without_counts_can_still_render(board):
    task = board.create()
    handoff = _wire(board.store.handoff(COORDINATOR, task))
    overview = _wire(board.store.task_overview(COORDINATOR)[0])
    for record, render in [(handoff, cli._handoff), (overview, cli._task_line)]:
        record.pop("findings_rounds", None)
        assert "findings rounds" not in render(record)
