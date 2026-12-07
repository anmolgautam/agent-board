"""Check one-time selection of the control channel in old board files."""

from contextlib import closing
import sqlite3

import pytest

from agent_board.store import Store
from test_store_migrate import legacy, seed_v4


def _control(store):
    return [tuple(row) for row in store._db.execute("SELECT singleton, channel FROM board_control")]


def test_new_board_has_no_control_and_enforces_singleton(tmp_path):
    with closing(Store(tmp_path / "board.db")) as store:
        store.join("worker", "codex", channels=["first"])
        store.join("other", "codex", channels=["second"])
        assert _control(store) == []
        with pytest.raises(sqlite3.IntegrityError):
            store._db.execute("INSERT INTO board_control VALUES (1, 'missing')")
        with pytest.raises(sqlite3.IntegrityError):
            store._db.execute("INSERT INTO board_control VALUES (2, 'first')")
        store._db.execute("INSERT INTO board_control VALUES (1, 'first')")
        with pytest.raises(sqlite3.IntegrityError):
            store._db.execute("INSERT INTO board_control VALUES (1, 'second')")
        assert _control(store) == [(1, "first")]


def test_previous_v4_bootstraps_oldest_channel_with_lead(tmp_path, monkeypatch):
    path = tmp_path / "board.db"
    with seed_v4(path, monkeypatch) as store:
        for name, channel in [("unled", "unled"), ("old", "z-old"), ("new", "a-new")]:
            store.join(name, "claude", channels=[channel])
        store.coordinator_take("new", "a-new")
        store.coordinator_take("old", "z-old")
        store._db.execute("DROP TABLE IF EXISTS board_control")
        store._db.commit()

    for _ in range(2):
        with closing(Store(path)) as store:
            assert _control(store) == [(1, "z-old")]


def test_previous_v4_without_lead_does_not_rescan_after_restart(tmp_path, monkeypatch):
    path = tmp_path / "board.db"
    with seed_v4(path, monkeypatch) as store:
        store.join("chief", "claude", channels=["board"])
        store._db.execute("DROP TABLE IF EXISTS board_control")
        store._db.commit()
    with closing(Store(path)) as store:
        assert _control(store) == []
        store.coordinator_take("chief", "board")
    with closing(Store(path)) as store:
        assert _control(store) == []


def test_v3_bootstrap_uses_original_member_order(legacy):
    path, writer = legacy
    writer.execute("DELETE FROM coordinators")
    writer.execute("UPDATE agents SET channels=? WHERE name='chief'", ('["z-old", "A"]',))
    writer.executemany("INSERT INTO coordinators VALUES (?, 'chief')", [("A",), ("z-old",)])

    for _ in range(2):
        with closing(Store(path)) as store:
            assert _control(store) == [(1, "z-old")]
