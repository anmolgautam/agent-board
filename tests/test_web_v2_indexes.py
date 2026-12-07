"""V5-to-V6 upgrade and board activity index behavior on a disposable WAL copy."""

from contextlib import closing
import shutil
import sqlite3
from statistics import median
from time import perf_counter

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import MigrationFailed
from agent_board.store import Store
from agent_board import store_migrate, store_schema


def _populate(path):
    with closing(sqlite3.connect(path)) as db, db:
        for statement in store_schema.SCHEMA_V5:
            db.execute(statement)
        db.execute("PRAGMA user_version=5")
        db.execute("PRAGMA journal_mode=WAL")
        db.executemany("INSERT INTO channels(channel) VALUES (?)", [("#visible",), ("#other",)])
        db.executemany(
            "INSERT INTO threads(id, channel, kind) VALUES (?, ?, 'task')",
            [(n, "#visible") for n in range(1, 501)] + [(501, "#other")],
        )
        db.executemany(
            "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?, 'post','ready',100,'{}')",
            [(n % 500 + 1,) for n in range(50_000)] + [(501,)] * 10_000,
        )


def _plan_and_times(db, sql, params):
    plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params)]
    timings = []
    for _ in range(30):
        start = perf_counter()
        rows = db.execute(sql, params).fetchall()
        timings.append((perf_counter() - start) * 1000)
    return rows, plan, median(timings), sorted(timings)[28]


def test_v5_activity_upgrade_on_realistic_wal_copy(tmp_path):
    original = tmp_path / "original.sqlite"
    migrated = tmp_path / "copy.sqlite"
    _populate(original)
    with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(migrated)) as copy:
        source.backup(copy)
        assert source.execute("PRAGMA user_version").fetchone() == (5,)
        assert copy.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)

    before_sql = """
        SELECT e.id FROM events AS e CROSS JOIN threads AS t ON t.id=e.thread_id
        WHERE t.channel=? AND e.id<? ORDER BY e.id DESC LIMIT 51
    """
    after_sql = """
        SELECT event_id FROM event_boards
        WHERE board=? AND event_id<? ORDER BY event_id DESC LIMIT 51
    """
    params = ("#visible", 59_000)
    with closing(sqlite3.connect(migrated)) as reader:
        reader.execute("BEGIN")
        before, before_plan, before_median, before_p95 = _plan_and_times(reader, before_sql, params)
        start = perf_counter()
        with closing(Store(migrated, clock=FakeClock(200))) as store:
            migration_ms = (perf_counter() - start) * 1000
            assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert store._db.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
            _assert_mappings(store._db, 60_000)
            # The reader started before migration, and keeps its old schema and snapshot.
            assert reader.execute("PRAGMA user_version").fetchone() == (5,)
            assert reader.execute("SELECT count(*) FROM events").fetchone() == (60_000,)
            with store._write():
                new_event = store._db.execute(
                    "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (1,'post','ready',200,'{}') RETURNING id",
                ).fetchone()[0]
            assert store._db.execute("SELECT board FROM event_boards WHERE event_id=?", (new_event,)).fetchone()[0] == "#visible"
            _assert_mappings(store._db, 60_001)
            assert store._db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert reader.execute("SELECT count(*) FROM events").fetchone() == (60_000,)
        reader.rollback()
        after, after_plan, after_median, after_p95 = _plan_and_times(reader, after_sql, params)
        assert after == before == [(n,) for n in range(50_000, 49_949, -1)]
        assert not any("event_boards" in line for line in before_plan)
        assert any("events_by_board" in line and "COVERING INDEX" in line for line in after_plan)
        assert reader.execute("SELECT count(*) FROM events").fetchone() == (60_001,)

    backup, = tmp_path.glob("copy.sqlite.v5-backup-*")
    with closing(sqlite3.connect(backup.as_uri() + "?immutable=1", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM events").fetchone() == (60_000,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    restored = tmp_path / "restored.sqlite"
    shutil.copyfile(backup, restored)
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute("SELECT max(id) FROM events").fetchone() == (60_000,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(before_sql, params).fetchall() == before
    print(
        f"50k visible + 10k foreign events, 500 visible threads, 30 samples: before {before_median:.3f}/{before_p95:.3f} ms median/p95"
        f"; after {after_median:.3f}/{after_p95:.3f} ms; migration {migration_ms:.3f} ms"
        f"\nbefore EXPLAIN {before_plan}\nafter EXPLAIN {after_plan}"
    )


@pytest.mark.parametrize("fault", ["after_step", "missing_mapping"])
def test_v6_failed_step_rolls_back_auxiliary_schema(tmp_path, monkeypatch, caplog, fault):
    path = tmp_path / "broken.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed_v5(db)
        original = list(db.iterdump())

    step = store_migrate._STEPS[5]

    def fail(db, now):
        step(db, now)
        raise MigrationFailed()

    if fault == "after_step":
        monkeypatch.setitem(store_migrate._STEPS, 5, fail)
    else:
        # Simulate an incomplete backfill on a valid v5 database, so fk_pre passes.
        skip = """CREATE TRIGGER skip_mapping BEFORE INSERT ON event_boards
                  WHEN NEW.event_id=2 BEGIN SELECT RAISE(IGNORE); END"""
        monkeypatch.setattr(store_migrate, "V6_TABLES", (*store_migrate.V6_TABLES, skip))
    with pytest.raises(MigrationFailed):
        Store(path, clock=FakeClock(200))
    if fault == "missing_mapping":
        assert "migration_failed stage=event_board_links" in caplog.messages
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute(
            "SELECT count(*) FROM sqlite_schema WHERE name IN ('event_boards','events_by_board','events_insert_board')",
        ).fetchone() == (0,)
        assert list(db.iterdump()) == original
    backup, = tmp_path.glob("broken.sqlite.v5-backup-*")
    with closing(sqlite3.connect(backup.as_uri() + "?immutable=1", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert list(db.iterdump()) == original


_INSERT = "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,'post','ready',200,?)"
# The event payload deliberately disagrees with the canonical channel of each thread.
_EVENTS = [(1, '{"channel":"#b"}'), (2, '{"channel":"#a"}')]


def _assert_mappings(db, count):
    assert db.execute("SELECT count(*) FROM event_boards").fetchone()[0] == count
    assert db.execute("SELECT count(*) FROM events JOIN threads ON threads.id=events.thread_id").fetchone()[0] == count
    assert db.execute("""
        SELECT e.id FROM events AS e
        JOIN threads AS t ON t.id=e.thread_id
        LEFT JOIN event_boards AS b ON b.event_id=e.id
        WHERE b.board IS NOT t.channel LIMIT 1
    """).fetchone() is None


def _seed_threads(db):
    db.execute("INSERT INTO channels(channel) VALUES ('#a'), ('#b')")
    db.execute("INSERT INTO threads(id,channel,kind,name) VALUES (1,'#a','task',NULL), (2,'#b','room','leads')")


def _seed_v5(db):
    with db:
        for statement in store_schema.SCHEMA_V5:
            db.execute(statement)
        db.execute("PRAGMA user_version=5")
        _seed_threads(db)
        db.executemany(_INSERT, _EVENTS)


def test_v6_trigger_matches_wal_backfill_for_tasks_and_rooms(tmp_path):
    path = tmp_path / "wal.sqlite"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        _seed_v5(writer)
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with writer:
            writer.executemany(_INSERT, _EVENTS)
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as main:
            assert main.execute("SELECT count(*) FROM events").fetchone() == (2,)

        with closing(Store(path)) as store:
            _assert_mappings(store._db, 4)
            with writer:
                writer.executemany(_INSERT, _EVENTS)
            _assert_mappings(store._db, 6)
            assert writer.execute("SELECT board FROM event_boards ORDER BY event_id").fetchall() == [("#a",), ("#b",)] * 3

    backup, = tmp_path.glob("wal.sqlite.v5-backup-*")
    with closing(sqlite3.connect(backup.as_uri() + "?immutable=1", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM events").fetchone() == (4,)


def test_fresh_store_mapping_commits_rolls_back_and_cascades_with_events(tmp_path):
    with closing(Store(tmp_path / "fresh.sqlite")) as store:
        db = store._db
        with store._write():
            _seed_threads(db)
            db.executemany(_INSERT, _EVENTS)
        _assert_mappings(db, 2)

        with pytest.raises(RuntimeError, match="abort write"), store._write():
            db.executemany(_INSERT, _EVENTS)
            _assert_mappings(db, 4)
            raise RuntimeError("abort write")
        _assert_mappings(db, 2)
        with store._write():
            db.execute("DELETE FROM events WHERE thread_id=1")
        _assert_mappings(db, 1)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("UPDATE event_boards SET board='#missing'")


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "upgrade"])
@pytest.mark.parametrize(
    "change,noop,code",
    [
        ("UPDATE threads SET channel='#b' WHERE id=1", "UPDATE threads SET channel=channel", "immutable_thread_channel"),
        ("UPDATE events SET thread_id=2 WHERE id=1", "UPDATE events SET thread_id=thread_id", "immutable_event_thread"),
    ],
)
def test_v6_mapping_inputs_are_immutable(tmp_path, upgrade, change, noop, code):
    path = tmp_path / "links.sqlite"
    if upgrade:
        with closing(sqlite3.connect(path)) as source:
            _seed_v5(source)
    with closing(Store(path)) as store, store._write():
        db = store._db
        if not upgrade:
            _seed_threads(db)
            db.executemany(_INSERT, _EVENTS)
        with pytest.raises(sqlite3.IntegrityError, match=f"^{code}$"):
            db.execute(change)
        _assert_mappings(db, 2)
        assert db.execute(noop).rowcount == 2


def test_v6_insert_trigger_rejects_an_event_without_a_thread(tmp_path):
    path = tmp_path / "orphan.sqlite"
    with closing(Store(path)) as store, store._write():
        _seed_threads(store._db)
    with closing(sqlite3.connect(path)) as db, db:
        # Isolate the mapping trigger from SQLite's separate FK enforcement.
        db.execute("PRAGMA foreign_keys=OFF")
        assert db.execute("PRAGMA foreign_keys").fetchone() == (0,)
        db.execute(_INSERT, _EVENTS[0])
        with pytest.raises(sqlite3.IntegrityError, match=r"NOT NULL constraint failed: event_boards\.board"):
            db.execute(_INSERT, (999, "{}"))
        assert db.execute("SELECT thread_id FROM events").fetchall() == [(1,)]
        _assert_mappings(db, 1)


def test_fresh_and_upgraded_store_have_identical_schema(tmp_path):
    v5 = tmp_path / "upgrade.sqlite"
    with closing(sqlite3.connect(v5)) as source:
        _seed_v5(source)
    columns = {
        "tasks_by_state": ["state", "id"],
        "tasks_by_channel_state": ["channel", "state", "id"],
        "questions_open_by_event": ["ask_event_id"],
    }
    definitions = []
    for path in (tmp_path / "fresh.sqlite", v5):
        with closing(Store(path)) as store:
            db = store._db
            indexes = dict(db.execute("SELECT name, sql FROM sqlite_schema WHERE type='index'"))
            assert columns.keys() <= indexes.keys()
            for index, expected in columns.items():
                names = db.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (index,))
                assert [row[0] for row in names] == expected
            assert indexes["questions_open_by_event"].lower().endswith("where answer_event_id is null")
            # Root pages depend on allocation history. Compare every logical schema object.
            definitions.append({
                (kind, name): (table, sql)
                for kind, name, table, sql in db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema")
            })
    assert definitions[0] == definitions[1]
