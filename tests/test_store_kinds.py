import hashlib
import sqlite3

import pytest

from agent_board.errors import BoardError, InvalidInput, NotAllowed, TooLarge
from agent_board.store import Store
from conftest import COORDINATOR


@pytest.fixture
def store(tmp_path):
    board = Store(tmp_path / "board.db")
    try:
        yield board
    finally:
        board.close()


def test_bootstrap_sets_reserved_owner_kind(store):
    token = store.bootstrap_owner("claude")
    assert store.owner_for_token(token).kind == "owner"


def test_other_identities_cannot_have_owner_kind(store):
    store.bootstrap_owner("claude")
    with pytest.raises(InvalidInput):
        store.join("someone-else", "owner")
    with pytest.raises(NotAllowed):
        store.join("owner", "codex")


@pytest.mark.parametrize("kind", ["cursor", "opencode"])
def test_new_kinds_can_build_but_cannot_review_the_same_kind(store, kind):
    store.bootstrap_owner("claude")
    chat = {"opencode_chat": "ses_firstchat00000Aab12"} if kind == "opencode" else {}
    session = store.join("builder", kind, channels=["#work"], **chat)
    store.join("same-kind", kind, channels=["#work"], **chat)
    store.join("reviewer", "claude", channels=["#work"])
    store.coordinator_take("reviewer", "#work")
    assert store.authenticate(session).kind == kind
    with pytest.raises(NotAllowed):
        store.create_task("reviewer", "#work", "brief", team=kind, builder="builder", reviewer="same-kind")
    assert store.create_task("reviewer", "#work", "brief", team=kind, builder="builder", reviewer="reviewer")


def test_brief_and_message_caps_are_independent(board):
    brief = "é" * (32 * 1024)
    thread = board.create(brief)
    assert board.store.read_thread("owner", thread)[0].data["text"] == brief
    with pytest.raises(TooLarge):
        board.create(brief + "a")

    message = "é" * (8 * 1024)
    assert board.store.post("owner", thread, message).data["text"] == message
    with pytest.raises(TooLarge):
        board.store.post("owner", thread, message + "a")


def test_refuse_legacy_schema_and_preserve_foreign_keys(tmp_path):
    path = tmp_path / "legacy.db"
    token = "legacy-owner-test-token"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE agents (
                name TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('claude', 'codex')),
                channels TEXT NOT NULL,
                worktree TEXT,
                token_hash TEXT NOT NULL UNIQUE
            );
            CREATE TABLE linked (agent TEXT REFERENCES agents(name));
            INSERT INTO linked VALUES ('owner');
        """)
        db.execute("INSERT INTO agents VALUES ('owner', 'claude', '[]', NULL, ?)",
                   (hashlib.sha256(token.encode()).hexdigest(),))

    with pytest.raises(BoardError) as refusal:
        Store(path)
    assert refusal.value.code == "schema_old"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT agent FROM linked").fetchall() == [("owner",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_owner_decisions_are_newest_first_and_independent_of_inbox_acks(board):
    first = board.question(*board.start())
    answered = board.question(*board.start())
    newest = board.question(*board.start())
    board.store.ack("codex-builder-1", [newest.id])
    board.store.decision_answer(COORDINATOR, answered.data["decision_id"], "overall")

    owner_decisions = getattr(board.store, "owner_decisions", None)
    assert callable(owner_decisions), "The Store has no owner decision listing"
    assert owner_decisions("owner") == [newest, first]
    assert owner_decisions("owner", limit=1) == [newest]
    assert owner_decisions("owner", before=newest.id) == [first]
    assert owner_decisions("owner", answered=True) == [answered]
    assert owner_decisions("owner", answered=True, before=answered.id) == []
    with pytest.raises(NotAllowed):
        owner_decisions(COORDINATOR)


def test_owner_decision_listing_is_bounded_and_indexed(board):
    decisions = [board.question(*board.start()) for _ in range(51)]
    owner_decisions = getattr(board.store, "owner_decisions", None)
    assert callable(owner_decisions), "The Store has no bounded owner decision listing"
    assert owner_decisions("owner", limit=100) == list(reversed(decisions[1:]))
    assert owner_decisions("owner", before=decisions[1].id) == decisions[:1]
    with pytest.raises(InvalidInput):
        owner_decisions("owner", limit=0)
    with pytest.raises(InvalidInput):
        owner_decisions("owner", before="T1")
    with sqlite3.connect(board.path) as db:
        assert any(
            "ask_event_id" in sql and "WHERE answer_event_id IS NULL" in sql
            for (sql,) in db.execute(
                "SELECT sql FROM sqlite_schema WHERE type = 'index' AND tbl_name = 'decisions'"
            )
        )


def test_task_summaries_use_first_brief_line_and_require_channel_membership(board):
    old = board.create("First line\r\nMore details")
    latest, _ = board.start()
    board.store.join("private-lead", "claude", channels=["#private"])
    board.store.coordinator_take("private-lead", "#private")
    board.store.create_task("private-lead", "#private", "Other")
    board.clock.advance(601)

    list_tasks = getattr(board.store, "list_tasks", None)
    assert callable(list_tasks), "The Store has no channel task listing"
    summaries = list_tasks("codex-builder-1", "#ctx-fix")
    assert [(item.id, item.title, item.state, item.builder, item.reviewer) for item in summaries] == [
        (latest, "Clear old tool results", "stale", "codex-builder-1", "claude-reviewer"),
        (old, "First line", "ready", "codex-builder-1", "claude-reviewer"),
    ]
    assert list_tasks("owner", "#private")[0].title == "Other"
    with pytest.raises(NotAllowed):
        list_tasks("codex-builder-1", "#private")


def test_task_summaries_limit_results_and_support_empty_briefs(board):
    first = board.create()
    for _ in range(49):
        board.create()
    last = board.create("")
    list_tasks = getattr(board.store, "list_tasks", None)
    assert callable(list_tasks), "The Store has no bounded task listing"
    assert [(item.id, item.title) for item in list_tasks("owner", "#ctx-fix", limit=1)] == [(last, "")]
    summaries = list_tasks("owner", "#ctx-fix", limit=100)
    assert len(summaries) == 50 and first not in {item.id for item in summaries}
    with pytest.raises(InvalidInput):
        list_tasks("owner", "#ctx-fix", limit=0)
