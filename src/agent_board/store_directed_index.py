"""Maintain and backfill the unread recipient index for directed listeners."""

import sqlite3

from .errors import MigrationFailed


# Candidate selection must be a superset of the live read predicate. Child
# membership and current duties are checked in the reader's WAL snapshot.
# Classify a malformed legacy payload as having no valid persisted address.
_CANDIDATE = """
EXISTS (SELECT 1 FROM parent_copies pc WHERE pc.parent=inbox.agent AND pc.event_id=inbox.event_id)
OR EXISTS (
    SELECT 1 FROM events e WHERE e.id=inbox.event_id AND CASE
        WHEN e.type='pickup.nudge' THEN 1
        WHEN NOT json_valid(e.data) THEN 0
        WHEN e.type='post' AND e.author IS NOT inbox.agent AND json_type(e.data,'$.mentions')='array'
        THEN EXISTS (SELECT 1 FROM json_each(e.data,'$.mentions') WHERE value=inbox.agent)
        WHEN e.type='claim.lost' THEN EXISTS (
            SELECT 1 FROM claims c WHERE c.id=CAST(substr(json_extract(e.data,'$.claim_id'),3) AS INTEGER)
              AND json_extract(e.data,'$.claim_id')='c-'||c.id AND c.agent=inbox.agent AND c.task_id=e.thread_id)
        WHEN e.type='question.answer' AND e.author IS NOT inbox.agent THEN EXISTS (
            SELECT 1 FROM questions q WHERE q.id=CAST(substr(json_extract(e.data,'$.question_id'),3) AS INTEGER)
              AND q.thread_id=e.thread_id AND q.asker=inbox.agent AND q.answer_event_id=e.id)
        ELSE 0 END
)
"""

# The inbox row may precede the answer link or explicit copy label within the
# source transaction. Those two writers promote the same row after linking it.
_MARK_DELIVERY = f"""
    UPDATE inbox SET directed_candidate=1
    WHERE rowid=NEW.rowid AND ({_CANDIDATE});
"""

DDL = (
    "ALTER TABLE inbox ADD COLUMN directed_candidate INTEGER NOT NULL DEFAULT 0 CHECK(directed_candidate IN (0,1))",
    """CREATE INDEX inbox_directed_unacked ON inbox(agent,event_id)
       WHERE acked_at IS NULL AND directed_candidate=1""",
    """CREATE TABLE directed_backfill (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        last_rowid INTEGER NOT NULL,
        upper_rowid INTEGER NOT NULL CHECK(upper_rowid >= last_rowid)
    )""",
    f"""CREATE TRIGGER directed_delivery AFTER INSERT ON inbox
        WHEN NEW.acked_at IS NULL BEGIN {_MARK_DELIVERY} END""",
    f"""CREATE TRIGGER directed_reopened AFTER UPDATE OF acked_at ON inbox
        WHEN OLD.acked_at IS NOT NULL AND NEW.acked_at IS NULL AND NEW.directed_candidate=0
        BEGIN {_MARK_DELIVERY} END""",
    """CREATE TRIGGER directed_copy AFTER INSERT ON parent_copies BEGIN
        UPDATE inbox SET directed_candidate=1 WHERE agent=NEW.parent AND event_id=NEW.event_id AND directed_candidate=0;
    END""",
    """CREATE TRIGGER directed_answer AFTER UPDATE OF answer_event_id ON questions
        WHEN NEW.answer_event_id IS NOT NULL BEGIN
        UPDATE inbox SET directed_candidate=1 WHERE agent=NEW.asker AND event_id=NEW.answer_event_id AND directed_candidate=0;
    END""",
)

_BATCH_SIZE = 512


def verify(db: sqlite3.Connection) -> None:
    """Fail the structural transaction if SQLite skipped an index, trigger or column."""
    column = db.execute("SELECT type,\"notnull\",dflt_value FROM pragma_table_info('inbox') WHERE name='directed_candidate'").fetchone()
    if column is None or tuple(column) != ("INTEGER", 1, "0"):
        raise MigrationFailed(stage="v11_directed_schema")
    for statement in DDL[1:]:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE sql=?", (statement,)).fetchone():
            raise MigrationFailed(stage="v11_directed_schema")


def backfill_batch(db: sqlite3.Connection) -> bool:
    """Classify one keyset page and advance its durable cursor in the same transaction."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute("SELECT last_rowid,upper_rowid FROM directed_backfill WHERE singleton=1").fetchone()
        if cursor is None:
            return False
        last, upper = cursor
        end = db.execute("""
            SELECT max(rowid) FROM (
                SELECT rowid FROM inbox WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?
            )
        """, (last, upper, _BATCH_SIZE)).fetchone()[0]
        if end is not None:
            db.execute(f"""UPDATE inbox SET directed_candidate=1
                           WHERE rowid>? AND rowid<=? AND acked_at IS NULL AND directed_candidate=0 AND ({_CANDIDATE})""",
                       (last, end))
        if end is None or end >= upper:
            db.execute("DELETE FROM directed_backfill WHERE singleton=1")
            return False
        db.execute("UPDATE directed_backfill SET last_rowid=? WHERE singleton=1", (end,))
        return True


def finish(db: sqlite3.Connection) -> None:
    """Resume interrupted upgrades before exposing a partially classified inbox."""
    try:
        if db.execute("SELECT 1 FROM directed_backfill WHERE singleton=1").fetchone():
            while backfill_batch(db):
                pass
    except sqlite3.Error:
        raise MigrationFailed(stage="v11_directed_backfill") from None
