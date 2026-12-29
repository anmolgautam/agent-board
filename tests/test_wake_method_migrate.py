"""The version 18 to 19 upgrade: a wake method more, one table rebuilt, and nothing else changed."""

from collections.abc import Callable
from contextlib import closing
import hashlib
import multiprocessing
from multiprocessing.synchronize import Barrier
import os
from pathlib import Path
import re
import signal
import sqlite3
from unittest.mock import patch

import pytest

from agent_board import store_chat_owner, store_layout, store_migrate, store_schema
from agent_board.errors import IdentityConflict, MigrationFailed, SchemaNew
from agent_board.store import Store
from agent_board.store_identity import Session
from test_docs_migrate import _seed_v6
from test_store_migrate import legacy as legacy
from test_store_migrate_v5 import v4_board as v4_board
import upgrade_compare

# Written out on purpose: the code's own list must not decide which tables are checked.
_TABLE_NAMES = """
    action_results agents attachment_board_usage attachments board_control channels claims connections decisions
    doc_comments doc_versions docs event_boards events inbox op_keys parent_copies pickup_nudges pickups questions
    sessions slot_requests slot_tickets tasks team_members teams threads verdicts wake_attempts wake_budget_charges
    wake_dispatch wake_dispatch_attempts wake_dispatch_pauses wake_grants wake_older_pass wake_read_drains
    wake_reminder_sends wake_reminders wake_targets
"""
TABLES = tuple(_TABLE_NAMES.split())
DEPENDENT = ("wake_dispatch", "wake_dispatch_attempts", "wake_dispatch_pauses", "wake_reminders", "wake_reminder_sends",
             "wake_older_pass", "wake_read_drains", "wake_budget_charges", "wake_grants", "wake_attempts")
TRIGGERS = ("wake_target_generation_floor", "wake_target_generation_update", "wake_target_rebind")
_SCHEMA_TEXT = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
_PRIVATE = "a sentence that only this board may show"

# One row or more in every table, with the odd shapes that real boards hold.
_ROWS = f"""
INSERT INTO agents(name,kind,channels,owner_hash) VALUES ('owner','owner','[]','hash');
INSERT INTO agents(name,kind,channels) VALUES ('lead','claude','["general"]'),('builder','codex','["general"]');
INSERT INTO agents(rowid,name,kind,channels,joined_by,tool_name) VALUES (99,'helper','other','[]','lead','Demo CLI');
INSERT INTO sessions(name,handle,secret_hash,ended_at,end_reason,last_seen) VALUES ('lead','a','s1',5,'replaced',NULL),('lead','b','s2',NULL,NULL,9.5);
INSERT INTO channels(channel,lead,generation) VALUES ('general','lead',3);
INSERT INTO channels(channel,git_dir,repo,branch) VALUES ('attached','/test/project/.git','/test/project','main');
INSERT INTO board_control(singleton,channel) VALUES (1,'general');
INSERT INTO teams(channel,name,coordinator,generation) VALUES ('general','codex','builder',2),('general','claude',NULL,0);
INSERT INTO team_members(channel,agent,team) VALUES ('general','lead','claude'),('general','builder','codex');
INSERT INTO threads(id,channel,kind,name) VALUES (1,'general','task',NULL),(2,'general','task',NULL),(3,'general','room','leads'),
    (4,'general','doc',NULL),(77,'general','task',NULL);
DELETE FROM threads WHERE id=77;
INSERT INTO events(id,thread_id,type,author,state,created_at,cause,data,via,connection) VALUES
    (1,1,'task.create','lead','ready',100.25,NULL,'{{"brief":"First"}}','unknown',NULL),
    (2,1,'post','builder','ready',101,1,'{{"text":"broken',  'cli',NULL),
    (3,1,'review.request','builder','in_review',102,NULL,'{{}}','mcp','c-0123456789ab'),
    (4,1,'verdict','lead','passed_review',103,3,'{{}}','cli',NULL),
    (5,2,'question.ask','builder','ready',104,NULL,'{{"text":"{_PRIVATE}"}}','cli',NULL),
    (6,4,'doc.create','lead','',105,NULL,'{{}}','cli',NULL),
    (7,2,'pickup.nudge',NULL,'ready',106,NULL,'{{"target":"lead"}}','unknown',NULL),
    (40,2,'post',NULL,'ready',107,NULL,'{{}}','unknown',NULL);
DELETE FROM events WHERE id=40;
INSERT INTO tasks(id,channel,builder,reviewer,worktree,owned_files,state,review_request_id,team) VALUES
    (1,'general','builder','lead','/test/one','["a.py"]','passed_review',3,'codex'),(2,'general',NULL,NULL,NULL,'[]','ready',NULL,NULL);
INSERT INTO claims(id,task_id,agent,worktree,lease_until,superseded) VALUES
    (1,1,'builder','/test/one',50,1),(4,1,'lead','/test/two',NULL,1),(9,1,'builder','/test/one',900.5,0);
INSERT INTO inbox(rowid,agent,event_id,acked_at,handover) VALUES (12,'builder',1,100.5,1),(30,'lead',5,NULL,0),(31,'lead',2,NULL,0);
INSERT INTO questions(id,thread_id,asker,target,question,ask_event_id,route,route_name) VALUES (1,2,'builder','coordinator','{_PRIVATE}',5,'lead',NULL);
INSERT INTO decisions(id,task_id,question,recommendation,options,ask_event_id,answer,answer_event_id) VALUES
    (1,1,'Go?','Yes','not json',NULL,'Yes',4),(2,1,'Again?','No','[]',NULL,NULL,NULL);
INSERT INTO verdicts(request_id,event_id,commit_sha,result,findings) VALUES (3,4,'abc','findings','["P1: \u00e9 \u4e2d"]');
INSERT INTO action_results(agent,cause,action,result_event_id) VALUES ('lead',3,'verdict',4);
INSERT INTO pickups(id,request_id,thread_id,kind,key,target,armed_at,stage,closed_at,closed_reason) VALUES
    (1,3,1,'review','abc','lead',102,1,103,'picked'),(2,5,2,'question','Q-1',NULL,104,3,NULL,NULL);
INSERT INTO pickup_nudges(pickup_id,stage,event_id) VALUES (2,1,7);
INSERT INTO parent_copies(parent,event_id,for_agent) VALUES ('lead',5,'helper');
INSERT INTO wake_targets(rowid,agent,method,thread_uuid,state,session_handle,approved_by,generation,generation_floor,channel,repo_id,expires_at,set_at)
    VALUES (81,'builder','codex_queue','window','verified','b','owner',2,2,'general','{"a" * 32}',5000.0,100);
INSERT INTO wake_targets(agent,method,state,set_at) VALUES ('helper','none','off',100);
INSERT INTO wake_targets(rowid,agent,method,thread_uuid,state,session_handle,nonce_hash,nonce_until,set_at)
    VALUES (7,'lead','claude_channel','a binding','approved','b','nonce',700.5,99);
INSERT INTO wake_attempts(id,pickup_id,stage,agent,at,exit_code,state) VALUES (1,2,'W','builder',105,0,'sent'),(2,NULL,'H','builder',106,NULL,'timeout'),
    (3,NULL,'H','builder',107,NULL,'failed');
INSERT INTO docs(thread_id,channel,title,current_version,approval_decision) VALUES (4,'general','Guide',1,1);
INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
    VALUES (4,'general',1,'lead','First',105,'{_PRIVATE}','{"b" * 64}','upload',6);
INSERT INTO doc_comments(id,doc_id,channel,version,parent_id,author,event_id) VALUES (1,4,'general',1,NULL,'lead',6),(2,4,'general',1,1,'builder',6);
INSERT INTO slot_tickets(id,name,agent,room,ttl,held,expires_at) VALUES (1,'tests','lead',3,60,1,200),(2,'tests','builder',3,60,0,201),(8,'gone','lead',3,1,0,1);
DELETE FROM slot_tickets WHERE id=8;
INSERT INTO slot_requests(ticket,wait_until,attempt) VALUES (2,300,NULL);
INSERT INTO attachments(id,event_id,ordinal,filename,media_type,byte_size,sha256,pruned_at) VALUES (1,2,1,'a.log','text/plain',4,zeroblob(32),NULL),
    (2,2,2,'b.png','image/png',9,zeroblob(32),150);
INSERT INTO attachment_board_usage(channel,live_bytes,live_count) VALUES ('general',4,1);
INSERT INTO connections(id,secret_hash,opened_at,last_used) VALUES ('c-0123456789ab','{"c" * 64}',100,101);
INSERT INTO op_keys(actor,op,key,digest,event_id,result_json,created_at) VALUES ('lead','post','k','{"d" * 64}',2,'broken',101),
    ('helper','join','k','{"d" * 64}',NULL,'{{}}',101);
INSERT INTO wake_dispatch(agent,generation,newest_event_id,received_event_id,state) VALUES ('builder',1,3,2,'expired');
INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at,permission_reported_at) VALUES ('builder',2,5,'needs_permission',1900.5,100.5);
INSERT INTO wake_dispatch_attempts(id,agent,generation,event_id,at,state,native_item_id,coordinator_notice_id) VALUES
    (1,'builder',1,2,90,'failed',NULL,NULL),(2,'builder',2,5,91,'sent','item',7);
INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,send_count,last_sender) VALUES (1,'builder','lead',95,10,'lead');
INSERT INTO wake_read_drains(agent,generation,expected_group,forward_after,older_after,pages_left,forward_left,older_left,fence)
    VALUES ('builder',2,'forward',0,0,0,0,0,1);
INSERT INTO wake_reminders(id,agent,generation,through_event_id,open_count,baseline_at,due_at,step,state) VALUES (1,'builder',2,5,1,100,220,0,'queued');
INSERT INTO wake_older_pass(agent,generation,after_event_id,through_event_id) VALUES ('builder',2,NULL,5);
INSERT INTO wake_budget_charges(id,agent,at,dispatch_attempt_id,legacy_attempt_id) VALUES (1,'builder',91,2,NULL),(2,'builder',105,NULL,1),(3,'builder',107,NULL,3);
DELETE FROM wake_attempts WHERE id=3;
INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES ('builder',2,1,2);
INSERT INTO wake_grants(id,agent,generation,attempt_id,granted_at,expires_at) VALUES (1,'builder',2,2,100.0,120);
"""


# The same tables for a board that came from an older file. They hang on whatever agents and events it has.
_WAKE_ROWS = f"""
INSERT INTO agents(name,kind,channels) VALUES ('sample-codex','codex','[]'),('sample-claude','claude','[]'),('sample-gone','codex','[]');
INSERT INTO wake_targets(rowid,agent,method,thread_uuid,state,session_handle,generation,generation_floor,channel,repo_id,expires_at,set_at)
    SELECT 90,'sample-codex','codex_queue','sample window','verified','h',3,3,min(channel),'{"a" * 32}',5000.5,100 FROM channels;
INSERT INTO wake_targets(rowid,agent,method,thread_uuid,state,session_handle,nonce_hash,nonce_until,set_at)
    VALUES (12,'sample-claude','claude_channel','sample binding','approved','h','nonce',700.5,99);
INSERT INTO wake_targets(rowid,agent,method,state,set_at,generation_floor) VALUES (40,'sample-gone','parent','off',98.25,2);
INSERT INTO wake_attempts(id,stage,agent,at,exit_code,state) VALUES (901,'H','sample-codex',106,NULL,'timeout');
INSERT INTO wake_dispatch(agent,generation,newest_event_id,received_event_id,state) SELECT 'sample-codex',2,max(id),min(id),'expired' FROM events;
INSERT INTO wake_dispatch(agent,generation,newest_event_id,state,retry_at,permission_reported_at)
    SELECT 'sample-codex',3,max(id),'needs_permission',1900.5,100.5 FROM events;
INSERT INTO wake_dispatch_attempts(id,agent,generation,event_id,at,state,native_item_id) SELECT 902,'sample-codex',3,max(id),91,'sent','item' FROM events;
INSERT INTO wake_dispatch_pauses(thread_id,agent_low,agent_high,window_started_at,send_count,last_sender)
    SELECT min(id),'sample-claude','sample-codex',95,10,'sample-codex' FROM threads;
INSERT INTO wake_read_drains(agent,generation,expected_group,forward_after,older_after,pages_left,forward_left,older_left,fence)
    VALUES ('sample-codex',3,'forward',0,0,0,0,0,1);
INSERT INTO wake_reminders(id,agent,generation,through_event_id,open_count,baseline_at,due_at,step,state)
    SELECT 903,'sample-codex',3,max(id),1,100,220,0,'queued' FROM events;
INSERT INTO wake_older_pass(agent,generation,after_event_id,through_event_id) SELECT 'sample-codex',3,NULL,max(id) FROM events;
INSERT INTO wake_budget_charges(id,agent,at,dispatch_attempt_id,legacy_attempt_id) VALUES (904,'sample-codex',91,902,NULL),(905,'sample-codex',106,NULL,901);
INSERT INTO wake_reminder_sends(agent,generation,reminder_id,attempt_id) VALUES ('sample-codex',3,903,902);
INSERT INTO wake_grants(id,agent,generation,attempt_id,granted_at,expires_at) VALUES (906,'sample-codex',3,902,100.0,120);
"""


def _at_18() -> object:
    """Make the package behave as the version 18 build does."""
    return patch.multiple(store_migrate, SCHEMA_VERSION=18, SCHEMA=store_schema.SCHEMA_V18)


def board_v18(path: Path) -> None:
    """Create a version 18 board with rows in all 39 tables."""
    with closing(sqlite3.connect(path)) as db:
        with _at_18():
            store_migrate.initialize(db, path, 100)
        db.executescript("BEGIN;" + _ROWS + "COMMIT;")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        # Broken UTF-8 can only be written as bytes.
        with db:
            db.execute("UPDATE channels SET branch=CAST(x'ff6d61' AS TEXT) WHERE channel='attached'")


def _older(path: Path) -> None:
    """Bring an older file to version 18 with the real steps, then give it wake rows."""
    with closing(sqlite3.connect(path)) as db:
        with _at_18():
            store_migrate.initialize(db, path, 100)
        db.executescript("BEGIN;" + _WAKE_ROWS + "COMMIT;")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.fixture(params=["made at 18", "started at 3", "started at 4"])
def board(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if request.param == "made at 18":
        path = tmp_path / "board.sqlite"
        board_v18(path)
    else:
        path = request.getfixturevalue("legacy" if request.param == "started at 3" else "v4_board")[0]
        _older(path)
    assert version(path) == 18
    with closing(sqlite3.connect(path)) as db:
        assert all(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("wake_targets", *DEPENDENT))
    return path


def saved(path: Path) -> Path:
    """Copy a board, to compare it with what a later step leaves."""
    copy = path.with_name(f"saved-{path.name}")
    copy.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(copy)) as target:
        source.backup(target)
    return copy


def upgrade(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        store_migrate.initialize(db, path, 200)


def version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return int(db.execute("PRAGMA user_version").fetchone()[0])


def text(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(_SCHEMA_TEXT).fetchall()


def different(before: Path, after: Path) -> list[str]:
    return [table.name for table in upgrade_compare.compare(before, after) if not table.same]


def assert_untouched(path: Path, before: Path, number: int = 18) -> None:
    """The refused file has its old version, layout and rows, and the build that made it still opens it."""
    assert version(path) == number
    assert text(path) == text(before)
    assert different(before, path) == []
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    if number == 18:
        with _at_18(), closing(Store(path)) as store:
            assert store._db.execute("SELECT count(*) FROM agents").fetchone()[0] > 0


def assert_upgraded(path: Path, before: Path) -> None:
    """Version 19, with every table, column and rowid of the old file unchanged."""
    assert version(path) == 19
    tables = upgrade_compare.compare(before, path)
    assert [table.name for table in tables if not table.same] == []
    assert all(table.before == table.after for table in tables)
    assert {table.name for table in tables} >= {*TABLES, "sqlite_sequence"}
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert upgrade_compare.layout(path) == []


# The whole upgrade.

def test_every_table_keeps_every_row_column_and_rowid(board: Path) -> None:
    before = saved(board)
    upgrade(board)
    assert_upgraded(board, before)
    (backup,) = board.parent.glob(f"{board.name}.v18-backup-*")
    assert different(backup, board) == []
    # The version 18 build opens the automatic backup, and its contents are those of the old file.
    assert_untouched(backup, before)


def test_an_upgraded_file_and_a_new_file_have_the_same_layout(board: Path, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.sqlite"
    upgrade(fresh)
    upgrade(board)
    with closing(sqlite3.connect(board)) as db, closing(sqlite3.connect(fresh)) as new:
        assert store_layout.differences(db, store_schema.SCHEMA) == store_layout.differences(new, store_schema.SCHEMA) == []
        wake = "SELECT type,name,sql FROM sqlite_schema WHERE tbl_name='wake_targets' ORDER BY type,name"
        assert db.execute(wake).fetchall() == new.execute(wake).fetchall()


def test_a_second_open_changes_nothing(board: Path) -> None:
    upgrade(board)
    after, layout = saved(board), text(board)
    upgrade(board)
    assert different(after, board) == [] and text(board) == layout
    assert len(list(board.parent.glob(f"{board.name}.v18-backup-*"))) == 1


def test_the_new_method_is_accepted_and_no_other(board: Path) -> None:
    insert = "INSERT INTO wake_targets(agent,method,thread_uuid,state,set_at) VALUES ('sample-new',?,?,'pending',1)"
    with closing(sqlite3.connect(board)) as db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('sample-new','opencode','[]')")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, ("opencode_session", "ses_sample"))
    upgrade(board)
    with closing(sqlite3.connect(board)) as db:
        for method, chat in (("opencode_session", None), ("telegram", "x"), ("none", "x")):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(insert, (method, chat))
        db.execute(insert, ("opencode_session", "ses_sample"))


def test_the_upgrade_gives_no_agent_a_chat_and_only_an_opencode_agent_can_get_one(board: Path) -> None:
    with closing(sqlite3.connect(board)) as db, db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES ('sample-open','opencode','[]')")
    upgrade(board)
    with closing(sqlite3.connect(board)) as db:
        assert db.execute("SELECT count(*) FROM agents WHERE opencode_chat IS NOT NULL").fetchone() == (0,)
        other, = db.execute("SELECT name FROM agents WHERE kind<>'opencode' LIMIT 1").fetchone()
        for name, chat in ((other, "ses_sample"), ("sample-open", b"ses_sample")):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE agents SET opencode_chat=? WHERE name=?", (chat, name))
        db.execute("UPDATE agents SET opencode_chat='ses_sample' WHERE name='sample-open'")


def test_an_opencode_agent_from_before_the_upgrade_waits_for_the_owners_move(tmp_path: Path) -> None:
    """Its session lives on, but no chat gets a new one until the owner has named the agent's chat."""
    path, chat = tmp_path / "board.sqlite", "ses_firstchat00000Aab12"
    session = Session("sample-open", "0123456789ab", "ab" * 32)
    board_v18(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO agents(name,kind,channels) VALUES (?,'opencode','[]')", (session.name,))
        db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES (?,?,?)",
                   (session.name, session.handle, hashlib.sha256(bytes.fromhex(session.secret)).hexdigest()))
    upgrade(path)
    with closing(Store(path)) as store:
        assert store.authenticate(session).name == session.name
        for _ in range(2):
            with pytest.raises(IdentityConflict) as refused:
                store.resume(session, "opencode", opencode_chat=chat)
            assert refused.value.details == {"reason": "other_chat", "name": session.name}
        with store._write():
            store_chat_owner.move(store._db, session.name, None, chat)
        assert store.resume(session, "opencode", opencode_chat=chat).handle != session.handle


def test_the_three_triggers_still_guard_a_binding(board: Path) -> None:
    upgrade(board)
    with closing(sqlite3.connect(board)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name='wake_targets'")} == set(TRIGGERS)
        agent, generation = db.execute("SELECT agent,generation FROM wake_targets WHERE generation>0").fetchone()
        live = "SELECT state FROM wake_dispatch WHERE agent=? AND generation=?"
        assert db.execute(live, (agent, generation)).fetchone() == ("needs_permission",)
        with pytest.raises(sqlite3.IntegrityError, match="wake generation must advance"):
            db.execute("UPDATE wake_targets SET generation_floor=generation_floor-1 WHERE agent=?", (agent,))
        db.execute("UPDATE wake_targets SET thread_uuid='another chat' WHERE agent=?", (agent,))
        assert db.execute("SELECT generation,channel,repo_id,expires_at FROM wake_targets WHERE agent=?", (agent,)).fetchone() == (0, None, None, None)
        assert db.execute(live, (agent, generation)).fetchone() == ("expired",)


def test_the_dependent_rows_still_hang_on_the_rebuilt_table(board: Path) -> None:
    upgrade(board)
    with closing(sqlite3.connect(board)) as db:
        assert ("wake_targets", "CASCADE") in {(row[2], row[6]) for row in db.execute("PRAGMA foreign_key_list(wake_dispatch)")}
        db.execute("PRAGMA foreign_keys=ON")
        agent, = db.execute("SELECT agent FROM wake_targets WHERE generation>0").fetchone()
        db.execute("DELETE FROM wake_targets WHERE agent=?", (agent,))
        assert db.execute("SELECT count(*) FROM wake_dispatch WHERE agent=?", (agent,)).fetchone() == (0,)


def test_a_value_of_another_type_survives(tmp_path: Path) -> None:
    # A flexible column can hold a blob or a number that merely looks equal after a copy.
    path = tmp_path / "board.sqlite"
    board_v18(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE wake_targets SET session_handle=x'00ff',nonce_until=zeroblob(3) WHERE agent='helper'")
        db.execute("UPDATE wake_targets SET thread_uuid=CAST(x'ff61' AS TEXT) WHERE agent='lead'")
    before = saved(path)
    upgrade(path)
    assert_upgraded(path, before)


# A file with a surprise is refused and stays as it was.

def _edit(name: str, old: str, new: str) -> Callable[[sqlite3.Connection], None]:
    """Change the saved text of one object, as another build could have written it."""
    def change(db: sqlite3.Connection) -> None:
        (before,) = db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()
        assert old in before
        db.execute("PRAGMA writable_schema=ON")
        db.execute("UPDATE sqlite_schema SET sql=? WHERE name=?", (before.replace(old, new), name))
        db.execute("PRAGMA writable_schema=RESET")
    return change


def _run(*statements: str) -> Callable[[sqlite3.Connection], None]:
    def change(db: sqlite3.Connection) -> None:
        for statement in statements:
            db.execute(statement)
    return change


_TRIGGER = "CREATE TRIGGER extra AFTER INSERT ON claims BEGIN DELETE FROM claims WHERE id=NEW.id; END"
_REFUSED: dict[str, tuple[Callable[[sqlite3.Connection], None], str]] = {
    "extra table": (_run("CREATE TABLE extra(id INTEGER)"), "table extra"),
    "extra view": (_run("CREATE VIEW extra AS SELECT 1"), "view extra"),
    "extra column": (_run("ALTER TABLE claims ADD COLUMN extra TEXT"), "column claims.extra"),
    "missing column": (_run("ALTER TABLE wake_reminders DROP COLUMN transport_retries"), "column wake_reminders.transport_retries"),
    "column type": (_edit("wake_attempts", "exit_code INTEGER", "exit_code INT"), "column wake_attempts.exit_code"),
    "column default": (_edit("claims", "DEFAULT 0", "DEFAULT 1"), "column claims.superseded"),
    "column may be empty": (_edit("claims", "worktree TEXT NOT NULL", "worktree TEXT"), "column claims.worktree"),
    "column order": (_edit("channels", "repo TEXT,\n    branch TEXT", "branch TEXT,\n    repo TEXT"), "column channels.repo"),
    "extra column on the rebuilt table": (_run("ALTER TABLE wake_targets ADD COLUMN extra TEXT"), "column wake_targets.extra"),
    "extra trigger on the rebuilt table": (
        _run("CREATE TRIGGER extra AFTER DELETE ON wake_targets BEGIN DELETE FROM claims; END"), "trigger extra"),
    "extra unique index on the rebuilt table": (_run("CREATE UNIQUE INDEX extra ON wake_targets(session_handle,agent)"), "index extra"),
    "missing trigger on the rebuilt table": (_run("DROP TRIGGER wake_target_rebind"), "trigger wake_target_rebind"),
    "view of the rebuilt table": (_run("CREATE VIEW extra AS SELECT agent FROM wake_targets"), "view extra"),
    "extra trigger": (_run(_TRIGGER), "trigger extra"),
    "missing trigger": (_run("DROP TRIGGER threads_immutable_channel"), "trigger threads_immutable_channel"),
    "changed trigger": (_edit("doc_versions_no_update", "BEFORE UPDATE", "AFTER UPDATE"), "trigger doc_versions_no_update"),
    "trigger case": (_edit("doc_versions_no_update", "SELECT RAISE", "select RAISE"), "trigger doc_versions_no_update"),
    "trigger comment": (_edit("doc_versions_no_update", "BEGIN", "BEGIN -- why\n"), "trigger doc_versions_no_update"),
    "trigger text in quotes": (_edit("channels_repo_id_stable", "id cannot", "id  cannot"), "trigger channels_repo_id_stable"),
    "missing unique index": (_run("DROP INDEX slot_holder"), "index slot_holder"),
    "extra unique index": (_run("CREATE UNIQUE INDEX extra ON claims(worktree,id)"), "index extra"),
    "unique index made plain": (_run("DROP INDEX slot_holder", "CREATE INDEX slot_holder ON slot_tickets(name) WHERE held=1"), "index slot_holder"),
    "unique index condition": (_run("DROP INDEX slot_holder", "CREATE UNIQUE INDEX slot_holder ON slot_tickets(name) WHERE held=0"), "index slot_holder"),
    "unique index condition in quotes": (_edit("wake_reminders_active", "'sent'", "'sent '"), "index wake_reminders_active"),
    "unique key collation": (_edit("slot_tickets", "name TEXT NOT NULL", "name TEXT NOT NULL COLLATE NOCASE"), "unique keys slot_tickets"),
    "unique index order": (_run("DROP INDEX wake_reminders_binding", "CREATE UNIQUE INDEX wake_reminders_binding ON wake_reminders(agent,generation,id DESC)"),
                           "index wake_reminders_binding"),
    "broken reference": (_edit("claims", "REFERENCES tasks(id)", "REFERENCES threads(id)"), "references claims"),
    "missing reference": (_edit("claims", "agent TEXT NOT NULL REFERENCES agents(name)", "agent TEXT NOT NULL"), "references claims"),
    "reference action": (_edit("event_boards", " ON DELETE CASCADE", ""), "references event_boards"),
}


@pytest.mark.parametrize("case", _REFUSED)
def test_a_surprise_refuses_the_upgrade_and_leaves_the_file_alone(tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str) -> None:
    path = tmp_path / "board.sqlite"
    change, name = _REFUSED[case]
    board_v18(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        change(db)
    before = saved(path)
    with pytest.raises(MigrationFailed) as error:
        upgrade(path)
    assert error.value.details == {}
    assert "migration_failed stage=layout_v18" in caplog.messages
    assert_untouched(path, before)
    assert name in upgrade_compare.layout(path)


@pytest.mark.parametrize("change", [
    _edit("doc_versions_no_replace", "\n", "  \n\t"),
    _edit("wake_target_generation_floor", "NEW.generation = 0", "NEW.generation=0"),
    _edit("slot_holder", " WHERE held=1", "\n   WHERE  held = 1"),
    _edit("one_live_session", "sessions(name) WHERE", "sessions( name )WHERE"),
    _run("DROP INDEX events_by_thread", "CREATE INDEX extra ON claims(worktree) WHERE superseded=1"),
], ids=["line breaks", "operator", "index condition", "brackets", "plain indexes"])
def test_spaces_outside_quotes_and_plain_indexes_do_not_matter(tmp_path: Path, change: Callable[[sqlite3.Connection], None]) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        change(db)
    before = saved(path)
    upgrade(path)
    assert_upgraded(path, before)


@pytest.mark.parametrize(("left", "right", "same"), [
    ("a  =\n1", "a=1", True),
    ("f ( x , y )", "f(x,y)", True),
    ("a b", "ab", False),
    ("a > = 1", "a >= 1", False),
    ("a - -1", "a --1", False),
    ("x 'ab'", "x'ab'", False),
    ("'a' 'b'", "'a''b'", False),
    ("'a  b'", "'a b'", False),
    ('"a  b"', '"a b"', False),
    ("[a  b]", "[a b]", False),
    ("`a  b`", "`a b`", False),
    ("1 .5", "1.5", False),
    ("0 x1", "0x1", False),
    ("a -- b\nc", "a -- b c", False),
    ("a /* b  c */", "a /* b c */", False),
    ("a \u00a0 b", "a b", False),
    ("NEW.x", "new.x", False),
])
def test_only_space_between_words_is_ignored(left: str, right: str, same: bool) -> None:
    assert (store_layout._words(left) == store_layout._words(right)) is same


# A step that stops, other writers, other processes and older builds.

def _authorize(action: int, name: str, answer: int) -> Callable[..., int]:
    return lambda op, first, second, *_: answer if op == action and name in (first, second) else sqlite3.SQLITE_OK


def _on_statement(db: sqlite3.Connection, pattern: str, act: Callable[[], None]) -> None:
    """Act when SQLite starts the first statement that matches, in the middle of the upgrade."""
    db.set_trace_callback(lambda sql: act() if re.search(pattern, sql) else None)


# One point before and after each change of the step, by the statement that starts there.
_POINTS = {
    "save": r"CREATE TEMP TABLE saved_wake_targets",
    "drop": r"DROP TABLE wake_targets",
    "create": r"CREATE TABLE wake_targets",
    "columns": r"ALTER TABLE wake_targets ADD COLUMN repo_id",
    "copy back": r"INSERT INTO wake_targets",
    "compare": r"EXCEPT",
    "first trigger": r"CREATE TRIGGER wake_target_generation_floor",
    "last trigger": r"CREATE TRIGGER wake_target_rebind",
    "clean up": r"DROP TABLE temp.saved_wake_targets",
    "chat column": r"ALTER TABLE agents ADD COLUMN opencode_chat",
    "stamp": r"PRAGMA user_version=19",
}


@pytest.mark.parametrize("point", _POINTS)
def test_an_error_at_any_point_leaves_version_18_and_a_second_try_works(board: Path, point: str) -> None:
    before = saved(board)
    reached: list[str] = []
    fail: list[str] = []

    def stop() -> None:
        if not reached:
            reached.append(point)
            fail.append(point)

    def interrupt() -> int:
        # The error comes once, at the first statement that works for more than a moment.
        return int(bool(fail and fail.pop()))

    with closing(sqlite3.connect(board)) as db:
        _on_statement(db, _POINTS[point], stop)
        db.set_progress_handler(interrupt, 1)
        with pytest.raises(MigrationFailed) as error:
            store_migrate.initialize(db, board, 200)
        assert error.value.details == {}
    assert reached and not fail
    assert_untouched(board, before)
    upgrade(board)
    assert_upgraded(board, before)


@pytest.mark.parametrize(("stage", "fault"), [
    ("backup_copy", "space"),
    ("backup_publish", "link"),
    ("layout_v18", "layout"),
    ("v18_to_v19", _authorize(sqlite3.SQLITE_ALTER_TABLE, "wake_targets", sqlite3.SQLITE_DENY)),
    ("layout_v19", _authorize(sqlite3.SQLITE_CREATE_TRIGGER, "wake_target_rebind", sqlite3.SQLITE_IGNORE)),
    ("v19_copy", "UPDATE wake_targets SET session_handle=NULL WHERE agent='builder'"),
    ("v19_copy", "other type"),
    ("v19_copy", "DELETE FROM wake_targets WHERE agent='helper'"),
    ("v19_copy", "INSERT INTO wake_targets(agent,method,state,set_at) VALUES ('owner','none','off',1)"),
    ("counts", "DELETE FROM wake_grants"),
    ("fk_post", "UPDATE pickups SET thread_id=-1"),
    ("commit", _authorize(sqlite3.SQLITE_PRAGMA, "19", sqlite3.SQLITE_DENY)),
])
def test_a_failure_at_any_stage_is_named_and_a_second_try_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str, fault: str | Callable[..., int],
) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    before = saved(path)

    def broken(*_: object) -> None:
        raise OSError("injected")

    with closing(sqlite3.connect(path)) as db, monkeypatch.context() as scoped:
        if callable(fault):
            db.set_authorizer(fault)
        elif fault == "layout":
            scoped.setattr(store_layout, "differences", lambda *_: ["table x"])
        elif fault == "link":
            scoped.setattr(os, "link", broken)
        elif stage == "v19_copy":
            scoped.setattr(store_migrate, "_restore_wake_targets", _spoiled(_OTHER_TYPE if fault == "other type" else str(fault)))
        elif fault == "space":
            connect = sqlite3.connect

            def limited(database: object, *args: object, **options: object) -> sqlite3.Connection:
                made = connect(database, *args, **options)  # type: ignore[call-overload]
                if isinstance(database, Path):
                    made.execute("PRAGMA max_page_count=2")
                return made  # type: ignore[no-any-return]
            scoped.setattr(sqlite3, "connect", limited)
        else:
            step = store_migrate._STEPS[18]

            def spoiled(db: sqlite3.Connection, now: float) -> None:
                step(db, now)
                db.execute(str(fault))
            scoped.setitem(store_migrate._STEPS, 18, spoiled)
        with pytest.raises(MigrationFailed) as error:
            store_migrate.initialize(db, path, 200)
    assert error.value.details == {}
    assert f"migration_failed stage={stage}" in caplog.messages
    assert_untouched(path, before)
    upgrade(path)
    assert_upgraded(path, before)


# The saved copy is made again with one whole number where the old row had a real one.
_OTHER_TYPE = "|".join((
    "CREATE TEMP TABLE changed AS SELECT * FROM temp.saved_wake_targets",
    "DROP TABLE temp.saved_wake_targets",
    f"CREATE TEMP TABLE saved_wake_targets AS SELECT {store_migrate._WAKE_TARGET_COLUMNS.replace('set_at', 'CAST(set_at AS INTEGER) AS set_at')} FROM temp.changed",
))


def _spoiled(change: str) -> Callable[[sqlite3.Connection], None]:
    restore = store_migrate._restore_wake_targets

    def run(db: sqlite3.Connection) -> None:
        restore(db)
        for statement in change.split("|"):
            db.execute(statement)
    return run


def _killed(path: Path, point: str) -> None:
    """Upgrade in this process and die at one point, with no chance to clean up."""
    def die(*_: object) -> None:
        os.kill(os.getpid(), signal.SIGKILL)

    with closing(sqlite3.connect(path)) as db:
        # A cache of one page writes half-made changes to the file before the kill.
        db.execute("PRAGMA cache_size=1")
        db.execute("PRAGMA cache_spill=1")
        if point == "backup":
            os.link = die  # type: ignore[assignment]
        else:
            _on_statement(db, r"^COMMIT" if point == "commit" else _POINTS[point], die)
        if point == "commit":
            # The backup's own read transaction ends with a commit too. Only the stamped one counts.
            stamped: list[bool] = []

            def watch(sql: str) -> None:
                if "PRAGMA user_version=19" in sql:
                    stamped.append(True)
                elif stamped and sql.startswith("COMMIT"):
                    die()
            db.set_trace_callback(watch)
        store_migrate.initialize(db, path, 200)


@pytest.mark.parametrize("point", ["backup", *_POINTS, "commit"])
def test_a_killed_upgrade_leaves_version_18_and_a_second_try_works(board: Path, point: str) -> None:
    before = saved(board)
    worker = multiprocessing.get_context("spawn").Process(target=_killed, args=(board, point))
    worker.start()
    worker.join(timeout=30)
    assert worker.exitcode == -signal.SIGKILL
    assert_untouched(board, before)
    upgrade(board)
    assert_upgraded(board, before)


def test_a_write_after_the_backup_stops_the_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    link = os.link

    def write(source: Path, target: Path) -> None:
        link(source, target)
        with closing(sqlite3.connect(path)) as other, other:
            other.execute("UPDATE wake_targets SET set_at=123 WHERE agent='lead'")

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", write)
        with pytest.raises(MigrationFailed):
            upgrade(path)
    assert "migration_failed stage=fence" in caplog.messages
    assert version(path) == 18
    before = saved(path)
    upgrade(path)
    assert_upgraded(path, before)


def _open_together(path: Path, gate: Barrier) -> None:
    gate.wait(timeout=20)
    with closing(Store(path)) as store:
        assert store._db.execute("PRAGMA user_version").fetchone()[0] == 19


def test_two_processes_open_the_same_file_at_once(board: Path) -> None:
    before = saved(board)
    context = multiprocessing.get_context("spawn")
    gate = context.Barrier(2)
    workers = [context.Process(target=_open_together, args=(board, gate)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    assert [worker.exitcode for worker in workers] == [0, 0]
    assert_upgraded(board, before)


def test_an_older_build_refuses_the_new_file_and_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    upgrade(path)
    before = path.read_bytes()
    with _at_18(), pytest.raises(SchemaNew):
        upgrade(path)
    assert path.read_bytes() == before


def test_a_refused_older_file_stays_at_the_version_it_started_at(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v6(db)
        db.execute(_TRIGGER)
        db.commit()
    before = saved(path)
    with pytest.raises(MigrationFailed):
        upgrade(path)
    assert "migration_failed stage=layout_v18" in caplog.messages
    assert_untouched(path, before, 6)


def test_a_plain_index_on_the_rebuilt_table_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE INDEX extra ON wake_targets(state)")
    before = saved(path)
    upgrade(path)
    assert_upgraded(path, before)
    assert ("index", "extra", "wake_targets", "CREATE INDEX extra ON wake_targets(state)") in text(path)


def test_the_step_never_runs_with_foreign_keys_on(tmp_path: Path) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(MigrationFailed) as error:
            store_migrate._v18_to_v19(db, 200)
        assert error.value.details == {"stage": "v19_foreign_keys"}
        assert db.execute("SELECT count(*) FROM wake_dispatch").fetchone() == (2,)


# The number 19 alone does not let a file in.

def _refused_at_19(path: Path, caplog: pytest.LogCaptureFixture) -> None:
    before = path.read_bytes()
    with pytest.raises(MigrationFailed) as error:
        Store(path)
    assert error.value.details == {"stage": "layout_v19"}
    assert "migration_failed stage=layout_v19" in caplog.messages
    # Nothing was written, not even the journal mode.
    assert path.read_bytes() == before


def test_a_file_of_another_build_with_the_same_number_is_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript((Path(__file__).parent / "fixtures/v19-other/schema.sql").read_text())
    assert version(path) == 19
    _refused_at_19(path, caplog)


@pytest.mark.parametrize("change", [
    _edit("wake_targets", ",'opencode_session'", ""),
    _edit("wake_targets", "'opencode_session'", "'another_method'"),
    _run("DROP TRIGGER wake_target_generation_floor"),
    _run("ALTER TABLE wake_dispatch ADD COLUMN extra TEXT"),
    _run("ALTER TABLE agents DROP COLUMN opencode_chat"),
], ids=["old methods", "other methods", "missing trigger", "extra column", "no chat column"])
def test_a_changed_version_19_file_is_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture, change: Callable[[sqlite3.Connection], None]) -> None:
    path = tmp_path / "board.sqlite"
    upgrade(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        change(db)
    _refused_at_19(path, caplog)


@pytest.mark.parametrize("name", ["wake_target_rebind", "wake_targets"])
def test_a_new_file_with_a_skipped_statement_is_never_stamped(tmp_path: Path, name: str) -> None:
    path = tmp_path / "fresh.sqlite"
    with closing(sqlite3.connect(path)) as db:
        action = sqlite3.SQLITE_CREATE_TRIGGER if name == "wake_target_rebind" else sqlite3.SQLITE_ALTER_TABLE
        db.set_authorizer(_authorize(action, name, sqlite3.SQLITE_IGNORE))
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM sqlite_schema").fetchone() == (0,)


# The comparison tool.

def test_the_tool_finds_each_kind_of_change_and_prints_no_row(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    before = saved(path)
    assert upgrade_compare.main([str(before), str(path)]) == 0
    changes = {
        "claims": "UPDATE claims SET lease_until=900.75 WHERE id=9",
        "inbox": "UPDATE inbox SET rowid=300 WHERE rowid=30",
        "op_keys": "DELETE FROM op_keys WHERE actor='helper'",
        "connections": "UPDATE connections SET secret_hash=CAST(secret_hash AS BLOB)",
        "sqlite_sequence": "UPDATE sqlite_sequence SET seq=seq+1 WHERE name='events'",
        "channels": "UPDATE channels SET branch=CAST(x'fe6d61' AS TEXT) WHERE channel='attached'",
    }
    with closing(sqlite3.connect(path)) as db, db:
        for change in changes.values():
            db.execute(change)
    capsys.readouterr()
    assert upgrade_compare.main([str(before), str(path)]) == 1
    printed = capsys.readouterr().out
    assert {line.split("\t")[0] for line in printed.splitlines() if line.endswith("different")} == changes.keys()
    assert _PRIVATE not in printed
    assert {line.split("\t")[0] for line in printed.splitlines()} == {*TABLES, "directed_backfill", "sqlite_sequence"}


def test_the_layout_form_names_objects_and_leaves_the_file_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "board.sqlite"
    board_v18(path)
    assert upgrade_compare.main(["--layout", str(path)]) == 0
    with closing(sqlite3.connect(path)) as db:
        db.execute(_TRIGGER)
        db.commit()
    before = path.read_bytes()
    capsys.readouterr()
    assert upgrade_compare.main(["--layout", str(path)]) == 1
    assert capsys.readouterr().out == "trigger extra\n"
    assert path.read_bytes() == before
    upgraded = tmp_path / "fresh.sqlite"
    upgrade(upgraded)
    assert upgrade_compare.main(["--layout", str(upgraded)]) == 0
