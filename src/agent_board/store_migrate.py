"""Create current stores and migrate older stores after publishing a verified backup."""

from contextlib import closing
from datetime import datetime, UTC
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile

from . import store_directed_index, store_layout
from .errors import InvalidInput, MigrationFailed, SchemaNew, SchemaOld
from .states import closed_states_json
from .store_identity import ensure_channel
from .store_schema import (
    ATTACHMENT_TABLES,
    BOARD_CONTROL_TABLE,
    CHANNEL_TABLES,
    CHANNEL_V15_COLUMNS,
    EVENT_BOARD_TRIGGERS,
    EVENT_TABLE,
    PROVENANCE_COLUMNS,
    V14_TABLES,
    V15_TABLES,
    V16_TABLES,
    V17_COLUMNS,
    V18_COLUMNS,
    V19_COLUMNS,
    QUESTION_TABLE,
    SCHEMA,
    SCHEMA_VERSION,
    SCHEMA_V4,
    SCHEMA_V18,
    SCHEMA_V19,
    V5_TABLES,
    V6_TABLES,
    V7_TABLES,
    V8_INDEXES,
    V10_SLOTS,
    WAKE_TARGET_V12,
    WAKE_TARGET_V15_COLUMNS,
    WAKE_TARGET_V19,
    THREAD_TABLE_V7,
    TASK_TABLE,
    THREAD_INDEXES,
    MEMBER_INDEX,
)

_LOG = logging.getLogger(__name__)
_HISTORY = (
    "agents",
    "sessions",
    "tasks",
    "claims",
    "events",
    "inbox",
    "questions",
    "decisions",
    "verdicts",
    "action_results",
)


_V4_ROLES = ("channels", "teams", "team_members", "threads", "board_control")


def _counts(db: sqlite3.Connection, version: int) -> dict[str, int]:
    tables: tuple[str, ...] = _HISTORY
    if version == 3:
        tables += ("coordinators",)
    else:
        # Early v4 stores may predate board_control.
        tables += tuple(t for t in _V4_ROLES if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (t,)).fetchone())
    if version >= 5:
        tables += ("pickups", "pickup_nudges", "parent_copies", "wake_targets", "wake_attempts")
    if version >= 6:
        tables += ("event_boards",)
    if version >= 7:
        tables += ("docs", "doc_versions", "doc_comments")
    if version >= 10:
        tables += ("slot_tickets", "slot_requests")
    if version >= 13:
        tables += ("attachments", "attachment_board_usage")
    if version >= 14:
        tables += ("connections", "op_keys")
    if version >= 15:
        tables += ("wake_dispatch", "wake_dispatch_attempts", "wake_dispatch_pauses")
    if version >= 16:
        tables += ("wake_reminders", "wake_older_pass", "wake_budget_charges", "wake_grants", "wake_reminder_sends", "wake_read_drains")
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}


def _event_history(db: sqlite3.Connection) -> tuple[int | None, tuple[int, ...]]:
    highest = db.execute("SELECT max(id) FROM events").fetchone()[0]
    sequence = tuple(row[0] for row in db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'"))
    return highest, sequence


def _thread_sequence(db: sqlite3.Connection) -> tuple[int, ...]:
    return tuple(row[0] for row in db.execute("SELECT seq FROM sqlite_sequence WHERE name='threads'"))


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _statements(db: sqlite3.Connection, statements: tuple[str, ...]) -> None:
    # These schema constants contain plain DDL. executescript would implicitly commit.
    for statement in statements:
        db.execute(statement)


def _publish(db: sqlite3.Connection, path: Path, counts: dict[str, int], now: float, version: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.v{version}-", dir=path.parent)
    os.close(fd)
    temp = Path(temporary)
    stage = "backup_copy"
    try:
        with closing(sqlite3.connect(temp)) as target:
            db.backup(target)
        stage = "backup_verify"
        # immutable opens the main file alone, ignoring any journal/WAL sidecars.
        with closing(sqlite3.connect(temp.as_uri() + "?immutable=1", uri=True)) as snapshot:
            if (
                _version(snapshot) != version
                or _counts(snapshot, version) != counts
                or _event_history(snapshot) != _event_history(db)
                or _thread_sequence(snapshot) != _thread_sequence(db)
                or snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            ):
                raise MigrationFailed()
        stage = "backup_sync"
        with temp.open("rb") as handle:
            os.fsync(handle.fileno())
        stamp = datetime.fromtimestamp(now, UTC).strftime("%Y%m%dT%H%M%SZ")
        stage = "backup_publish"
        os.link(temp, path.with_name(f"{path.name}.v{version}-backup-{stamp}-{secrets.token_hex(8)}"))
        temp.unlink()
        stage = "directory_sync"
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except (MigrationFailed, OSError, sqlite3.Error):
        raise MigrationFailed(stage=stage) from None
    finally:
        temp.unlink(missing_ok=True)


def _backfill_members(db: sqlite3.Connection) -> None:
    db.execute("""
        INSERT OR IGNORE INTO teams(channel, name, coordinator, generation)
        SELECT DISTINCT c.channel, a.kind,
            CASE WHEN a.kind = leader.kind THEN c.lead END, a.kind IS leader.kind
        FROM agents a, json_each(a.channels) j JOIN channels c ON c.channel=j.value
        LEFT JOIN agents leader ON leader.name=c.lead WHERE a.name != 'owner'
    """)
    db.execute("""
        WITH RECURSIVE members(channel,agent,kind,parent) AS (
            SELECT DISTINCT j.value, a.name, coalesce(existing.team,a.kind), a.joined_by
            FROM agents a, json_each(a.channels) j LEFT JOIN team_members existing
            ON existing.channel=j.value AND existing.agent=a.name WHERE a.name != 'owner'
        ), assigned(channel,agent,team) AS (
            SELECT m.channel,m.agent,m.kind FROM members m WHERE NOT EXISTS (
                SELECT 1 FROM members p WHERE p.channel=m.channel AND p.agent=m.parent
            )
            UNION ALL
            SELECT m.channel,m.agent,coalesce(existing.team,p.team) FROM members m JOIN assigned p
            ON m.channel=p.channel AND m.parent=p.agent LEFT JOIN team_members existing
            ON existing.channel=m.channel AND existing.agent=m.agent
        )
        INSERT OR IGNORE INTO team_members(channel,agent,team) SELECT channel,agent,team FROM assigned
    """)


def _backfill_channels(db: sqlite3.Connection) -> None:
    _statements(db, CHANNEL_TABLES)
    db.execute("""
        INSERT INTO channels(channel, lead, generation)
        SELECT sources.channel, c.agent, c.agent IS NOT NULL FROM (
            SELECT j.value AS channel FROM agents a, json_each(a.channels) j WHERE a.name != 'owner'
            UNION SELECT channel FROM coordinators UNION SELECT channel FROM tasks
        ) sources LEFT JOIN coordinators c USING (channel)
    """)
    _backfill_members(db)
    db.execute("INSERT INTO threads(id,channel,kind) SELECT id,channel,'task' FROM tasks")
    db.execute("""INSERT INTO threads(channel,kind,name)
                  SELECT channel,'room','leads' FROM channels ORDER BY channel""")


def _backfill_v3_control(db: sqlite3.Connection) -> None:
    # v3 has no channel table or join timestamp. Use the earliest member's
    # insertion order and membership position, then task and coordinator order
    # for channels with no recorded membership.
    db.execute("""
        WITH memberships AS (
            SELECT j.value AS channel, a.rowid AS agent_order, CAST(j.key AS INTEGER) AS channel_order
            FROM agents a, json_each(a.channels) j WHERE a.name != 'owner'
        ), first_tasks AS (
            SELECT channel, min(id) AS task_id FROM tasks GROUP BY channel
        )
        INSERT INTO board_control(singleton, channel)
        SELECT 1, c.channel FROM coordinators c
        LEFT JOIN memberships m ON m.channel=c.channel
        LEFT JOIN first_tasks t ON t.channel=c.channel
        ORDER BY m.agent_order IS NULL, m.agent_order, m.channel_order,
                 t.task_id IS NULL, t.task_id, c.rowid
        LIMIT 1
    """)


def _backfill_v4_control(db: sqlite3.Connection) -> None:
    # Table presence marks the migration even when no eligible lead existed.
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='board_control'").fetchone():
        return
    db.execute(BOARD_CONTROL_TABLE)
    db.execute("""
        INSERT INTO board_control(singleton, channel)
        SELECT 1, channel FROM channels WHERE lead IS NOT NULL ORDER BY rowid LIMIT 1
    """)


def _rebuild(db: sqlite3.Connection) -> None:
    db.execute(TASK_TABLE.format(table="new_tasks"))
    db.execute("""
        INSERT INTO new_tasks
        SELECT t.*, m.team, NULL, NULL FROM tasks t LEFT JOIN team_members m
        ON m.channel=t.channel AND m.agent=t.builder
    """)
    db.execute(QUESTION_TABLE.format(table="new_questions"))
    db.execute("""
        INSERT INTO new_questions
        SELECT q.*, CASE target WHEN 'coordinator' THEN 'lead' ELSE 'agent' END,
               nullif(target, 'coordinator') FROM questions q
    """)
    db.execute(EVENT_TABLE.format(table="new_events"))
    db.execute("""
        INSERT INTO new_events
        SELECT id, coalesce(task_id, (SELECT id FROM threads WHERE name='leads'
                   AND channel=json_extract(e.data, '$.channel'))),
               CASE type WHEN 'state.stale' THEN 'claim.stale' WHEN 'takeover' THEN 'claim.taken_over'
                         ELSE type END, author, state, created_at, cause, data FROM events e
    """)
    sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
    for table in ("tasks", "events", "questions"):
        db.execute(f"DROP TABLE {table}")
        db.execute(f"ALTER TABLE new_{table} RENAME TO {table}")
    if sequence:
        db.execute("UPDATE sqlite_sequence SET seq=max(seq, ?) WHERE name='events'", (sequence[0],))
    else:
        db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
    _statements(db, THREAD_INDEXES)
    db.execute("ALTER TABLE sessions ADD COLUMN last_seen REAL")
    db.execute("ALTER TABLE verdicts ADD COLUMN findings TEXT NOT NULL DEFAULT '[]'")
    db.execute("""UPDATE action_results SET action = CASE action
                  WHEN 'takeover' THEN 'claim.taken_over' ELSE 'claim.stale' END
                  WHERE action IN ('state.stale','takeover')""")
    db.execute("DROP TABLE coordinators")


def _v3_to_v4(db: sqlite3.Connection, now: float) -> None:
    _backfill_channels(db)
    _backfill_v3_control(db)
    _rebuild(db)


def _repair_v4(db: sqlite3.Connection) -> None:
    _backfill_v4_control(db)
    # Early v4 created a leads room only on coordinator replacement.
    missing = db.execute("""
        SELECT channel FROM channels UNION
        SELECT j.value FROM agents a, json_each(a.channels) j WHERE a.name != 'owner'
        EXCEPT SELECT channel FROM threads WHERE kind='room' AND name='leads'
    """)
    for (channel,) in missing:
        ensure_channel(db, channel)
    # A1/A2 v4 writers could join or bind a builder without recording a team.
    # Installing the membership lookup index marks this one-time transactional repair.
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='team_members_by_team'").fetchone():
        _backfill_members(db)
        db.execute("""UPDATE tasks AS t SET team=m.team FROM team_members m
                      WHERE t.team IS NULL AND m.agent=t.builder AND m.channel=t.channel""")
        db.execute(MEMBER_INDEX)


def _audit_v4(db: sqlite3.Connection) -> None:
    # Compare structural metadata. SQLite can rewrite the CREATE text on rename;
    # additional indexes (including inbox_acked) are compatible with this step.
    with closing(sqlite3.connect(":memory:")) as expected:
        _statements(expected, SCHEMA_V4)
        for table in (*_HISTORY, *_V4_ROLES):
            for pragma in ("table_info", "foreign_key_list"):
                sql = f"PRAGMA {pragma}({table})"
                if [tuple(row) for row in db.execute(sql)] != expected.execute(sql).fetchall():
                    raise MigrationFailed(stage="layout_v4")
        sql = "SELECT name FROM pragma_index_info('team_members_by_team') ORDER BY seqno"
        if [tuple(row) for row in db.execute(sql)] != expected.execute(sql).fetchall() or not db.execute(
            """SELECT 1 FROM pragma_index_list('team_members')
               WHERE name='team_members_by_team' AND partial=0 AND "unique"=0"""
        ).fetchone():
            raise MigrationFailed(stage="layout_v4")


def _backfill_pickups(db: sqlite3.Connection, now: float) -> None:
    db.execute(
        """
        WITH obligations(request, thread, kind, key, target, paused) AS (
            SELECT t.review_request_id, t.id, 'review', t.review_commit, t.reviewer,
                   t.state = 'blocked_owner'
              FROM tasks t
             WHERE (t.state = 'in_review' OR (t.state = 'blocked_owner' AND t.resume_state = 'in_review'))
               AND t.review_request_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM verdicts WHERE request_id=t.review_request_id)
            UNION ALL
            SELECT q.ask_event_id, q.thread_id, 'question', 'Q-' || q.id,
                   CASE q.route WHEN 'lead' THEN c.lead WHEN 'team' THEN tm.coordinator
                                ELSE q.route_name END,
                   t.state IS 'blocked_owner'
              FROM questions q JOIN threads th ON th.id=q.thread_id
              JOIN channels c ON c.channel=th.channel
              LEFT JOIN teams tm ON tm.channel=th.channel AND tm.name=q.route_name
              LEFT JOIN tasks t ON t.id=q.thread_id
             WHERE q.ask_event_id IS NOT NULL AND q.answer_event_id IS NULL
               AND (t.id IS NULL OR t.state NOT IN (SELECT value FROM json_each(:closed)))
        )
        INSERT INTO pickups(request_id,thread_id,kind,slot,key,target,armed_at,paused_at,next_due,wake_due)
        SELECT request, thread, kind, 0, key, target, :now,
               CASE WHEN paused THEN :now END, CASE WHEN NOT paused THEN :now + 600 END, NULL
          FROM obligations ORDER BY request
    """,
        {"now": now, "closed": closed_states_json()},
    )
    if db.execute("""
        SELECT 1 FROM pickups p JOIN events e ON e.id=p.request_id
         WHERE p.thread_id != e.thread_id
            OR (p.kind='review' AND e.type!='review.request')
            OR (p.kind='question' AND e.type!='question.ask')
         LIMIT 1
    """).fetchone():
        raise MigrationFailed(stage="pickup_links")


def _v4_to_v5(db: sqlite3.Connection, now: float) -> None:
    _repair_v4(db)
    _audit_v4(db)
    _statements(db, V5_TABLES)
    _backfill_pickups(db, now)


def _v5_to_v6(db: sqlite3.Connection, now: float) -> None:
    _statements(db, V6_TABLES)
    db.execute("""
        INSERT INTO event_boards(event_id, board)
        SELECT e.id, t.channel FROM events AS e JOIN threads AS t ON t.id=e.thread_id
    """)
    if db.execute("SELECT (SELECT count(*) FROM event_boards) != (SELECT count(*) FROM events)").fetchone()[0]:
        raise MigrationFailed(stage="event_board_links")


def _v6_to_v7(db: sqlite3.Connection, now: float) -> None:
    # _upgrade owns the writer transaction and both FK checks. The insert
    # trigger on events references threads during SQLite's rename validation.
    sequence = _thread_sequence(db)
    db.execute("DROP TRIGGER IF EXISTS events_insert_board")
    db.execute("DROP TRIGGER IF EXISTS threads_immutable_channel")
    db.execute("DROP TRIGGER IF EXISTS events_immutable_thread")
    objects = tuple(
        row[0]
        for row in db.execute("""
        SELECT sql FROM sqlite_schema WHERE tbl_name='threads'
        AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY rowid
    """)
    )
    db.execute(THREAD_TABLE_V7.format(table="threads_new"))
    for pragma in ("table_xinfo", "foreign_key_list"):
        current = list(db.execute(f"PRAGMA {pragma}(threads)"))
        expected = list(db.execute(f"PRAGMA {pragma}(threads_new)"))
        if current != expected:
            raise MigrationFailed(stage="layout_threads")
    db.execute("INSERT INTO threads_new(id,channel,kind,name) SELECT id,channel,kind,name FROM threads")
    db.execute("DROP TABLE threads")
    db.execute("ALTER TABLE threads_new RENAME TO threads")

    # Copying live IDs can lower the sequence if the highest ID was deleted.
    db.execute("DELETE FROM sqlite_sequence WHERE name='threads'")
    db.executemany("INSERT INTO sqlite_sequence(name,seq) VALUES ('threads',?)", ((seq,) for seq in sequence))
    _statements(db, objects)
    _statements(db, EVENT_BOARD_TRIGGERS)
    _statements(db, V7_TABLES)


def _verify_v8_indexes(db: sqlite3.Connection) -> None:
    for expected in V8_INDEXES:
        name = expected.split()[2]
        row = db.execute("SELECT sql FROM sqlite_schema WHERE type='index' AND name=? COLLATE NOCASE", (name,)).fetchone()
        if row is None or "".join(row[0].split()).lower() != "".join(expected.split()).lower():
            raise MigrationFailed(stage="v8_indexes")


def _v7_to_v8(db: sqlite3.Connection, now: float) -> None:
    for sql in V8_INDEXES:
        db.execute(sql.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1))
    _verify_v8_indexes(db)


def _v8_to_v9(db: sqlite3.Connection, now: float) -> None:
    from .store_schema import AGENTS_V9

    # Recreate under the original name so inbound and self references keep their target.
    if db.execute("SELECT 1 FROM sqlite_schema WHERE tbl_name='agents' AND type IN ('index','trigger') "
                  "AND sql IS NOT NULL LIMIT 1").fetchone():
        raise MigrationFailed()
    cols = "rowid,name,kind,channels,joined_by,owner_hash"
    db.execute(f"CREATE TEMP TABLE saved_agents AS SELECT {cols} FROM agents")
    db.execute("DROP TABLE agents")
    db.execute(AGENTS_V9.replace("IF NOT EXISTS ", ""))
    db.execute(f"INSERT INTO agents({cols}) SELECT {cols} FROM temp.saved_agents")
    if db.execute(f"SELECT {cols},NULL FROM temp.saved_agents EXCEPT SELECT {cols},tool_name FROM agents LIMIT 1").fetchone():
        raise MigrationFailed()
    db.execute("DROP TABLE temp.saved_agents")


def _verify_slot_schema(db: sqlite3.Connection) -> None:
    # SQLite's authorizer can silently ignore a CREATE, including the single-holder index.
    for statement in V10_SLOTS:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE sql=?", (statement,)).fetchone():
            raise MigrationFailed(stage="v10_slots")


def _v9_to_v10(db: sqlite3.Connection, now: float) -> None:
    _statements(db, V10_SLOTS)
    _verify_slot_schema(db)


def _v10_to_v11(db: sqlite3.Connection, now: float) -> None:
    _statements(db, store_directed_index.DDL)
    store_directed_index.verify(db)
    db.execute("""INSERT INTO directed_backfill(singleton,last_rowid,upper_rowid)
                  SELECT 1,0,max(rowid) FROM inbox HAVING max(rowid) IS NOT NULL""")


def _v11_to_v12(db: sqlite3.Connection, now: float) -> None:
    db.execute("ALTER TABLE wake_targets RENAME TO wake_targets_v11")
    db.execute(WAKE_TARGET_V12)
    db.execute("""
        INSERT INTO wake_targets(rowid, agent, method, thread_uuid, state, session_handle,
                                 approved_by, nonce_hash, nonce_until, set_at)
        SELECT rowid, agent, method, thread_uuid, state, session_handle,
               approved_by, nonce_hash, nonce_until, set_at FROM wake_targets_v11
    """)
    db.execute("DROP TABLE wake_targets_v11")


def _v12_to_v13(db: sqlite3.Connection, now: float) -> None:
    for ddl in ATTACHMENT_TABLES:
        db.execute(ddl)


def _verify_v14_schema(db: sqlite3.Connection) -> None:
    # An authorizer can silently skip DDL. Check every v14 object before stamping the version.
    columns = {row[1]: (row[2], row[3], row[4]) for row in db.execute("PRAGMA table_info(events)")}
    if columns.get("via") != ("TEXT", 1, "'unknown'") or columns.get("connection") != ("TEXT", 0, None):
        raise MigrationFailed(stage="v14_schema")
    for statement in V14_TABLES:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE sql=?", (statement,)).fetchone():
            raise MigrationFailed(stage="v14_schema")


def _v13_to_v14(db: sqlite3.Connection, now: float) -> None:
    _statements(db, PROVENANCE_COLUMNS + V14_TABLES)
    _verify_v14_schema(db)


def _verify_v15_schema(db: sqlite3.Connection) -> None:
    columns = {row[1]: (row[2], row[3], row[4]) for row in db.execute("PRAGMA table_info(wake_targets)")}
    expected = {"generation": ("INTEGER", 1, "0"), "generation_floor": ("INTEGER", 1, "0"), "channel": ("TEXT", 0, None),
                "repo_id": ("TEXT", 0, None), "expires_at": ("REAL", 0, None)}
    if any(columns.get(name) != definition for name, definition in expected.items()):
        raise MigrationFailed(stage="v15_schema")
    repo_id = db.execute("SELECT type, [notnull], dflt_value FROM pragma_table_info('channels') WHERE name='repo_id'").fetchone()
    if repo_id is None or tuple(repo_id) != ("TEXT", 0, None):
        raise MigrationFailed(stage="v15_schema")
    for statement in V15_TABLES:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE sql=?", (statement,)).fetchone():
            raise MigrationFailed(stage="v15_schema")
    if db.execute("SELECT 1 FROM channels WHERE git_dir IS NOT NULL AND repo_id IS NULL LIMIT 1").fetchone():
        raise MigrationFailed(stage="v15_repo_id")


def _v14_to_v15(db: sqlite3.Connection, now: float) -> None:
    _statements(db, CHANNEL_V15_COLUMNS + WAKE_TARGET_V15_COLUMNS)
    with closing(db.execute("SELECT channel FROM channels WHERE git_dir IS NOT NULL AND repo_id IS NULL ORDER BY channel")) as attached:
        while rows := attached.fetchmany(500):
            db.executemany("UPDATE channels SET repo_id=? WHERE channel=? AND repo_id IS NULL",
                           ((secrets.token_hex(16), row[0]) for row in rows))
    _statements(db, V15_TABLES)
    _verify_v15_schema(db)


def _verify_v16_schema(db: sqlite3.Connection) -> None:
    for statement in V16_TABLES:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE sql=?", (statement,)).fetchone():
            raise MigrationFailed(stage="v16_schema")


def _v15_to_v16(db: sqlite3.Connection, now: float) -> None:
    _statements(db, V16_TABLES)
    _verify_v16_schema(db)
    # Preserve recent possible emissions in the rolling budget, even across binding changes.
    cutoff = now - 86400
    db.execute(
        """INSERT INTO wake_budget_charges(agent,at,dispatch_attempt_id,legacy_attempt_id)
           SELECT agent,at,id,NULL FROM wake_dispatch_attempts
           WHERE at>? AND state IN ('sent','uncertain','needs_permission','dispatching')
           UNION ALL
           SELECT agent,at,NULL,id FROM wake_attempts
           WHERE at>? AND state IN ('sent','timeout','ambiguous','dispatching')""",
        (cutoff, cutoff),
    )


def _verify_v17_schema(db: sqlite3.Connection) -> None:
    columns = [tuple(row) for row in db.execute(
        """SELECT name,type,[notnull],dflt_value,pk FROM pragma_table_info('wake_dispatch_attempts')
           WHERE name IN ('native_item_id','coordinator_notice_id') ORDER BY name"""
    )]
    reference = db.execute(
        """SELECT 1 FROM pragma_foreign_key_list('wake_dispatch_attempts')
           WHERE [from]='coordinator_notice_id' AND [table]='events' AND [to]='id'"""
    ).fetchone()
    if columns != [("coordinator_notice_id", "INTEGER", 0, None, 0), ("native_item_id", "TEXT", 0, None, 0)] or not reference:
        raise MigrationFailed(stage="v17_schema")


def _v16_to_v17(db: sqlite3.Connection, now: float) -> None:
    _statements(db, V17_COLUMNS)
    _verify_v17_schema(db)


def _verify_v18_schema(db: sqlite3.Connection) -> None:
    column = db.execute(
        """SELECT type,[notnull],dflt_value,pk FROM pragma_table_info('wake_dispatch')
           WHERE name='permission_reported_at'"""
    ).fetchone()
    if column is None or tuple(column) != ("REAL", 0, None, 0):
        raise MigrationFailed(stage="v18_schema")


def _v17_to_v18(db: sqlite3.Connection, now: float) -> None:
    _statements(db, V18_COLUMNS)
    _verify_v18_schema(db)
    # A hook hold open at the upgrade keeps its prompt. Its deadline is the last report plus the hold
    # length, frozen here at the v18 value of 1800 seconds so this step never changes later.
    db.execute(
        """UPDATE wake_dispatch SET permission_reported_at=max(0.0,retry_at-1800.0)
           WHERE state='needs_permission' AND retry_at IS NOT NULL"""
    )
    if db.execute(
        """SELECT 1 FROM wake_dispatch WHERE state='needs_permission' AND retry_at IS NOT NULL
           AND permission_reported_at IS NULL LIMIT 1"""
    ).fetchone():
        raise MigrationFailed(stage="v18_backfill")


def _verify_layout(db: sqlite3.Connection, statements: tuple[str, ...], version: int) -> None:
    # The number alone proves nothing: another build can stamp the same one on another layout.
    # Every file got its wake target table from the version 19 text, so there the text is compared too.
    if store_layout.differences(db, statements, ("wake_targets",)):
        raise MigrationFailed(stage=f"layout_v{version}")


_WAKE_TARGET_COLUMNS = (
    "rowid,agent,method,thread_uuid,state,session_handle,approved_by,nonce_hash,nonce_until,set_at,"
    "generation,generation_floor,channel,repo_id,expires_at"
)


def _restore_wake_targets(db: sqlite3.Connection) -> None:
    db.execute(f"INSERT INTO wake_targets({_WAKE_TARGET_COLUMNS}) SELECT {_WAKE_TARGET_COLUMNS} FROM temp.saved_wake_targets")


def _v18_to_v19(db: sqlite3.Connection, now: float) -> None:
    """Rebuild the wake target table with one more method, keep every row and rowid, and add the empty chat column."""
    # An extra column, trigger or unique index would be lost with the old table, so a surprise is refused first.
    if store_layout.differences(db, SCHEMA_V18):
        raise MigrationFailed(stage="layout_v18")
    # With foreign keys on, dropping the table would empty the dispatch rows that hang on it.
    if db.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise MigrationFailed(stage="v19_foreign_keys")
    schema = "SELECT sql FROM sqlite_schema WHERE tbl_name='wake_targets' AND sql IS NOT NULL AND type=? ORDER BY rowid"
    kept = [sql for kind in ("index", "trigger") for (sql,) in db.execute(schema, (kind,)).fetchall()]
    db.execute(f"CREATE TEMP TABLE saved_wake_targets AS SELECT {_WAKE_TARGET_COLUMNS} FROM wake_targets")
    # Recreate under the original name so inbound references keep their target.
    db.execute("DROP TABLE wake_targets")
    db.execute(WAKE_TARGET_V19)
    _statements(db, WAKE_TARGET_V15_COLUMNS)
    _restore_wake_targets(db)
    # EXCEPT holds that 1 equals 1.0, so the stored type of each value is compared as well.
    values = ",".join((_WAKE_TARGET_COLUMNS, *(f"typeof({column})" for column in _WAKE_TARGET_COLUMNS.split(","))))
    for left, right in (("temp.saved_wake_targets", "main.wake_targets"), ("main.wake_targets", "temp.saved_wake_targets")):
        if db.execute(f"SELECT {values} FROM {left} EXCEPT SELECT {values} FROM {right} LIMIT 1").fetchone():
            raise MigrationFailed(stage="v19_copy")
    for sql in kept:
        db.execute(sql)
    db.execute("DROP TABLE temp.saved_wake_targets")
    _statements(db, V19_COLUMNS)
    _verify_layout(db, SCHEMA_V19, 19)


_STEPS = {3: _v3_to_v4, 4: _v4_to_v5, 5: _v5_to_v6, 6: _v6_to_v7, 7: _v7_to_v8, 8: _v8_to_v9, 9: _v9_to_v10, 10: _v10_to_v11,
          11: _v11_to_v12, 12: _v12_to_v13, 13: _v13_to_v14, 14: _v14_to_v15, 15: _v15_to_v16, 16: _v16_to_v17,
          17: _v17_to_v18, 18: _v18_to_v19}


def _upgrade(db: sqlite3.Connection, path: Path, now: float) -> None:
    stage = "snapshot"
    try:
        # Pin counts and backup to the same read snapshot. A writer entering the
        # publication-to-DDL gap invalidates this backup for migration purposes.
        with db:
            db.execute("BEGIN")
            source = _version(db)
            if source == SCHEMA_VERSION:
                return
            if source not in _STEPS:
                raise MigrationFailed()
            revision = db.execute("PRAGMA data_version").fetchone()[0]
            counts = _counts(db, source)
            history = _event_history(db)
            sequence = _thread_sequence(db)
            stage = "backup_create"
            _publish(db, path, counts, now, source)
        stage = "fence"
        db.execute("PRAGMA foreign_keys=OFF")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if _version(db) == SCHEMA_VERSION:
                return
            if _version(db) != source or db.execute("PRAGMA data_version").fetchone()[0] != revision:
                raise MigrationFailed()
            stage = "fk_pre"
            # A dangling v3 task id could otherwise resolve to a new room id.
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise MigrationFailed()
            for version in range(source, SCHEMA_VERSION):
                stage = f"v{version}_to_v{version + 1}"
                step = _STEPS.get(version)
                if step is None:
                    raise MigrationFailed()
                step(db, now)
            stage = "counts"
            migrated_counts = _counts(db, SCHEMA_VERSION)
            if source == 3:
                migrated_counts["coordinators"] = db.execute("SELECT count(lead) FROM channels").fetchone()[0]
            # Repair may add missing memberships, channels and rooms.
            for table, count in counts.items():
                current = migrated_counts.get(table, -1)
                if current < count or (current != count and (source >= 5 or table not in _V4_ROLES)):
                    raise MigrationFailed()
            if _event_history(db) != history:
                raise MigrationFailed()
            if source >= 5 and _thread_sequence(db) != sequence:
                raise MigrationFailed(stage="thread_sequence")
            stage = "fk_post"
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise MigrationFailed()
            stage = "summary"
            unrouted, kept = db.execute("""
                SELECT count(*), count(CASE WHEN reviewer IS NOT NULL OR EXISTS
                    (SELECT 1 FROM claims WHERE task_id=tasks.id AND superseded=0) THEN 1 END)
                FROM tasks WHERE team IS NULL
            """).fetchone()
            reserved = db.execute("SELECT count(*) FROM agents WHERE name IN ('lead','leads','team')").fetchone()[0]
            stage = "commit"
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        _LOG.info(
            "migration_complete counts=%s unrouted=%d kept_bindings=%d reserved_names=%d",
            counts,
            unrouted,
            kept,
            reserved,
        )
    except (MigrationFailed, OSError, sqlite3.Error) as error:
        if isinstance(error, MigrationFailed):
            stage = str(error.details.get("stage", stage))
        _LOG.error("migration_failed stage=%s", stage)
        raise MigrationFailed() from None
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def initialize(db: sqlite3.Connection, path: Path, now: float) -> None:
    """Open the supported database formats, failing closed on unknown versions."""
    version = _version(db)
    from .agent_kinds import tool_slug
    db.create_function("tool_slug", 1, tool_slug, deterministic=True)
    # Preserve the store's bounded writer-readiness check even on a current-version no-op.
    if version in (0, SCHEMA_VERSION):
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = _version(db)
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise SchemaOld()
                # Verify complete historical definitions before ALTER adds v17 and later columns.
                historical_end = SCHEMA.index(V17_COLUMNS[0]) if SCHEMA_VERSION >= 17 else len(SCHEMA)
                _statements(db, SCHEMA[:historical_end])
                _verify_v8_indexes(db)
                _verify_slot_schema(db)
                if SCHEMA_VERSION >= 14:
                    _verify_v14_schema(db)
                if SCHEMA_VERSION >= 15:
                    _verify_v15_schema(db)
                if SCHEMA_VERSION >= 16:
                    _verify_v16_schema(db)
                if SCHEMA_VERSION >= 17:
                    _statements(db, SCHEMA[historical_end:])
                    _verify_v17_schema(db)
                if SCHEMA_VERSION >= 18:
                    _verify_v18_schema(db)
                if SCHEMA_VERSION >= 11:
                    store_directed_index.verify(db)
                if SCHEMA_VERSION >= 19:
                    _verify_layout(db, SCHEMA, SCHEMA_VERSION)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                version = SCHEMA_VERSION
    if version > SCHEMA_VERSION:
        raise SchemaNew()
    if version < SCHEMA_VERSION and version in _STEPS:
        _upgrade(db, path.absolute(), now)
    elif version != SCHEMA_VERSION:
        raise SchemaOld()
    if SCHEMA_VERSION >= 17:
        _verify_v17_schema(db)
    if SCHEMA_VERSION >= 18:
        _verify_v18_schema(db)
    if SCHEMA_VERSION >= 19:
        try:
            _verify_layout(db, SCHEMA, SCHEMA_VERSION)
        except MigrationFailed as error:
            # No upgrade ran, so nothing else would name the reason in the log.
            _LOG.error("migration_failed stage=%s", error.details["stage"])
            raise
    if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
        raise InvalidInput("Store requires a SQLite file with WAL support")
    db.execute("PRAGMA foreign_keys=ON")
    if SCHEMA_VERSION >= 11:
        store_directed_index.finish(db)
