"""Roster delivery through the classified Unix wait and its client."""

from contextlib import closing
import sqlite3
from unittest.mock import Mock

import pytest

from agent_board import server_presence, store_roster
from agent_board.board_policy import BoardPolicyContext, resolve_board_policy
from agent_board.clock import FakeClock
from agent_board.presence import WaitTicket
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
    assert poll_once(board, resumed) == {"timeout": True, "backlog": 0}
    board.record_seen(board.capture_seen(builder.name, builder.handle))
    assert poll_once(board, resumed)["roster"] == {"builders": [builder.name], "more": 0}
    assert poll_once(board, resumed) == {"timeout": True, "backlog": 0}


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
    assert poll_once(board, builder) == {"timeout": True, "backlog": 0, "waiting_for": lead.name, "closing": True}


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


@pytest.mark.parametrize("builder_first", [False, True])
@pytest.mark.parametrize("poll_while_busy", [False, True])
def test_each_busy_to_idle_spell_returns_once(service, poll_while_busy, builder_first):
    board, _ = service
    if builder_first:
        builder = board.store.join("codex-builder", "codex")
    lead = take_lead(board)
    if not builder_first:
        builder = board.store.join("codex-builder", "codex")
    for _ in range(2):
        assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
        assert "roster" not in poll_once(board, lead)
        first = board.store.create_task(lead.name, "general", "First", team="codex", builder=builder.name)
        last = board.store.create_task(lead.name, "general", "Last", team="codex", builder=builder.name)
        board.store.task_cancel(lead.name, first.task_id, "Finished")
        if poll_while_busy:
            assert "roster" not in poll_once(board, lead)
        board.store.task_cancel(lead.name, last.task_id, "Finished")
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    assert "roster" not in poll_once(board, lead)


def test_current_snapshot_matches_who_presence_and_archive(service):
    board, clock = service
    lead = take_lead(board)
    policy = resolve_board_policy(BoardPolicyContext())
    quiet = board.store.join("other-builder", "other")
    listening = board.store.join("grok-builder", "grok")
    observed = board.store.join("codex-builder", "codex")
    archived = board.store.join("claude-builder", "claude", parent=lead)
    clock.advance(policy.helper_archive_after_seconds + 1)
    board._waits[listening.name] = WaitTicket(listening.handle, clock.now())
    for builder in (observed, archived):
        board.record_seen(board.capture_seen(builder.name, builder.handle))
    # An ended handle cannot lend its wait to the current window.
    board._waits[quiet.name] = WaitTicket("old", clock.now())
    who = board.store.who(lead.name, "general", activity=server_presence.snapshot_activity(board))
    expected = sorted(a.name for a in who.agents if a.name != lead.name and a.status in {"waiting", "active"})
    assert expected == sorted([listening.name, observed.name])
    assert poll_once(board, lead)["roster"]["builders"] == expected
    assert "roster" not in poll_once(board, lead)
    del board._waits[listening.name]
    resumed = board.store.resume(lead, "claude")
    assert poll_once(board, resumed)["roster"]["builders"] == [observed.name]


def test_history_bound_never_recycles_an_idle_notice(service, monkeypatch):
    board, _ = service
    monkeypatch.setattr(store_roster, "MAX_IN_MEMORY_BUILDERS", 2)
    lead = take_lead(board)
    builders = [board.store.join(f"codex-builder-{i}", "codex", team="claude") for i in range(12)]
    pages = [poll_once(board, lead)["roster"]["builders"] for _ in range(2)]
    assert sorted(pages[0] + pages[1]) == sorted(builder.name for builder in builders)
    receipts = board._shown.shown_builders(lead.name, lead.handle)
    assert len(receipts.names) <= store_roster.MAX_IN_MEMORY_BUILDERS
    assert board.store._db.execute("SELECT count(*) FROM temp.roster_receipts").fetchone()[0] == len(builders)
    for _ in range(2):
        assert "roster" not in poll_once(board, lead)
    task = board.store.create_task(lead.name, "general", "Work", builder=builders[-1].name)
    board.store.task_cancel(lead.name, task.task_id, "Finished")
    assert poll_once(board, lead)["roster"]["builders"] == [builders[-1].name]
    assert "roster" not in poll_once(board, lead)
    board.retire_window(lead)
    assert board.store._db.execute("SELECT count(*) FROM temp.roster_receipts").fetchone()[0] == 0


def test_lead_poll_preserves_prepared_statement(service):
    board, _ = service
    lead = take_lead(board)
    board.store.join("codex-builder", "codex")
    db = board.store._db
    # Count preparations of a distinct cacheable statement on the shared connection.
    reads = []

    def authorized(action, table, column, schema, trigger):
        if action == sqlite3.SQLITE_READ and table == "channels" and column == "generation":
            reads.append(column)
        return sqlite3.SQLITE_OK

    db.set_authorizer(authorized)
    try:
        for _ in range(3):
            db.execute("SELECT generation FROM channels LIMIT 1 /* cache probe */").fetchall()
            poll_once(board, lead)
    finally:
        db.set_authorizer(None)
    assert reads == ["generation"]


@pytest.mark.parametrize("new_page_written", [False, True])
def test_slow_write_records_only_its_own_idle_spell(service, monkeypatch, new_page_written):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex", team="claude")
    send = _Handler._send

    def finish_task_before_write(handler, *args, **kwargs):
        monkeypatch.setattr(_Handler, "_send", send)
        task = board.store.create_task(lead.name, "general", "Work", builder=builder.name)
        board.store.task_cancel(lead.name, task.task_id, "Finished")
        if new_page_written:
            assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
        return send(handler, *args, **kwargs)

    monkeypatch.setattr(_Handler, "_send", finish_task_before_write)
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    if not new_page_written:
        assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    assert "roster" not in poll_once(board, lead)


def test_late_roster_write_after_busy_poll_reannounces_builder_on_close(service, monkeypatch):
    board, _ = service
    lead = take_lead(board)
    first = board.store.join("codex-builder", "codex")
    assert poll_once(board, lead)["roster"]["builders"] == [first.name]

    task = board.store.create_task(lead.name, "general", "Work")
    builder = board.store.join("grok-builder", "grok", team="claude")
    send = _Handler._send

    def poll_while_busy_before_write(handler, *args, **kwargs):
        monkeypatch.setattr(_Handler, "_send", send)
        board.store.task_assign(lead.name, task.task_id, builder=builder.name)
        assert "roster" not in poll_once(board, lead)
        return send(handler, *args, **kwargs)

    monkeypatch.setattr(_Handler, "_send", poll_while_busy_before_write)
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    board.store.task_cancel(lead.name, task.task_id, "Finished")
    assert poll_once(board, lead).get("roster") == {"builders": [builder.name], "more": 0}
    assert "roster" not in poll_once(board, lead)


def test_quiet_then_active_preserves_receipt_until_lead_reconnects(service):
    board, clock = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex")
    clock.advance(resolve_board_policy(BoardPolicyContext()).quiet_after_seconds)
    assert poll_once(board, lead)["roster"]["builders"] == [builder.name]
    clock.advance(1)
    assert "roster" not in poll_once(board, lead)
    board.record_seen(board.capture_seen(builder.name, builder.handle))
    assert "roster" not in poll_once(board, lead)
    resumed = board.store.resume(lead, "claude")
    assert poll_once(board, resumed)["roster"]["builders"] == [builder.name]


def test_waiting_for_can_accompany_an_info_page(service):
    board, _ = service
    lead = take_lead(board)
    builder = board.store.join("codex-builder", "codex", team="claude")
    task = board.store.create_task(lead.name, "general", "Review", reviewer=builder.name)
    info = board.store.post(lead.name, task.task_id, "Progress")
    page = poll_once(board, builder, mode="all")
    assert any(row["id"] == info.id and row["delivery"] == "info" for row in page["entries"])
    assert page["waiting_for"] == lead.name


def test_bound_pending_count_skips_roster_reads(service, monkeypatch):
    board, _ = service
    lead = take_lead(board)
    roster_read = Mock(side_effect=AssertionError("unexpected roster query"))
    monkeypatch.setattr(store_roster, "read", roster_read)
    assert board.store.pending_count(lead) == 0
    roster_read.assert_not_called()


def test_reassignment_between_polls_starts_another_idle_spell(service):
    board, _ = service
    lead = take_lead(board)
    first = board.store.join("codex-builder", "codex", team="claude")
    second = board.store.join("grok-builder", "grok", team="claude")
    assert poll_once(board, lead)["roster"]["builders"] == [first.name, second.name]
    task = board.store.create_task(lead.name, "general", "Work")
    board.store.task_assign(lead.name, task.task_id, builder=first.name)
    board.store.task_assign(lead.name, task.task_id, builder=second.name)
    assert poll_once(board, lead)["roster"]["builders"] == [first.name]
    assert "roster" not in poll_once(board, lead)
