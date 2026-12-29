"""Exercise the v7 thread rebuild and document schema on disposable SQLite stores."""

from contextlib import closing
from hashlib import sha256
import shutil
import sqlite3
import stat
from time import perf_counter

import pytest

from agent_board import store_migrate, store_schema
from agent_board.errors import MigrationFailed
from agent_board.store import Store


_DOC_TABLES = {"docs", "doc_versions", "doc_comments"}
_DOC_INDEXES = {
    "docs_board",
    "docs_status",
    "docs_owner_status",
    "doc_versions_by_author",
    "doc_versions_by_source_author",
    "doc_review_requests",
    "doc_comments_top",
    "doc_comments_replies",
}
_DOC_TRIGGERS = {"doc_versions_no_update", "doc_versions_no_delete", "doc_versions_no_replace"}
_HIGH_WATER = 90_000
_EVENT = """INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,?,'ready',100,'{}') RETURNING id"""


def _seed_v6(db, *, tasks=2, events=2):
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        for statement in store_schema.SCHEMA_V6:
            db.execute(statement)
        db.execute("PRAGMA user_version=6")
        db.execute("""INSERT INTO agents(name,kind,channels) VALUES ('alice','codex','["a","b"]')""")
        db.execute("INSERT INTO channels(channel,lead) VALUES ('a','alice'), ('b','alice')")
        db.execute(
            """
            WITH RECURSIVE keys(id) AS (SELECT 1 UNION ALL SELECT id+1 FROM keys WHERE id<?)
            INSERT INTO threads(id,channel,kind) SELECT id, CASE id%2 WHEN 1 THEN 'a' ELSE 'b' END, 'task' FROM keys
        """,
            (tasks,),
        )
        db.execute("INSERT INTO tasks(id,channel,owned_files,state) SELECT id,channel,'[]','ready' FROM threads")
        db.execute("INSERT INTO threads(channel,kind,name) VALUES ('b','room','leads')")
        db.execute("INSERT INTO threads(id,channel,kind) VALUES (?,'a','task')", (_HIGH_WATER,))
        db.execute("DELETE FROM threads WHERE id=?", (_HIGH_WATER,))
        db.execute(
            """
            WITH RECURSIVE keys(id) AS (SELECT 1 UNION ALL SELECT id+1 FROM keys WHERE id<?)
            INSERT INTO events(id,thread_id,type,state,created_at,data)
            SELECT id, (id-1)%?+1, CASE id WHEN 1 THEN 'question.ask' WHEN 2 THEN 'decision.ask' ELSE 'post' END,
                   'ready',id,json_object('text','synthetic '||id) FROM keys
        """,
            (events, tasks),
        )
        db.execute("INSERT INTO claims(task_id,agent,worktree,lease_until) VALUES (1,'alice','test',200)")
        db.execute("INSERT INTO inbox(agent,event_id) VALUES ('alice',1)")
        db.execute("""INSERT INTO questions(thread_id,asker,target,question,ask_event_id,route,route_name)
                      VALUES (1,'alice','alice','Question?',1,'agent','alice')""")
        db.execute("""INSERT INTO decisions(task_id,question,recommendation,options,ask_event_id) VALUES (2,'Choose','A','[]',2)""")
        db.execute("""INSERT INTO pickups(request_id,thread_id,kind,key,target,armed_at)
                      VALUES (1,1,'question','Q-1','alice',100)""")


def _version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def _assert_current(db):
    assert _version(db) == store_schema.SCHEMA_VERSION
    assert _version(db) >= 7, "v7 migration has not run"
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def _assert_history(source, dest):
    for (table,) in source.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
        # Compare every original row, including IDs, references, event payloads and sequences.
        order = "name" if table == "sqlite_sequence" else "rowid"
        columns = "*"
        if table == "inbox" and _version(source) < 11 <= _version(dest):
            columns = "agent,event_id,acked_at,handover"
        if table == "agents" and _version(source) < 9 <= _version(dest):
            columns = "name,kind,channels,joined_by,owner_hash"
            assert dest.execute("SELECT 1 FROM agents WHERE tool_name IS NOT NULL").fetchone() is None
        elif table == "agents" and _version(source) < 19 <= _version(dest):
            columns = "name,kind,channels,joined_by,owner_hash,tool_name"
        if table == "agents" and _version(source) < 19 <= _version(dest):
            assert dest.execute("SELECT 1 FROM agents WHERE opencode_chat IS NOT NULL").fetchone() is None
        if table == "events" and _version(source) < 14 <= _version(dest):
            columns = "id,thread_id,type,author,state,created_at,cause,data"
            assert dest.execute("SELECT 1 FROM events WHERE via != 'unknown' OR connection IS NOT NULL").fetchone() is None
        if table == "channels" and _version(source) < 15 <= _version(dest):
            columns = "channel,lead,generation,git_dir,repo,branch"
        if table == "wake_targets" and _version(source) < 15 <= _version(dest):
            columns = "agent,method,thread_uuid,state,session_handle,approved_by,nonce_hash,nonce_until,set_at"
        query = f'SELECT {columns} FROM "{table}" ORDER BY {order}'
        assert all(tuple(old) == tuple(new) for old, new in zip(source.execute(query), dest.execute(query), strict=True)), table


def _backup(path):
    (backup,) = path.parent.glob(f"{path.name}.v6-backup-*")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    return backup


def _layout(db):
    # SQLite may quote the table name on rename. Compare columns and references structurally.
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    metadata = {
        (table, pragma): [tuple(row) for row in db.execute(f"SELECT * FROM pragma_{pragma}(?)", (table,))]
        for table in tables
        for pragma in ("table_info", "foreign_key_list")
    }
    objects = dict(db.execute("SELECT name,sql FROM sqlite_schema WHERE type IN ('index','trigger')"))
    return tables, metadata, objects


def test_v7_upgrade_on_realistic_copy_keeps_history_and_pinned_wal_snapshot(tmp_path):
    original = tmp_path / "original.sqlite"
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(path)) as reader:
        _seed_v6(source, tasks=10_000, events=60_000)
        source.backup(reader)
        reader.execute("PRAGMA journal_mode=WAL")
        reader.execute("PRAGMA wal_autocheckpoint=0")
        reader.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with reader:
            reader.execute(_EVENT, (10_001, "post")).fetchone()
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as main:
            assert main.execute("SELECT count(*) FROM events").fetchone() == (60_000,)

        reader.execute("BEGIN")
        assert _version(reader) == 6
        assert reader.execute("SELECT count(*) FROM events").fetchone() == (60_001,)
        start = perf_counter()
        with closing(Store(path)) as store:
            elapsed_ms = (perf_counter() - start) * 1000
            db = store._db
            _assert_current(db)
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert _version(reader) == 6
            _assert_history(reader, db)
            for table in _DOC_TABLES:
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert _version(source) == 6
        assert source.execute("SELECT count(*) FROM events").fetchone() == (60_000,)
        backup = _backup(path)
        with closing(sqlite3.connect(backup.as_uri() + "?immutable=1", uri=True)) as saved:
            assert _version(saved) == 6
            assert _layout(saved) == _layout(reader)
            _assert_history(reader, saved)
            assert saved.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        reader.rollback()
        assert _version(reader) == store_schema.SCHEMA_VERSION
        revision = reader.execute("PRAGMA data_version").fetchone()
        Store(path).close()
        assert reader.execute("PRAGMA data_version").fetchone() == revision
        assert _backup(path) == backup
    restored = tmp_path / "restored.sqlite"
    shutil.copy2(backup, restored)
    with closing(Store(restored)) as retried:
        _assert_current(retried._db)
        assert retried._db.execute("SELECT count(*) FROM event_boards").fetchone()[0] == 60_001
    print(f"v6 upgrade including backup, 10k tasks / 60,001 events, {elapsed_ms:.3f} ms")


def test_v7_fresh_and_upgrade_have_equal_structure_and_preserve_existing_objects(tmp_path):
    path = tmp_path / "v6.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v6(db)
        _, old_metadata, old_objects = _layout(db)
    with closing(Store(path)) as upgraded, closing(Store(tmp_path / "fresh.sqlite")) as fresh:
        tables, metadata, objects = _layout(upgraded._db)
        assert tables >= _DOC_TABLES
        assert objects.keys() >= _DOC_INDEXES
        assert objects.keys() >= _DOC_TRIGGERS
        assert (tables, metadata, objects) == _layout(fresh._db)
        assert old_objects.items() <= objects.items()
        for key, info in old_metadata.items():
            if key == ("agents", "table_info"):
                info = [*info, (5, "tool_name", "TEXT", 0, None, 0), (6, "opencode_chat", "TEXT", 0, None, 0)]
            if key == ("inbox", "table_info"):
                info = [*info, (4, "directed_candidate", "INTEGER", 1, "0", 0)]
            if key == ("events", "table_info"):
                info = [*info, (8, "via", "TEXT", 1, "'unknown'", 0), (9, "connection", "TEXT", 0, None, 0)]
            if key == ("channels", "table_info"):
                info = [*info, (6, "repo_id", "TEXT", 0, None, 0)]
            if key == ("wake_targets", "table_info"):
                info = [*info, (9, "generation", "INTEGER", 1, "0", 0), (10, "generation_floor", "INTEGER", 1, "0", 0),
                        (11, "channel", "TEXT", 0, None, 0), (12, "repo_id", "TEXT", 0, None, 0), (13, "expires_at", "REAL", 0, None, 0)]
            if key == ("wake_targets", "foreign_key_list"):
                # Adding a foreign key may renumber the existing entries.
                assert {row[1:] for row in metadata[key]} == {row[1:] for row in info} | {
                    (0, "channels", "channel", "channel", "NO ACTION", "NO ACTION", "NONE"),
                }
                continue
            assert metadata[key] == info


def test_rebuilt_thread_keeps_high_water_and_activity_triggers(tmp_path):
    path = tmp_path / "v6.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v6(db)
    with closing(Store(path)) as store, store._write():
        db = store._db
        doc_id = db.execute("INSERT INTO threads(channel,kind) VALUES ('a','doc') RETURNING id").fetchone()[0]
        assert doc_id == _HIGH_WATER + 1
        event_id = db.execute(_EVENT, (doc_id, "doc.create")).fetchone()[0]
        assert db.execute("SELECT board FROM event_boards WHERE event_id=?", (event_id,)).fetchone()[0] == "a"
        with pytest.raises(sqlite3.IntegrityError, match="immutable_thread_channel"):
            db.execute("UPDATE threads SET channel='b' WHERE id=?", (doc_id,))
        with pytest.raises(sqlite3.IntegrityError, match="immutable_event_thread"):
            db.execute("UPDATE events SET thread_id=2 WHERE id=?", (event_id,))
        db.execute("DELETE FROM events WHERE id=?", (event_id,))
        assert db.execute("SELECT board FROM event_boards WHERE event_id=?", (event_id,)).fetchone() is None


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "upgrade"])
def test_document_schema_keeps_room_names_exclusive_and_document_refs_scoped(tmp_path, upgrade):
    path = tmp_path / "board.sqlite"
    if upgrade:
        with closing(sqlite3.connect(path)) as db:
            _seed_v6(db)
    with closing(Store(path)) as store, store._write():
        db = store._db
        if not upgrade:
            db.execute("INSERT INTO channels(channel) VALUES ('a'),('b')")
            db.execute("""INSERT INTO agents(name,kind,channels) VALUES ('alice','codex','["a"]')""")
        doc_id = db.execute("INSERT INTO threads(channel,kind) VALUES ('a','doc') RETURNING id").fetchone()[0]
        for kind, name in (("doc", "leads"), ("task", "named"), ("room", None), ("other", None)):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                db.execute("INSERT INTO threads(channel,kind,name) VALUES ('a',?,?)", (kind, name))
        doc = "INSERT INTO docs(thread_id,channel,title,current_version) VALUES (?,?,'Guide',1)"
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(doc, (doc_id, "b"))
        db.execute(doc, (doc_id, "a"))
        assert tuple(db.execute("SELECT space,status FROM docs WHERE thread_id=?", (doc_id,)).fetchone()) == (None, "draft")
        event = db.execute(_EVENT, (doc_id, "doc.create")).fetchone()[0]
        version = """INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
                     VALUES (?,?,1,'alice','First',100,'Body',?,'upload',?)"""
        digest = sha256(b"Body").hexdigest()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(version, (doc_id, "b", digest, event))
        db.execute(version, (doc_id, "a", digest, event))
        comment = "INSERT INTO doc_comments(doc_id,channel,version,author,event_id) VALUES (?,?,?,'alice',?)"
        event = db.execute(_EVENT, (doc_id, "doc.comment")).fetchone()[0]
        for channel, number in (("b", 1), ("a", 2)):
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                db.execute(comment, (doc_id, channel, number, event))
        db.execute(comment, (doc_id, "a", 1, event))
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("fault", [None, "rename", "invalid_reference", "version", "lost_mapping", "sequence_reset"])
def test_v7_rebuild_transaction_and_foreign_key_enforcement(tmp_path, monkeypatch, caplog, fault):
    path = tmp_path / "rebuild.sqlite"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        _seed_v6(db)
        original = list(db.iterdump())
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        step = store_migrate._STEPS.get(6)
        assert step is not None, "missing v6-to-v7 migration"
        dropped = False
        denied = False

        def observe(connection, now):
            # SQLite ignores changes to foreign_keys after BEGIN.
            assert connection.in_transaction
            assert connection.execute("PRAGMA foreign_keys").fetchone() == (0,)
            step(connection, now)
            assert connection.in_transaction
            assert _version(connection) == 6
            if fault == "invalid_reference":
                # Preserve counts while invalidating a foreign key before the outer commit.
                connection.execute("UPDATE pickups SET thread_id=-1 WHERE request_id=1")
            elif fault == "lost_mapping":
                connection.execute("DELETE FROM event_boards WHERE event_id=1")
            elif fault == "sequence_reset":
                connection.execute("UPDATE sqlite_sequence SET seq=1 WHERE name='threads'")

        def authorizer(action, arg1, arg2, *_):
            nonlocal dropped, denied
            if action == sqlite3.SQLITE_DROP_TABLE and arg1 == "threads":
                dropped = True
            deny_rename = fault == "rename" and dropped and action == sqlite3.SQLITE_ALTER_TABLE
            deny_version = fault == "version" and (action, arg1, arg2) == (sqlite3.SQLITE_PRAGMA, "user_version", str(store_schema.SCHEMA_VERSION))
            if deny_rename or deny_version:
                denied = True
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        monkeypatch.setitem(store_migrate._STEPS, 6, observe)
        db.set_authorizer(authorizer)
        try:
            if fault is None:
                store_migrate.initialize(db, path, 200)
                _assert_current(db)
            else:
                with pytest.raises(MigrationFailed):
                    store_migrate.initialize(db, path, 200)
                if fault == "invalid_reference":
                    assert "migration_failed stage=fk_post" in caplog.messages
                elif fault in ("rename", "version"):
                    assert denied, f"did not reach {fault}"
                assert _version(db) == 6
                assert list(db.iterdump()) == original
        finally:
            db.set_authorizer(None)
        assert dropped
        assert not db.in_transaction
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("INSERT INTO threads(channel,kind) VALUES ('missing','task')")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with closing(sqlite3.connect(_backup(path).as_uri() + "?immutable=1", uri=True)) as saved:
            assert _version(saved) == 6
            assert list(saved.iterdump()) == original
            assert saved.execute("PRAGMA integrity_check").fetchone() == ("ok",)


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "upgrade"])
def test_replace_cannot_move_a_room_with_history_to_another_board(tmp_path, upgrade):
    path = tmp_path / "room.sqlite"
    if upgrade:
        with closing(sqlite3.connect(path)) as db:
            _seed_v6(db)
    with closing(Store(path)) as store, store._write():
        db = store._db
        if not upgrade:
            db.execute("INSERT INTO channels(channel) VALUES ('a'), ('b')")
        room = db.execute("INSERT INTO threads(channel,kind,name) VALUES ('a','room','review') RETURNING id").fetchone()[0]
        event = db.execute(_EVENT, (room, "post")).fetchone()[0]
        replace = "INSERT OR REPLACE INTO threads(id,channel,kind,name) VALUES (?,?,'room','review')"
        with pytest.raises(sqlite3.IntegrityError, match="immutable_thread_channel"):
            db.execute(replace, (room, "b"))
        db.execute(replace, (room, "a"))
        assert db.execute("SELECT channel FROM threads WHERE id=?", (room,)).fetchone()[0] == "a"
        assert db.execute("SELECT board FROM event_boards WHERE event_id=?", (event,)).fetchone()[0] == "a"


def test_rebuild_preserves_supplemental_thread_index_and_trigger(tmp_path, monkeypatch):
    # The version 19 step refuses an unknown trigger, so the older steps are tested on their own.
    monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 18)
    monkeypatch.setattr(store_schema, "SCHEMA_VERSION", 18)
    path = tmp_path / "extended.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v6(db)
        db.execute("CREATE INDEX by_kind ON threads(kind,id)")
        db.execute("""CREATE TRIGGER reserve_room BEFORE INSERT ON threads
                      WHEN NEW.name='reserved' BEGIN SELECT RAISE(ABORT,'reserved'); END""")
    with closing(Store(path)) as store:
        db = store._db
        _assert_current(db)
        assert [row[2] for row in db.execute("PRAGMA index_info(by_kind)")] == ["kind", "id"]
        with pytest.raises(sqlite3.IntegrityError, match="reserved"):
            db.execute("INSERT INTO threads(channel,kind,name) VALUES ('a','room','reserved')")


def test_rebuild_refuses_to_discard_unknown_thread_columns(tmp_path):
    path = tmp_path / "extra.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v6(db)
        db.execute("ALTER TABLE threads ADD COLUMN info TEXT DEFAULT 'preserve'")
        original = list(db.iterdump())
    with pytest.raises(MigrationFailed):
        Store(path)
    with closing(sqlite3.connect(path)) as db:
        assert _version(db) == 6
        assert list(db.iterdump()) == original


def test_empty_v6_rebuild_preserves_absent_thread_sequence(tmp_path):
    path = tmp_path / "empty.sqlite"
    with closing(sqlite3.connect(path)) as db:
        for statement in store_schema.SCHEMA_V6:
            db.execute(statement)
        db.execute("PRAGMA user_version=6")
    with closing(Store(path)) as store:
        _assert_current(store._db)
        assert store._db.execute("SELECT seq FROM sqlite_sequence WHERE name='threads'").fetchone() is None


_VERSION_INSERT = """
    INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
    VALUES (?,'a',?,'alice','Edit',100,?,?,'upload',?)
"""


@pytest.fixture(params=["fresh", "upgrade"])
def version_history(tmp_path, request):
    path = tmp_path / "history.sqlite"
    if request.param == "upgrade":
        with closing(sqlite3.connect(path)) as source:
            _seed_v6(source)
    with closing(Store(path)) as store:
        db = store._db
        with store._write():
            if request.param == "fresh":
                db.execute("INSERT INTO channels(channel) VALUES ('a')")
                db.execute("""INSERT INTO agents(name,kind,channels) VALUES ('alice','codex','["a"]')""")
            number = db.execute("INSERT INTO threads(channel,kind) VALUES ('a','doc') RETURNING id").fetchone()[0]
            db.execute("INSERT INTO docs(thread_id,channel,title,current_version) VALUES (?,'a','Guide',2)", (number,))
            for v, body in enumerate(("First", "Second"), start=1):
                event = db.execute(_EVENT, (number, "doc.create" if v == 1 else "doc.update")).fetchone()[0]
                db.execute(_VERSION_INSERT, (number, v, body, sha256(body.encode()).hexdigest(), event))
        yield db, number


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE doc_versions SET body='changed' WHERE doc_id=? AND version=1",
        "UPDATE doc_versions SET reason='changed' WHERE doc_id=? AND version=2",
        "DELETE FROM doc_versions WHERE doc_id=?",
    ],
    ids=["edit-history", "edit-latest", "delete-all-versions"],
)
def test_doc_versions_are_append_only(version_history, sql):
    db, number = version_history
    history = "SELECT * FROM doc_versions ORDER BY version"
    original = db.execute(history).fetchall()
    with pytest.raises(sqlite3.IntegrityError, match=r"^immutable_doc_version$"):
        db.execute(sql, (number,))
    assert db.execute(history).fetchall() == original


@pytest.mark.parametrize("foreign_keys", [True, False], ids=["fk-on", "fk-off"])
@pytest.mark.parametrize("kind", ["replace-key", "replace-rowid", "upsert", "duplicate"])
def test_insert_cannot_replace_document_history(version_history, foreign_keys, kind):
    db, number = version_history
    db.execute("PRAGMA recursive_triggers=OFF")
    db.execute("PRAGMA foreign_keys=ON" if foreign_keys else "PRAGMA foreign_keys=OFF")
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == foreign_keys
    select = "SELECT rowid,* FROM doc_versions ORDER BY version"
    history = db.execute(select).fetchall()
    event = db.execute(_EVENT, (number, "doc.update")).fetchone()[0]
    values = ("Third", sha256(b"Third").hexdigest(), event)
    sql = _VERSION_INSERT
    params = (number, 1, *values)
    if kind == "replace-rowid":
        # The composite key is new, but its supplied rowid belongs to version 1.
        sql = """INSERT OR REPLACE INTO doc_versions(rowid,doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
                 VALUES (?,?,'a',3,'alice','Edit',100,?,?,'upload',?)"""
        params = (history[0]["rowid"], number, *values)
    elif kind == "replace-key":
        sql = sql.replace("INSERT INTO", "INSERT OR REPLACE INTO")
    elif kind == "upsert":
        sql += " ON CONFLICT(doc_id,version) DO UPDATE SET body=excluded.body"
    with pytest.raises(sqlite3.IntegrityError, match=r"^immutable_doc_version$"):
        db.execute(sql, params)
    assert db.execute(select).fetchall() == history
    db.execute(_VERSION_INSERT, (number, 3, *values))
    appended = db.execute(select).fetchall()
    assert appended[:2] == history
    assert [(row["version"], row["body"]) for row in appended] == [(1, "First"), (2, "Second"), (3, "Third")]


def test_restored_versions_require_a_source_author(version_history):
    db, number = version_history
    event = db.execute(_EVENT, (number, "doc.restore")).fetchone()[0]
    query = """INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,source_author,event_id)
               VALUES (?,'a',3,'alice','Restore v1',100,'First',?,?,?,?)"""
    digest = sha256(b"First").hexdigest()
    for source, author, constraint in (("restore", None, "CHECK"), ("upload", "alice", "CHECK"), ("restore", "missing", "FOREIGN KEY")):
        with pytest.raises(sqlite3.IntegrityError, match=constraint):
            db.execute(query, (number, digest, source, author, event))
    db.execute(query, (number, digest, "restore", "alice", event))
    assert [r[0] for r in db.execute("SELECT source_author FROM doc_versions WHERE doc_id=? ORDER BY version", (number,))] == [None, None, "alice"]


V8_INDEXES = {"docs_space", "docs_channel_space", "doc_roots", "doc_roots_status", "doc_roots_anchor"}
V7_BODY = "# Topic\rParagraph\n\nAgain"


def seed_v7(db, *, large=False):
    """Create a v7 history with versions, long root discussions and replies."""
    docs, changes, comments = (2000, 8000, 40000) if large else (3, 2, 4)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        for sql in store_schema.SCHEMA_V7:
            db.execute(sql)
        db.execute("PRAGMA user_version=7")
        db.execute("""INSERT INTO agents(name,kind,channels) VALUES('alice','codex','["a","b"]')""")
        db.execute("INSERT INTO channels(channel,lead) VALUES ('a','alice'), ('b','alice')")
        db.executemany("INSERT INTO threads(id,channel,kind) VALUES (?,?,'doc')", ((i, "a" if i % 2 else "b") for i in range(1, docs + 1)))
        db.execute("""INSERT INTO docs(thread_id,channel,title,space,current_version)
                      SELECT id,channel,'Title '||id,CASE WHEN id%3!=0 THEN 'Product '||(id%5) END,1 FROM threads""")
        db.execute("""INSERT INTO events(id,thread_id,type,author,state,created_at,data)
                      SELECT id,id,'doc.create','alice','draft',100,'{"version":1}' FROM threads""")
        db.execute(
            """INSERT INTO doc_versions(doc_id,channel,version,author,reason,created_at,body,sha256,source,event_id)
                      SELECT id,channel,1,'alice','first',100,?,?,'upload',id FROM threads""",
            (V7_BODY, sha256(V7_BODY.encode()).hexdigest()),
        )
        for v in range(2, changes + 2):
            text = V7_BODY + str(v)
            eid = db.execute(_EVENT, (1, "doc.update")).fetchone()[0]
            db.execute(
                """INSERT INTO doc_versions(doc_id,channel,version,base_version,author,reason,created_at,body,sha256,source,event_id)
                          VALUES(1,'a',?,?,'alice','update',110,?,?,'upload',?)""",
                (v, v - 1, text, sha256(text.encode()).hexdigest(), eid),
            )
        db.execute("UPDATE docs SET current_version=? WHERE thread_id=1", (changes + 1,))
        db.execute(
            """WITH RECURSIVE ids(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM ids WHERE n<?)
                      INSERT INTO events(thread_id,type,state,author,created_at,data)
                      SELECT 1,'doc.comment','draft','alice',120+n,json_object('text','comment '||n) FROM ids""",
            (comments,),
        )
        db.execute(
            """INSERT INTO doc_comments(id,doc_id,channel,version,anchor,quote,quote_sha256,parent_id,author,event_id,status)
            SELECT n,1,'a',CASE WHEN n%3=0 THEN ? ELSE 1 END,
                CASE n%3 WHEN 0 THEN '# Topic' WHEN 1 THEN 'Topic' ELSE 'p1' END,
                CASE WHEN n%3=2 THEN 'Paragraph' ELSE '# Topic' END,
                CASE WHEN n%3=2 THEN ? ELSE ? END, CASE WHEN n%4=0 THEN 1 END, 'alice',id,
                CASE WHEN n%5=0 AND n%4!=0 THEN 'resolved' ELSE 'open' END
            FROM (SELECT id,id-? AS n FROM events WHERE type='doc.comment')""",
            (changes + 1, sha256(b"Paragraph").hexdigest(), sha256(b"# Topic").hexdigest(), docs + changes),
        )
        db.execute("UPDATE docs SET open_comments=(SELECT count(*) FROM doc_comments WHERE parent_id IS NULL AND status='open') WHERE thread_id=1")


@pytest.fixture
def target_v8(monkeypatch):
    monkeypatch.setattr(store_schema, "SCHEMA_VERSION", 8)
    monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 8)


def test_v8_index_only_upgrade_on_copy_and_old_reader(tmp_path, monkeypatch, target_v8):
    from agent_board.errors import SchemaNew

    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(tmp_path / "original.sqlite")) as src, closing(sqlite3.connect(path)) as dst:
        seed_v7(src, large=True)
        assert src.execute("SELECT count(*) FROM events").fetchone() == (50000,)
        assert src.execute("SELECT count(*) FROM docs").fetchone() == (2000,)
        src.backup(dst)
        roots = dict(src.execute("SELECT name,rootpage FROM sqlite_schema"))
        started = perf_counter()
        store_migrate.initialize(dst, path, 100)
        print(f"v8 migration {(perf_counter() - started) * 1000:.1f} ms")
        assert _version(dst) == 8
        _assert_current(dst)
        _assert_history(src, dst)
        new = dict(dst.execute("SELECT name,rootpage FROM sqlite_schema"))
        assert new.keys() - roots.keys() == V8_INDEXES
        assert roots.items() <= new.items()
        assert _version(src) == 7
        store_migrate.initialize(dst, path, 101)
        (backup,) = tmp_path.glob("copy.sqlite.v7-backup-*")
        with closing(sqlite3.connect(backup)) as saved:
            assert _version(saved) == 7
            _assert_history(src, saved)
        monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 7)
        with pytest.raises(SchemaNew):
            store_migrate.initialize(dst, path, 100)


@pytest.mark.parametrize("failure", ["deny", "ignore", "version"])
def test_v8_interruption_rolls_back_and_retry_resumes_partial_index_set(tmp_path, failure, target_v8):
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(path)) as db:
        seed_v7(db)
        db.execute("CREATE INDEX docs_space ON docs(space,thread_id)")
        before = _layout(db)

        def interrupt(action, name, value, *_):
            if action == sqlite3.SQLITE_CREATE_INDEX and name == "doc_roots_anchor" and failure != "version":
                return sqlite3.SQLITE_IGNORE if failure == "ignore" else sqlite3.SQLITE_DENY
            if failure == "version" and (action, name, value) == (sqlite3.SQLITE_PRAGMA, "user_version", "8"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(interrupt)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        db.set_authorizer(None)
        assert _version(db) == 7
        assert _layout(db) == before
        store_migrate.initialize(db, path, 101)
        assert _version(db) == 8
        assert _layout(db)[2].keys() >= V8_INDEXES


def test_v8_refuses_colliding_incorrect_partial_index(tmp_path):
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(path)) as db:
        seed_v7(db)
        db.execute("CREATE INDEX doc_roots ON doc_comments(doc_id,id) WHERE parent_id IS NOT NULL")
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        assert _version(db) == 7
