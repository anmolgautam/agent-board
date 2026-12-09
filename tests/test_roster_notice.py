"""Roster delivery through the classified Unix wait and its client."""

from contextlib import closing
from unittest.mock import Mock

import pytest

from agent_board.clock import FakeClock
from agent_board.server import _Handler, create_server
from agent_board.store import Store
from test_server_show_once import poll_once, request


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "board.sqlite"
    clock = FakeClock(100)
    with closing(Store(path, clock=clock)) as store:
        owner = store.bootstrap_owner()
    with create_server(path, port=0, clock=clock, owner_token=owner) as board:
        yield board, clock


def take_lead(board):
    session = board.store.join("claude-lead", "claude")
    board.store.lead_take(session.name, "general")
    return session


@pytest.mark.parametrize("builder_first", [False, True])
def test_join_orders_and_window_receipts(service, builder_first):
    board, clock = service
    if builder_first:
        builder = board.store.join("codex-builder", "codex")
        assert "waiting_for" not in poll_once(board, builder)
    lead = take_lead(board)
    if not builder_first:
        assert poll_once(board, lead) == {"timeout": True, "backlog": 0}
        builder = board.store.join("codex-builder", "codex")
    assert poll_once(board, builder) == {"timeout": True, "backlog": 0, "waiting_for": lead.name}
    second = board.store.join("other-builder-ui-2", "other")
    board.store.join("codex-reviewer-builder", "codex")
    board.store.join("claude-builder", "claude", channels=["private"])
    expected = {"builders": [builder.name, second.name], "more": 0}
    assert poll_once(board, lead) == {"entries": [], "roster": expected, "backlog": 0}
    clock.advance(1801)
    assert poll_once(board, lead) == {"timeout": True, "backlog": 0}
    resumed = board.store.resume(lead, "claude")
    assert poll_once(board, resumed)["roster"] == expected


def test_assignment_removes_builder_and_closed_task_allows_notice(service):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex", team="claude")
    other = board.store.join("grok-builder", "grok", team="claude")
    task = board.store.create_task(lead.name, "general", "Work", builder=builder.name)
    assert poll_once(board, lead)["roster"]["builders"] == [other.name]
    assignment = poll_once(board, builder)
    assert assignment["entries"] and "waiting_for" not in assignment
    assert "waiting_for" not in poll_once(board, builder)
    board.store.task_cancel(lead.name, task.task_id, "Finished")
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    board.store.create_task(lead.name, "general", "Next", builder=builder.name)
    resumed = board.store.resume(lead, "claude")
    assert poll_once(board, resumed)["roster"]["builders"] == [other.name]


def test_parked_lead_wait_returns_on_join(service, monkeypatch):
    from agent_board import server

    board, clock = service
    lead = take_lead(board)

    def join_during_wait(seconds):
        clock.advance(seconds)
        if clock.now() == 101:
            board.store.join("codex-builder", "codex")

    monkeypatch.setattr(server, "monotonic", clock.now)
    monkeypatch.setattr(board._changed, "wait", join_during_wait)
    reply = poll_once(board, lead, timeout=30, mode="all")
    assert reply["roster"] == {"builders": ["codex-builder"], "more": 0}
    assert clock.now() < 130


def test_partial_roster_write_is_retried(service, monkeypatch):
    board, _ = service
    lead = take_lead(board)
    board.store.join("codex-builder", "codex")
    with monkeypatch.context() as patch:
        patch.setattr(_Handler, "_send", Mock(side_effect=BrokenPipeError))
        with pytest.raises(BrokenPipeError):
            poll_once(board, lead)
    assert poll_once(board, lead)["roster"]["builders"] == ["codex-builder"]
    assert poll_once(board, lead) == {"timeout": True, "backlog": 0}


@pytest.mark.parametrize("options", [{}, {"show_once": False}])
def test_legacy_wait_bytes_with_unassigned_builder(service, options):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex")
    for session in (lead, builder):
        body = {"mode": "all", "timeout": 0, **options}
        assert request(board, session, "POST", "/wait", body, raw=True) == b'{"timeout":true}'
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]


def test_capped_names_page_through_every_builder_with_exact_remainder(service):
    board, _ = service
    lead = take_lead(board)
    names = {board.store.join(f"codex-builder-{i}", "codex").name for i in range(2, 25)}
    seen = set()
    while seen != names:
        reply = poll_once(board, lead)
        roster = reply["roster"]
        page = roster["builders"]
        assert 0 < len(page) <= 8
        assert seen.isdisjoint(page)
        seen.update(page)
        assert seen <= names
        assert roster["more"] == len(names - seen)
        assert reply["backlog"] == 0
    assert poll_once(board, lead) == {"timeout": True, "backlog": 0}


def test_roster_queries_use_channel_and_live_member_indexes(service):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex")
    statements = []
    db = board.store._db
    for session in (lead, builder):
        # Trace only the roster SELECT, which has no authentication parameters.
        db.set_trace_callback(lambda sql: statements.append(sql) if "/* wait roster */" in sql else None)
        try:
            poll_once(board, session)
        finally:
            db.set_trace_callback(None)
    assert statements
    # The window-specific predicate was released when the page finished.
    db.create_function("unseen_builder", 1, bool, deterministic=True)
    plans = [r[3] for sql in statements for r in db.execute("EXPLAIN QUERY PLAN " + sql)]
    assert any("tasks_by_channel_state" in step and "channel=? AND state=?" in step for step in plans)
    assert any("one_live_session" in step for step in plans)
    assert any("team_members" in step and "SEARCH" in step for step in plans)
    assert not any(step.split()[:2] in (["SCAN", "t"], ["SCAN", "m"], ["SCAN", "s"], ["SCAN", "a"]) for step in plans)


def test_assignment_in_another_membership_keeps_builder_off_roster(service):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex")
    other = board.store.join("other-lead", "other", channels=["second"])
    board.store.lead_take(other.name, "second")
    task = board.store.create_task(other.name, "second", "Other work")
    board.store.task_assign(other.name, task.task_id, builder=builder.name, team="other")
    assert "roster" not in poll_once(board, lead)
    assert "waiting_for" not in poll_once(board, builder)
    board.store.task_cancel(other.name, task.task_id, "Closed")
    assert poll_once(board, builder)["waiting_for"] == lead.name
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]


def test_shutdown_timeout_still_names_idle_builders_lead(service, monkeypatch):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex")
    monkeypatch.setattr(board, "_closing", True)
    assert poll_once(board, builder) == {"timeout": True, "backlog": 0, "waiting_for": lead.name}


def test_roster_and_action_share_page_with_independent_receipts(service):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex", team="claude")
    idle = board.store.join("other-builder", "other")
    task = board.store.create_task(lead.name, "general", "Work", builder=builder.name)
    post = board.store.post(builder.name, task.task_id, "@claude-lead please review")
    legacy = {"mode": "needs_me", "timeout": 0}
    before = request(board, lead, "POST", "/wait", legacy, raw=True)
    page = poll_once(board, lead)
    assert [(row["id"], row["delivery"]) for row in page["entries"]] == [(post.id, "action")]
    assert page["roster"] == {"builders": [idle.name], "more": 0}
    assert request(board, lead, "POST", "/wait", legacy, raw=True) == before
    assert poll_once(board, lead) == {"timeout": True, "backlog": 1}
