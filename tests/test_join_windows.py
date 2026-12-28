"""Local window metadata on synthetic selectors and temporary state."""

from fcntl import LOCK_EX, flock
import multiprocessing
import os
from pathlib import Path
import stat
from time import monotonic

import pytest

from agent_board import window_files as files
from agent_board.errors import BoardError, Busy, IdentityConflict, InvalidInput, NotAllowed
from agent_board.paths import LocalFiles, Paths
from waits import MUST_HAPPEN

KEY = "a" * 32
OTHER = "b" * 32
PRIMARY = "builder-codex-1@abc"
HELPER = "reviewer-codex-2@def"


@pytest.fixture
def paths(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
    return Paths()


def forward(paths, key=KEY, board="board"):
    return paths.state / "windows" / key / board


def reverse(paths, selector=PRIMARY):
    return paths.sessions / f"{selector}.window"


def marker(paths, selector=HELPER):
    return paths.sessions / f"{selector}.handoff"


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_missing_metadata_does_not_create_state(paths):
    assert files.boards_for(paths, KEY) == ()
    assert files.owner_key(paths, PRIMARY) is None
    assert files.selected_for(paths, KEY, "board") is None
    assert not paths.state.exists()


def test_primary_publication_is_private_and_repeatable(paths):
    for _ in range(2):
        files.bind_primary(paths, KEY, "board", PRIMARY)
    assert files.boards_for(paths, KEY) == ("board",)
    assert files.selected_for(paths, KEY, "board") == PRIMARY
    assert files.owner_key(paths, PRIMARY) == KEY
    for path, text in ((forward(paths), PRIMARY), (reverse(paths), KEY)):
        assert mode(path) == 0o600
        assert path.read_text() == text + "\n"
        assert mode(path.parent) == 0o700
    assert mode(paths.state / "windows") == mode(paths.state) == 0o700
    assert mode(forward(paths).parent / ".lock") == 0o600
    assert not paths.home.exists()


def test_distinct_primary_cannot_replace_occupied_entry(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "board", HELPER)
    assert files.selected_for(paths, KEY, "board") == PRIMARY
    assert files.owner_key(paths, HELPER) is None
    with pytest.raises(IdentityConflict) as err:
        files.bind_primary(paths, OTHER, "board", PRIMARY)
    assert err.value.details == {"reason": "other_window"}
    assert files.selected_for(paths, OTHER, "board") is None


def test_helper_has_reverse_only_and_primary_unchanged(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_helper(paths, KEY, HELPER)
    files.bind_helper(paths, KEY, HELPER)
    assert files.owner_key(paths, HELPER) == KEY
    assert files.selected_for(paths, KEY, "board") == PRIMARY
    with pytest.raises(IdentityConflict):
        files.bind_helper(paths, OTHER, HELPER)
    assert files.boards_for(paths, OTHER) == ()


def test_board_discovery_stops_after_two_and_skips_internal_files(paths):
    for n in range(4):
        files.bind_primary(paths, KEY, f"board-{n}", f"builder@a{n}")
    (forward(paths).parent / ".board-interrupted").touch()
    boards = files.boards_for(paths, KEY)
    assert len(set(boards)) == len(boards) == 2
    assert set(boards) <= {f"board-{n}" for n in range(4)}
    assert files.boards_for(paths, OTHER) == ()


@pytest.mark.parametrize("key,board,selector", [
    ("a" * 31, "board", PRIMARY), ("A" * 32, "board", PRIMARY),
    (KEY, "", PRIMARY), (KEY, "two/boards", PRIMARY), (KEY, ".lock", PRIMARY),
    (KEY, "board", "nohandle"), (KEY, "board", "invalid@bad/handle"),
])
def test_rejects_invalid_inputs_before_writes(paths, key, board, selector):
    with pytest.raises(InvalidInput):
        files.bind_primary(paths, key, board, selector)
    assert not paths.state.exists()


@pytest.mark.parametrize("part,value", [
    ("reverse", None), ("reverse", ""), ("reverse", "invalid\n"), ("reverse", OTHER + "\n"),
    ("forward", ""), ("forward", "nohandle\n"), ("forward", PRIMARY + "\nextra\n"),
])
def test_forward_requires_a_complete_matching_reverse(paths, part, value):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    path = reverse(paths) if part == "reverse" else forward(paths)
    if value is None:
        path.unlink()
    else:
        path.write_text(value)
    with pytest.raises(IdentityConflict):
        files.selected_for(paths, KEY, "board")
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)


def test_mark_handoff_is_private_and_exclusive(paths):
    files.mark_handoff(paths, "board", HELPER)
    assert marker(paths).read_text() == "board\n"
    assert mode(marker(paths)) == 0o600
    assert files.owner_key(paths, HELPER) is None
    with pytest.raises(IdentityConflict):
        files.mark_handoff(paths, "other", HELPER)
    assert marker(paths).read_text() == "board\n"


def test_bound_helper_cannot_be_marked_for_handoff(paths):
    files.bind_helper(paths, KEY, HELPER)
    with pytest.raises(IdentityConflict):
        files.mark_handoff(paths, "board", HELPER)
    assert not marker(paths).exists()


def test_adopt_handoff_consumes_marker_and_replays_for_same_key(paths):
    files.mark_handoff(paths, "board", HELPER)
    for _ in range(2):
        files.adopt_handoff(paths, KEY, "board", HELPER)
        assert not marker(paths).exists()
        assert files.owner_key(paths, HELPER) == KEY
        assert files.selected_for(paths, KEY, "board") == HELPER
    with pytest.raises(IdentityConflict) as err:
        files.adopt_handoff(paths, OTHER, "board", HELPER)
    assert err.value.details == {"reason": "other_window"}


@pytest.mark.parametrize("contents", [None, "", "other\n", "board\nextra", "board"])
def test_adopt_handoff_requires_matching_marker(paths, contents):
    if contents is not None:
        files.mark_handoff(paths, "board", HELPER)
        marker(paths).write_text(contents)
    with pytest.raises(IdentityConflict):
        files.adopt_handoff(paths, KEY, "board", HELPER)
    assert not reverse(paths, HELPER).exists()
    assert not forward(paths).exists()


def test_adoption_preserves_existing_primary(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.mark_handoff(paths, "board", HELPER)
    with pytest.raises(IdentityConflict):
        files.adopt_handoff(paths, KEY, "board", HELPER)
    assert marker(paths).exists()
    assert files.owner_key(paths, HELPER) is None
    files.adopt_handoff(paths, OTHER, "board", HELPER)
    assert files.selected_for(paths, KEY, "board") == PRIMARY


@pytest.mark.parametrize("adopting", [False, True])
@pytest.mark.parametrize("after", ["reverse", "forward"])
def test_interrupted_publication_retries_with_same_key(paths, monkeypatch, after, adopting):
    if adopting:
        files.mark_handoff(paths, "board", HELPER)
    publish = files.adopt_handoff if adopting else files.bind_primary
    boundary = reverse(paths, HELPER) if after == "reverse" else forward(paths)
    original = os.link

    def interrupted(src, dst, **kwargs):
        assert mode(Path(src)) == 0o600 and Path(src).read_text().endswith("\n")
        original(src, dst, **kwargs)
        if Path(dst) == boundary:
            raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupted)
        with pytest.raises(LocalFiles):
            publish(paths, KEY, "board", HELPER)
    assert files.owner_key(paths, HELPER) == KEY
    assert marker(paths).exists() == adopting
    if after == "reverse":
        assert files.selected_for(paths, KEY, "board") is None
    with pytest.raises(IdentityConflict):
        publish(paths, OTHER, "board", HELPER)
    publish(paths, KEY, "board", HELPER)
    assert files.selected_for(paths, KEY, "board") == HELPER
    assert not marker(paths).exists()


def test_busy_lock_leaves_state_unchanged(paths, monkeypatch):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    monkeypatch.setattr(files, "_LOCK_SECONDS", 0)
    with (forward(paths).parent / ".lock").open() as held:
        flock(held, LOCK_EX)
        with pytest.raises(Busy):
            files.bind_helper(paths, KEY, HELPER)
        files.bind_helper(paths, OTHER, HELPER)
    assert files.owner_key(paths, HELPER) == OTHER


def _writer(root, start, queue, key, board, selector, adopting):
    from agent_board import window_files

    os.environ["BOARD_STATE"] = root
    os.environ["BOARD_HOME"] = root + "-home"
    start.wait(MUST_HAPPEN)
    publish = window_files.adopt_handoff if adopting else window_files.bind_primary
    try:
        publish(Paths(), key, board, selector)
    except BoardError as error:
        queue.put(error.code)
    else:
        queue.put("ok")


def _race(paths, rows, *, adopting=False):
    context = multiprocessing.get_context("spawn")
    queue, start = context.Queue(), context.Barrier(len(rows) + 1)
    workers = []
    try:
        for key, board, selector in rows:
            worker = context.Process(target=_writer, args=(str(paths.state), start, queue, key, board, selector, adopting))
            worker.start()
            workers.append(worker)
        start.wait(MUST_HAPPEN)
        deadline = monotonic() + 30
        results = [queue.get(timeout=max(0, deadline - monotonic())) for _ in rows]
        for worker in workers:
            worker.join(max(0, deadline - monotonic()))
            assert worker.exitcode == 0
        return sorted(results)
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(2)
        queue.close()


@pytest.mark.parametrize("count,shared", [(20, False), (10, True)])
def test_multiprocess_writes_preserve_every_entry(paths, count, shared):
    rows = [(KEY if shared else f"{n:032x}", f"board-{n}" if shared else "board", f"builder@a{n}") for n in range(count)]
    assert _race(paths, rows) == ["ok"] * count
    for key, board, selector in rows:
        assert files.selected_for(paths, key, board) == selector
        assert files.owner_key(paths, selector) == key


def test_same_board_writers_have_one_complete_winner(paths):
    rows = [(KEY, "board", s) for s in (PRIMARY, HELPER)]
    assert _race(paths, rows) == ["identity_conflict", "ok"]
    winner = files.selected_for(paths, KEY, "board")
    assert winner in (PRIMARY, HELPER)
    assert files.owner_key(paths, winner) == KEY


def test_different_keys_adopting_one_handoff_have_exactly_one_winner(paths):
    files.mark_handoff(paths, "board", HELPER)
    rows = [(k, "board", HELPER) for k in (KEY, OTHER)]
    assert _race(paths, rows, adopting=True) == ["identity_conflict", "ok"]
    winner = files.owner_key(paths, HELPER)
    assert winner in (KEY, OTHER)
    assert files.selected_for(paths, winner, "board") == HELPER
    assert not marker(paths).exists()


@pytest.mark.parametrize("name", ["b", "owner", "coordinator", "a" * 32])
def test_literal_board_slug_is_independent_of_agent_name_rules(paths, name):
    files.bind_primary(paths, KEY, name, PRIMARY)
    assert files.selected_for(paths, KEY, name) == PRIMARY


@pytest.mark.parametrize("name", ["Board", "a_b", "a" * 33, "-start", "end-"])
def test_noncanonical_board_never_aliases_local_entry(paths, name):
    with pytest.raises(InvalidInput):
        files.bind_primary(paths, KEY, name, PRIMARY)
    assert files.owner_key(paths, PRIMARY) is None


def test_malformed_discovery_does_not_block_a_selector_lookup(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    forward(paths).write_text("incomplete")
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)
    assert files.owner_key(paths, PRIMARY) == KEY


def test_pending_handoff_is_not_a_primary_or_same_window_helper(paths):
    files.mark_handoff(paths, "board", HELPER)
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "board", HELPER)
    with pytest.raises(IdentityConflict):
        files.bind_helper(paths, KEY, HELPER)
    assert files.owner_key(paths, HELPER) is None
    assert marker(paths).exists()


def test_interruption_before_marker_removal_is_recoverable(paths, monkeypatch):
    files.mark_handoff(paths, "board", HELPER)
    unlink = Path.unlink

    def interrupted(path, **kwargs):
        if path == marker(paths):
            raise OSError("synthetic interruption")
        unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupted)
        with pytest.raises(LocalFiles):
            files.adopt_handoff(paths, KEY, "board", HELPER)
    assert marker(paths).exists()
    assert files.owner_key(paths, HELPER) == KEY
    assert files.boards_for(paths, KEY) == ("board",)
    assert files.selected_for(paths, KEY, "board") == HELPER
    files.adopt_handoff(paths, KEY, "board", HELPER)
    assert not marker(paths).exists()
    assert files.selected_for(paths, KEY, "board") == HELPER


def test_unreadable_metadata_reports_code_only(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    reverse(paths).chmod(0o644)
    with pytest.raises(LocalFiles) as err:
        files.owner_key(paths, PRIMARY)
    assert PRIMARY not in str(err.value)
    assert KEY not in str(err.value)


def _interrupted_writer(root, after):
    os.environ["BOARD_STATE"] = root
    os.environ["BOARD_HOME"] = root + "-home"
    paths = Paths()
    boundary = reverse(paths, HELPER) if after == "reverse" else forward(paths)
    link = os.link

    def crash(src, dst, **kwargs):
        link(src, dst, **kwargs)
        if Path(dst) == boundary:
            os._exit(23)

    os.link = crash
    files.adopt_handoff(paths, KEY, "board", HELPER)


@pytest.mark.parametrize("after", ["reverse", "forward"])
def test_process_exit_releases_lock_and_adoption_can_finish(paths, after):
    files.mark_handoff(paths, "board", HELPER)
    writer = multiprocessing.get_context("spawn").Process(target=_interrupted_writer, args=(str(paths.state), after))
    writer.start()
    try:
        writer.join(15)
        assert writer.exitcode == 23
    finally:
        if writer.is_alive():
            writer.terminate()
            writer.join(2)
    assert marker(paths).exists()
    assert files.owner_key(paths, HELPER) == KEY
    if after == "forward":
        assert files.boards_for(paths, KEY) == ("board",)
        assert files.selected_for(paths, KEY, "board") == HELPER
    files.adopt_handoff(paths, KEY, "board", HELPER)
    assert files.boards_for(paths, KEY) == ("board",)
    assert files.selected_for(paths, KEY, "board") == HELPER


def test_discovery_scan_limit_cannot_return_an_incomplete_unique_result(paths, monkeypatch):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_primary(paths, KEY, "another", HELPER)
    monkeypatch.setattr(files, "_SCAN_LIMIT", 1)
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)


def test_invalid_board_entry_is_not_ignored_during_discovery(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    (forward(paths).parent / "not_canonical").touch()
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)


def test_existing_forward_without_reverse_cannot_be_rebound(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    reverse(paths).unlink()
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "board", PRIMARY)


def test_longest_selector_round_trip_and_oversize_read(paths):
    selector = "a" * 32 + "@" + "b" * 32
    files.bind_primary(paths, KEY, "board", selector)
    assert files.selected_for(paths, KEY, "board") == selector
    forward(paths).write_text(selector + "\nmore")
    with pytest.raises(IdentityConflict):
        files.selected_for(paths, KEY, "board")


def test_restrictive_umask_still_allows_later_window_updates(paths):
    previous = os.umask(0o277)
    try:
        files.bind_primary(paths, KEY, "board", PRIMARY)
    finally:
        os.umask(previous)
    assert mode(forward(paths).parent / ".lock") == 0o600
    files.bind_helper(paths, KEY, HELPER)
    assert files.owner_key(paths, HELPER) == KEY


def test_lock_deadline_is_five_seconds_with_a_bounded_last_retry(paths, monkeypatch):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    times = iter((100.0, 104.99, 105.0))
    waits = []
    monkeypatch.setattr(files, "monotonic", lambda: next(times))
    monkeypatch.setattr(files, "sleep", waits.append)
    with (forward(paths).parent / ".lock").open() as held:
        flock(held, LOCK_EX)
        with pytest.raises(Busy):
            files.bind_helper(paths, KEY, HELPER)
    assert waits == pytest.approx([0.01])
    assert files.owner_key(paths, HELPER) is None


def test_lock_retry_succeeds_after_holder_releases(paths, monkeypatch):
    from fcntl import LOCK_UN

    files.bind_primary(paths, KEY, "board", PRIMARY)
    elapsed = 0.0
    with (forward(paths).parent / ".lock").open() as held:
        flock(held, LOCK_EX)

        def wait(duration):
            nonlocal elapsed
            elapsed += duration
            if elapsed >= 0.1:
                flock(held, LOCK_UN)

        monkeypatch.setattr(files, "monotonic", lambda: elapsed)
        monkeypatch.setattr(files, "sleep", wait)
        files.bind_helper(paths, KEY, HELPER)
    assert 0.1 <= elapsed < 2
    assert files.owner_key(paths, HELPER) == KEY


def test_one_primary_selector_cannot_be_published_on_a_second_board(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "another", PRIMARY)
    assert files.selected_for(paths, KEY, "another") is None
    assert files.selected_for(paths, KEY, "board") == PRIMARY


def test_reverse_only_helper_cannot_be_promoted_to_primary(paths):
    files.bind_helper(paths, KEY, HELPER)
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "board", HELPER)
    assert files.owner_key(paths, HELPER) == KEY
    assert files.boards_for(paths, KEY) == ()


def test_abandoned_temporary_files_do_not_exhaust_board_scan(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    for n in range(260):
        (forward(paths).parent / f".board-{n}").touch()
    assert files.boards_for(paths, KEY) == ("board",)


def test_marker_and_helper_binding_publications_cannot_both_win(paths, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started = Event()
    resume = Event()
    link = os.link

    def pause_marker(source, dest, **kwargs):
        if Path(dest) == marker(paths):
            started.set()
            if not resume.wait(MUST_HAPPEN):
                raise TimeoutError
        return link(source, dest, **kwargs)

    monkeypatch.setattr(os, "link", pause_marker)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(files.mark_handoff, paths, "board", HELPER)
        try:
            assert started.wait(MUST_HAPPEN)
            with pytest.raises(IdentityConflict):
                files.bind_helper(paths, KEY, HELPER)
        finally:
            resume.set()
        future.result(timeout=5)
    assert files.owner_key(paths, HELPER) is None
    files.adopt_handoff(paths, KEY, "board", HELPER)
    assert files.selected_for(paths, KEY, "board") == HELPER


def intent(paths, selector=HELPER):
    return paths.sessions / f"{selector}.intent"


@pytest.mark.parametrize("role", ["primary", "helper", "handoff"])
def test_intent_is_immutable_private_and_retryable_after_publication(paths, monkeypatch, role):
    def publish():
        if role == "primary":
            files.bind_primary(paths, KEY, "board", HELPER)
        elif role == "helper":
            files.bind_helper(paths, KEY, HELPER)
        else:
            files.mark_handoff(paths, "board", HELPER)

    link = os.link

    def interrupted(src, dest, **kwargs):
        result = link(src, dest, **kwargs)
        if Path(dest) == intent(paths):
            raise OSError("synthetic interruption")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupted)
        with pytest.raises(LocalFiles):
            publish()
    expected = "helper\n" if role == "helper" else f"{role} board\n"
    assert mode(intent(paths)) == 0o600 and intent(paths).read_text() == expected
    initial = intent(paths).stat()
    assert files.owner_key(paths, HELPER) is None
    assert files.selected_for(paths, KEY, "board") is None
    with pytest.raises(IdentityConflict):
        files.adopt_handoff(paths, KEY, "board", HELPER)
    publish()
    if role == "handoff":
        files.adopt_handoff(paths, KEY, "board", HELPER)
    assert files.owner_key(paths, HELPER) == KEY
    assert files.selected_for(paths, KEY, "board") == (None if role == "helper" else HELPER)
    with pytest.raises(IdentityConflict):
        files.bind_primary(paths, KEY, "new", HELPER)
    final = intent(paths).stat()
    assert (initial.st_ino, initial.st_mtime_ns) == (final.st_ino, final.st_mtime_ns)
    assert intent(paths).read_text() == expected


@pytest.mark.parametrize("value", [None, "invalid\n", "helper\n", "primary another\n", "handoff another\n"])
def test_invalid_intent_blocks_discovery_but_leaves_explicit_lookup(paths, value):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    if value is None:
        intent(paths, PRIMARY).unlink()
    else:
        intent(paths, PRIMARY).write_text(value)
    assert files.owner_key(paths, PRIMARY) == KEY
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)


def test_mark_retry_after_interruption_preserves_original_marker(paths, monkeypatch):
    link = os.link

    def interrupted(src, dest, **kwargs):
        result = link(src, dest, **kwargs)
        if Path(dest) == marker(paths):
            raise OSError("synthetic interruption")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupted)
        with pytest.raises(LocalFiles):
            files.mark_handoff(paths, "board", HELPER)
    initial = marker(paths).stat()
    files.mark_handoff(paths, "board", HELPER)
    assert marker(paths).stat().st_ino == initial.st_ino
    files.adopt_handoff(paths, KEY, "board", HELPER)
    with pytest.raises(IdentityConflict):
        files.mark_handoff(paths, "board", HELPER)
    assert not marker(paths).exists()


def test_discovery_total_visit_bound_includes_temporary_files(paths, monkeypatch):
    assert files._VISIT_LIMIT == 4096
    assert files._SCAN_LIMIT == 256
    files.bind_primary(paths, KEY, "board", PRIMARY)
    monkeypatch.setattr(files, "_VISIT_LIMIT", 5)
    for n in range(5):
        (forward(paths).parent / f".board-{n}").touch()
    with pytest.raises(IdentityConflict):
        files.boards_for(paths, KEY)


# Selector recovery by window key: find NAME's entry, and rebind it after a replacement.

RENEWED = "builder-codex-1@fed"


def test_selector_for_name_finds_the_one_primary_entry(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_primary(paths, KEY, "other", "someone-else@abc")
    assert files.selector_for_name(paths, KEY, "builder-codex-1") == PRIMARY
    assert files.selector_for_name(paths, KEY, "Builder-Codex-1") == PRIMARY
    assert files.selector_for_name(paths, KEY, "nobody") is None
    assert files.selector_for_name(paths, OTHER, "builder-codex-1") is None


def test_selector_for_name_without_state_creates_nothing(paths):
    assert files.selector_for_name(paths, KEY, "builder-codex-1") is None
    assert not paths.state.exists()


def test_selector_for_name_refuses_two_entries_for_one_name(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_primary(paths, KEY, "other", "builder-codex-1@bbb")
    with pytest.raises(IdentityConflict) as err:
        files.selector_for_name(paths, KEY, "builder-codex-1")
    assert err.value.details == {"reason": "many_bindings"}


def test_selector_for_name_refuses_an_adopted_helper(paths):
    files.mark_handoff(paths, "board", HELPER)
    files.adopt_handoff(paths, KEY, "board", HELPER)
    with pytest.raises(NotAllowed) as err:
        files.selector_for_name(paths, KEY, "reviewer-codex-2")
    assert err.value.details == {"reason": "helper"}


def test_selector_for_name_refuses_a_reverse_only_helper(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_helper(paths, KEY, HELPER)
    assert files.selector_for_name(paths, KEY, "reviewer-codex-2") is None


@pytest.mark.parametrize("damage", ["reverse", "forward", "intent"])
def test_selector_for_name_fails_closed_on_any_malformed_entry(paths, damage):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_primary(paths, KEY, "other", "someone-else@abc")
    path = {"reverse": reverse(paths, "someone-else@abc"), "forward": forward(paths, board="other"),
            "intent": intent(paths, "someone-else@abc")}[damage]
    path.write_text("garbage\n")
    with pytest.raises(IdentityConflict):
        files.selector_for_name(paths, KEY, "builder-codex-1")


@pytest.mark.parametrize("key,name", [("a" * 31, "builder"), (KEY, "bad/name"), (KEY, ""), (KEY, "owner")])
def test_selector_for_name_rejects_invalid_inputs(paths, key, name):
    with pytest.raises(BoardError) as err:
        files.selector_for_name(paths, key, name)
    assert err.value.code in {"invalid_input", "not_allowed"}
    assert not paths.state.exists()


def test_rebind_points_the_entry_at_the_replacement(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    assert files.rebind(paths, KEY, PRIMARY, RENEWED) is True
    assert files.selected_for(paths, KEY, "board") == RENEWED
    assert files.owner_key(paths, RENEWED) == KEY
    assert files.selector_for_name(paths, KEY, "builder-codex-1") == RENEWED
    assert files.owner_key(paths, PRIMARY) is None
    assert not intent(paths, PRIMARY).exists()
    for path in (forward(paths), reverse(paths, RENEWED), intent(paths, RENEWED)):
        assert mode(path) == 0o600
    assert forward(paths).read_text() == RENEWED + "\n"
    assert not [entry for entry in forward(paths).parent.iterdir() if entry.name.startswith(".board-")]


def test_rebind_retry_after_success_is_a_noop(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.rebind(paths, KEY, PRIMARY, RENEWED)
    assert files.rebind(paths, KEY, PRIMARY, RENEWED) is True
    assert files.selected_for(paths, KEY, "board") == RENEWED


def test_rebind_without_a_binding_here_changes_nothing(paths):
    assert files.rebind(paths, KEY, PRIMARY, RENEWED) is False
    assert not paths.state.exists()
    files.bind_helper(paths, KEY, HELPER)
    assert files.rebind(paths, KEY, HELPER, "reviewer-codex-2@fed") is False
    assert files.owner_key(paths, HELPER) == KEY
    assert files.owner_key(paths, "reviewer-codex-2@fed") is None


def test_rebind_refuses_another_windows_selector(paths):
    files.bind_primary(paths, OTHER, "board", PRIMARY)
    with pytest.raises(IdentityConflict) as err:
        files.rebind(paths, KEY, PRIMARY, RENEWED)
    assert err.value.details == {"reason": "other_window"}
    assert files.selected_for(paths, OTHER, "board") == PRIMARY
    assert files.owner_key(paths, RENEWED) is None


def test_rebind_refuses_a_replacement_owned_elsewhere(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    files.bind_primary(paths, OTHER, "board", RENEWED)
    with pytest.raises(IdentityConflict):
        files.rebind(paths, KEY, PRIMARY, RENEWED)
    assert files.selected_for(paths, KEY, "board") == PRIMARY
    assert files.owner_key(paths, PRIMARY) == KEY


@pytest.mark.parametrize("new", ["someone-else@fed", "builder-codex-1@abc"])
def test_rebind_requires_a_different_handle_of_the_same_agent(paths, new):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    with pytest.raises(InvalidInput):
        files.rebind(paths, KEY, PRIMARY, new)
    assert files.selected_for(paths, KEY, "board") == PRIMARY


def test_rebind_refuses_an_adopted_helper(paths):
    files.mark_handoff(paths, "board", HELPER)
    files.adopt_handoff(paths, KEY, "board", HELPER)
    with pytest.raises(IdentityConflict):
        files.rebind(paths, KEY, HELPER, "reviewer-codex-2@fed")
    assert files.selected_for(paths, KEY, "board") == HELPER


def test_rebind_refuses_when_the_entry_holds_a_third_selector(paths):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    forward(paths).write_text("builder-codex-1@ccc\n")
    with pytest.raises(IdentityConflict):
        files.rebind(paths, KEY, PRIMARY, RENEWED)
    assert files.owner_key(paths, RENEWED) is None


def test_interrupted_rebind_retries_to_the_replacement(paths, monkeypatch):
    files.bind_primary(paths, KEY, "board", PRIMARY)
    original = os.replace

    def interrupted(src, dst, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupted)
        with pytest.raises(LocalFiles):
            files.rebind(paths, KEY, PRIMARY, RENEWED)
    assert files.selected_for(paths, KEY, "board") == PRIMARY
    assert os.replace is original
    assert files.rebind(paths, KEY, PRIMARY, RENEWED) is True
    assert files.selected_for(paths, KEY, "board") == RENEWED
