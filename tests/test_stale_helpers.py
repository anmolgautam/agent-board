"""Idle helpers are archived at read time; leads and the host may archive; open work protects."""

import pytest

from agent_board import store_archive
from agent_board.board_policy import BoardPolicy
from agent_board.errors import InvalidInput, NotAllowed
from conftest import BUILDER, COORDINATOR, OBSERVER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401

HOUR = 3600


def _helper(board, name="idle-helper", kind="codex", *, started_by=BUILDER):
    session = board.store.join(name, kind, channels=[CHANNEL], team="claude")
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (started_by, name))
    return session


def _names(board, actor=COORDINATOR, **kwargs):
    return [agent.name for agent in board.store.who(actor, CHANNEL, **kwargs).agents]


def test_idle_helper_is_hidden_by_default_and_shown_with_all(board):
    _helper(board)
    board.clock.advance(7 * HOUR)
    assert "idle-helper" not in _names(board)
    page = board.store.who(COORDINATOR, CHANNEL, include_archived=True)
    helper = next(a for a in page.agents if a.name == "idle-helper")
    assert helper.archived and not any(a.archived for a in page.agents if a.name != "idle-helper")
    assert board.store.who(COORDINATOR, CHANNEL).archived_hidden == 1


def test_helper_idle_under_limit_stays_listed(board):
    _helper(board)
    board.clock.advance(5 * HOUR)
    assert "idle-helper" in _names(board)


def test_non_helper_is_never_archived(board):
    board.clock.advance(100 * HOUR)
    assert {BUILDER, REVIEWER, OBSERVER} <= set(_names(board))


def test_history_is_kept(board):
    _helper(board)
    count = board.store._db.execute("SELECT count(*) FROM agents WHERE name='idle-helper'").fetchone()[0]
    board.clock.advance(7 * HOUR)
    _names(board)
    assert count == 1
    assert board.store._db.execute("SELECT count(*) FROM agents WHERE name='idle-helper'").fetchone()[0] == 1


def test_returning_helper_with_proof_is_unarchived(board):
    session = _helper(board)
    board.clock.advance(7 * HOUR)
    assert "idle-helper" not in _names(board)
    board.store.resume(session, "codex")
    assert "idle-helper" in _names(board)


def test_seen_touch_unarchives(board):
    session = _helper(board)
    board.clock.advance(7 * HOUR)
    assert board.store.touch_seen("idle-helper", session.handle, board.clock.now())
    assert "idle-helper" in _names(board)


def test_configured_limit_is_clamped():
    assert BoardPolicy(helper_archive_after_seconds=1).helper_archive_after_seconds == store_archive.MIN_AFTER_SECONDS
    assert BoardPolicy(helper_archive_after_seconds=10**9).helper_archive_after_seconds == store_archive.MAX_AFTER_SECONDS
    assert BoardPolicy().helper_archive_after_seconds == 6 * HOUR


def test_custom_limit_applies(board):
    _helper(board)
    board.clock.advance(2 * HOUR)
    with board.store._read() as now:
        from agent_board import store_presence
        page = store_presence.who(
            board.store._db, COORDINATOR, CHANNEL, now=now, archive_after_seconds=HOUR,
        )
    assert "idle-helper" not in [a.name for a in page.agents]


def test_active_claim_protects(board):
    _helper(board, "claimer")
    task = board.store.create_task(COORDINATOR, CHANNEL, "x", builder="claimer", reviewer=REVIEWER, owned_files=["a/b.py"])
    from conftest import init_git
    init_git(board.worktree.parent / "claimer-wt")
    board.store.claim("claimer", task.task_id, worktree=board.worktree.parent / "claimer-wt")
    board.clock.advance(7 * HOUR)
    assert "claimer" in _names(board)


def test_open_question_protects(board):
    _helper(board, "asked")
    task, _ = board.start()
    board.store.ask(COORDINATOR, task, "asked", "what now?")
    board.clock.advance(7 * HOUR)
    assert "asked" in _names(board)


def test_cancelled_question_does_not_keep_an_idle_helper_on_the_roster(board):
    store = board.store
    for name in ("finished-helper", "task-helper", "room-helper"):
        _helper(board, name)
    cancelled, live = board.create(), board.create()
    ask = store.ask(BUILDER, cancelled, "finished-helper", "Still needed?")
    store.ask(BUILDER, live, "task-helper", "Who is reviewing?")
    store.ask(BUILDER, store.sidebar_rooms([CHANNEL])[CHANNEL], "room-helper", "Who can help?")
    store.task_cancel(COORDINATOR, cancelled, "This work ended")
    unread = store.inbox("finished-helper")
    assert ask in unread
    board.clock.advance(7 * HOUR)

    names = _names(board)
    assert "finished-helper" not in names
    assert {"task-helper", "room-helper"} <= set(names)
    assert "finished-helper" in _names(board, include_archived=True)
    assert store.inbox("finished-helper") == unread
    assert store._db.execute(
        "SELECT closed_reason FROM pickups WHERE request_id=?", (int(ask.id[2:]),),
    ).fetchone()[0] == "done"


def test_open_review_protects(board):
    _helper(board, "rev")
    task, claim = board.start()
    board.store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    with board.store._write():
        board.store._db.execute("UPDATE tasks SET reviewer='rev' WHERE id=?", (int(task.lstrip("T")),))
    board.clock.advance(7 * HOUR)
    assert "rev" in _names(board)


def test_lead_is_never_archived_even_if_helper(board):
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name=?", (BUILDER, COORDINATOR))
    board.clock.advance(100 * HOUR)
    assert COORDINATOR in _names(board, actor=BUILDER)


def test_post_to_archived_helper_is_kept_for_resume(board):
    session = _helper(board)
    board.clock.advance(7 * HOUR)
    task, _ = board.start()
    event = board.store.post(COORDINATOR, task, "@idle-helper hello")
    board.store.resume(session, "codex")

    def rows():
        return board.store._db.execute(
            "SELECT count(*) FROM inbox WHERE agent='idle-helper' AND event_id=?", (int(str(event.id).lstrip("e-")),),
        ).fetchone()[0]

    assert rows() == 1


def test_memory_seen_does_not_change_post_delivery_or_archive(board):
    _helper(board)
    board.clock.advance(7 * HOUR)
    task, _ = board.start()
    board.store.post(COORDINATOR, task, "@idle-helper hi")
    assert board.store._db.execute("SELECT count(*) FROM inbox WHERE agent='idle-helper'").fetchone()[0] == 1
    assert store_archive.idle_helpers(board.store._db, ["idle-helper"], board.clock.now(), 6 * HOUR) == {"idle-helper"}


def test_first_page_is_filled_with_live_members_not_archived_ones(board):
    for index in range(50):
        board.store.join(f"z-helper-{index:02}", "codex", channels=[CHANNEL], team="claude")
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name LIKE 'z-helper-%'", (BUILDER,))
    board.clock.advance(7 * HOUR)
    page = board.store.who(COORDINATOR, CHANNEL)
    names = [a.name for a in page.agents]
    assert COORDINATOR in names and BUILDER in names and not any(n.startswith("z-helper") for n in names)
    assert page.archived_hidden == 50


def test_presence_route_data_hides_archived(board):
    from agent_board import store_presence
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import read_presence
    _helper(board)
    board.clock.advance(7 * HOUR)
    with board.store._read() as now:
        items = read_presence(board.store._db, AllBoards(), board=None, before=None, limit=50, now=now)
    assert "idle-helper" not in [item.name for item in items] and BUILDER in [item.name for item in items]


def test_open_doc_review_protects(board):
    from agent_board import store_docs
    _helper(board, "docrev", "cursor")
    key = store_docs.create(board.store, BUILDER, CHANNEL, "Guide", "Text", "First").subject
    store_docs.request_review(board.store, BUILDER, key, 1, "docrev")
    board.clock.advance(7 * HOUR)
    assert "docrev" in _names(board)


def test_who_may_archive_names_allowed_and_refused(board):
    _helper(board)
    db = board.store._db
    assert not store_archive.may_archive(db, COORDINATOR, "idle-helper")  # channel lead
    assert store_archive.may_archive(db, "owner", "idle-helper")          # host
    assert not store_archive.may_archive(db, "guest-owner", "idle-helper")  # any non-host actor
    with pytest.raises(NotAllowed):
        store_archive.check_may_archive(db, "idle-helper", BUILDER)       # a helper cannot archive others
    with pytest.raises(NotAllowed):
        store_archive.check_may_archive(db, OBSERVER, "idle-helper")      # an ordinary member cannot
    with pytest.raises(NotAllowed):
        store_archive.check_may_archive(db, "owner", BUILDER)             # not a helper


def test_ten_times_load_stays_bounded_queries(board):
    for index in range(120):
        board.store.join(f"h{index:03}", "codex", channels=[CHANNEL], team="claude")
    with board.store._write():
        board.store._db.execute("UPDATE agents SET joined_by=? WHERE name LIKE 'h%'", (BUILDER,))
    board.clock.advance(7 * HOUR)
    statements = []
    board.store._db.set_trace_callback(statements.append)
    try:
        page = board.store.who(COORDINATOR, CHANNEL)
    finally:
        board.store._db.set_trace_callback(None)
    assert page.archived_hidden == 120
    assert not any(a.archived for a in page.agents)
    assert len([s for s in statements if s.strip().startswith(("SELECT", "WITH"))]) <= 8


def test_who_route_hides_archived_and_all_shows_them(http_board):
    from agent_board.store import Store
    from contextlib import closing
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        store.join("idle-helper", "codex", channels=[CHANNEL], team="claude")
        with store._write():
            store._db.execute("UPDATE agents SET joined_by=? WHERE name='idle-helper'", (BUILDER,))
    http_board.clock.advance(7 * HOUR)
    hidden = http_board.ok("GET", "/who", as_agent=BUILDER)
    assert "idle-helper" not in {a["name"] for a in hidden["agents"]} and hidden["archived_hidden"] == 1
    shown = http_board.ok("GET", "/who?all=1", as_agent=BUILDER)
    assert next(a for a in shown["agents"] if a["name"] == "idle-helper")["archived"] is True
    assert http_board.call("GET", "/who?all=maybe", as_agent=BUILDER).data["error"] == "invalid_input"



def test_owner_batch_hides_archived_helpers_too(board):
    _helper(board)
    board.clock.advance(7 * HOUR)
    page = board.store.who_owner([CHANNEL])[CHANNEL]
    assert "idle-helper" not in [a.name for a in page.agents] and page.archived_hidden == 1


def _archive_refused(board, name):
    with pytest.raises(InvalidInput):
        store_archive.check_may_archive(board.store._db, "owner", name)


def test_named_reviewer_stays_protected_while_the_review_waits_on_the_owner(board):
    from agent_board import store_review

    # A builder's own helper may not review its work, so the lead started this one.
    _helper(board, "rev", kind="claude", started_by=COORDINATOR)
    task, claim = board.start()
    store_review.set_pool(board.store, COORDINATOR, task, ["rev"])
    board.store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    decision = board.question(task, claim)
    assert board.store.handoff(COORDINATOR, task).state == "blocked_owner"
    board.clock.advance(7 * HOUR)
    assert "rev" in _names(board)
    _archive_refused(board, "rev")
    board.store.decision_answer(COORDINATOR, decision.data["decision_id"], "overall")
    assert "rev" in _names(board)
    _archive_refused(board, "rev")


def test_current_pool_members_stay_protected_until_the_pool_replaces_them(board):
    from agent_board import store_review

    # The first member must be allowed to review. A later one is protected whether it may or not.
    for name, parent in (("rev", COORDINATOR), ("alt", BUILDER), ("next", COORDINATOR)):
        _helper(board, name, kind="claude", started_by=parent)
    task, claim = board.start()
    store_review.set_pool(board.store, COORDINATOR, task, ["rev", "alt"])
    board.store.review_request(BUILDER, task, claim.id, "abcdef0" + "0" * 33)
    board.clock.advance(7 * HOUR)
    assert {"rev", "alt"} <= set(_names(board))
    _archive_refused(board, "alt")
    store_review.set_pool(board.store, COORDINATOR, task, ["next", "alt"])
    names = set(_names(board))
    assert {"next", "alt"} <= names and "rev" not in names
    _archive_refused(board, "alt")
    store_archive.check_may_archive(board.store._db, "owner", "rev")


def test_slot_holder_stays_protected(board):
    _helper(board, "holder")
    task = board.create()
    with board.store._write():
        board.store._db.execute(
            "INSERT INTO slot_tickets(name,agent,room,ttl,held,expires_at) VALUES ('gpu','holder',?,60,1,?)",
            (int(task.lstrip("T")), board.clock.now() + 60),
        )
    board.clock.advance(7 * HOUR)
    assert "holder" in _names(board)
    _archive_refused(board, "holder")
