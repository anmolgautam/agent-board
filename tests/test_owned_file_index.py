"""Regression coverage for owned-file comparison keys and work bounds."""

import json
from time import perf_counter
from unicodedata import normalize
from unittest.mock import patch

import pytest

from agent_board import store_eligibility
from agent_board.errors import FilesOverlap, TooLarge
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL


@pytest.mark.parametrize("first_form", ["NFC", "NFD"])
def test_unicode_equivalent_paths_conflict_without_changing_display(board, first_form):
    original = normalize(first_form, "Café")
    equivalent = normalize("NFD" if first_form == "NFC" else "NFC", "café")
    event = board.store.create_task(COORDINATOR, CHANNEL, "Own directory", owned_files=[original])

    assert event.data["owned_files"] == [original]
    assert board.store.handoff(BUILDER, event.task_id).owned_files == (original,)
    with pytest.raises(FilesOverlap):
        board.store.create_task(COORDINATOR, CHANNEL, "Own descendant",
                                owned_files=[f"{equivalent}/item.py"])


def test_sibling_component_prefixes_do_not_conflict(board):
    store = board.store
    reserved = store.create_task(COORDINATOR, CHANNEL, "Reserved", owned_files=["src/a"])
    store.claim(BUILDER, reserved.task_id, worktree=board.worktree)
    available = store.create_task(COORDINATOR, CHANNEL, "Sibling", owned_files=["src/ab/item.py"])

    assert [task.id for task in store.task_next(BUILDER)] == [available.task_id]


def test_ready_candidate_does_not_conflict_with_its_own_legacy_reservation(board):
    store = board.store
    held = store.create_task(COORDINATOR, CHANNEL, "Held", owned_files=["src/a", "src/a/item.py"])
    peer = store.create_task(COORDINATOR, CHANNEL, "Peer", owned_files=["src/ab"])
    store.claim(BUILDER, held.task_id, worktree=board.worktree)
    with store._write():
        store._db.execute("UPDATE tasks SET state='ready' WHERE id=?", (int(held.task_id[1:]),))
        store._db.execute("UPDATE tasks SET owned_files=? WHERE id=?",
                          ('["src/a/item.py"]', int(peer.task_id[1:])))

    assert [task.id for task in store.task_next(BUILDER)] == [held.task_id]


def _seed_tasks(board, *, reservations, ready, files):
    with board.store._write() as now:
        for index in range(reservations + ready):
            task = board.store._db.execute("INSERT INTO threads(channel,kind) VALUES (?, 'task')",
                                          (CHANNEL,)).lastrowid
            state = "building" if index < reservations else "ready"
            owned = [f"package-{index}/file-{number}.py" for number in range(files)]
            board.store._db.execute(
                "INSERT INTO tasks(id,channel,team,state,owned_files) VALUES (?,?,'claude',?,?)",
                (task, CHANNEL, state, json.dumps(owned)),
            )
            board.store._db.execute(
                "INSERT INTO events(thread_id,type,state,created_at,data) VALUES (?,'task.create','ready',?,?)",
                (task, now, '{"text":"Seeded task"}'),
            )


@pytest.mark.parametrize("operation", ["discover", "create"])
def test_each_owned_path_is_interpreted_once_per_check(board, monkeypatch, operation):
    reservations, ready, files = 5, 6, 10
    _seed_tasks(board, reservations=reservations, ready=ready, files=files)
    interpret = store_eligibility._relative
    calls = 0

    def track(value):
        nonlocal calls
        calls += 1
        return interpret(value)

    monkeypatch.setattr(store_eligibility, "_relative", track)
    if operation == "discover":
        assert len(board.store.task_next(BUILDER)) == ready
        assert calls == (reservations + ready) * files
    else:
        owned = [f"candidate/file-{number}.py" for number in range(files)]
        board.store.create_task(COORDINATOR, CHANNEL, "New task", owned_files=owned)
        # The new files are validated for display and converted once for comparison.
        assert calls <= (reservations + ready + 2) * files


def test_canonical_caseless_keys_fold_long_s_before_accent_comparison(board):
    store = board.store
    saved = store.create_task(COORDINATOR, CHANNEL, "Own directory", owned_files=["ſ\u0301"])
    assert saved.data["owned_files"] == ["ſ\u0301"]

    with pytest.raises(FilesOverlap):
        store.create_task(COORDINATOR, CHANNEL, "Own descendant", owned_files=["ś/item.py"])


def test_new_owned_paths_accept_the_exact_limits(board):
    long_path = "é" * 512
    deep_path = "/".join(["directory"] * 64)
    event = board.store.create_task(COORDINATOR, CHANNEL, "At both limits", owned_files=[long_path, deep_path])

    assert event.data["owned_files"] == [long_path, deep_path]


@pytest.mark.parametrize(("owned", "limit"), [
    ("é" * 512 + "x", "1,024 bytes"),
    ("/".join(["dir"] * 65), "64 components"),
])
def test_new_owned_paths_refuse_path_over_the_limit(board, owned, limit):
    with pytest.raises(TooLarge, match=limit):
        board.store.create_task(COORDINATOR, CHANNEL, "Over the limit", owned_files=[owned])


@pytest.mark.parametrize("owned", ["x" * 1025, "/".join(["dir"] * 65)])
def test_over_limit_legacy_path_keeps_only_exact_reservation(board, owned):
    store = board.store
    first = store.create_task(COORDINATOR, CHANNEL, "First legacy task")
    second = store.create_task(COORDINATOR, CHANNEL, "Second legacy task")
    with store._write():
        store._db.executemany(
            "UPDATE tasks SET owned_files=? WHERE id=?",
            [(json.dumps([owned]), int(task.task_id[1:])) for task in (first, second)],
        )

    store.create_task(COORDINATOR, CHANNEL, "Independent root", owned_files=["."])
    store.claim(BUILDER, first.task_id, worktree=board.worktree)
    with pytest.raises(FilesOverlap):
        store.claim(BUILDER, second.task_id, worktree=board.replacement)


def test_descendant_checks_visit_at_most_one_owner_set_per_depth(monkeypatch):
    prefix = "/".join(["directory"] * 63)
    index = store_eligibility._Reservations()
    index.add(1, store_eligibility._keys([f"{prefix}/reserved"]))
    candidates = [f"{prefix}/candidate-{i}" for i in range(20)]
    compare_owners = store_eligibility._has_other
    checks = 0

    def count(owners, exclude):
        nonlocal checks
        checks += 1
        return compare_owners(owners, exclude)

    monkeypatch.setattr(store_eligibility, "_has_other", count)

    assert not index.overlaps(store_eligibility._keys(candidates), exclude=None)
    assert 0 < checks <= len(candidates) * (64 + 1)


def _coverage_active():
    try:
        from coverage import Coverage
    except ImportError:
        return False
    return Coverage.current() is not None


def test_discovery_and_create_finish_within_budget_on_500_tasks(board):
    _seed_tasks(board, reservations=250, ready=250, files=20)
    owned = [f"candidate/file-{number}.py" for number in range(20)]
    # Tracing the Python path normalization adds overhead. Both modes enforce the same work limits.
    budget_seconds = 4 if _coverage_active() else 1
    statements = []
    db = board.store._db
    with patch.object(store_eligibility, "_reservations", wraps=store_eligibility._reservations) as build_index:
        db.set_trace_callback(statements.append)
        try:
            before = perf_counter()
            candidates = board.store.task_next(BUILDER)
            discovery_queries = len(statements)
            discovery_builds = build_index.call_count
            board.store.create_task(COORDINATOR, CHANNEL, "New task", owned_files=owned)
            elapsed = perf_counter() - before
        finally:
            db.set_trace_callback(None)

    assert len(candidates) == 20
    assert discovery_builds == 1
    assert build_index.call_count - discovery_builds == 1
    assert discovery_queries <= 12
    assert len(statements) - discovery_queries <= 45
    assert elapsed < budget_seconds
