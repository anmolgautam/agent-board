"""A computer without room to look says nothing about a program, and never lets an unchecked one run."""

from contextlib import closing
import errno
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agent_board import wake_codex, wake_opencode
from agent_board.clock import FakeClock
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from agent_board.wake_codex import DoorbellJob, HandshakeJob, probe_codex_version, run_wake
from agent_board.wake_opencode import HostUnavailable, OpenCode
from chat_board import chat_board
from waits import MUST_HAPPEN

NO_ROOM = [errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE]
# Every question about a file, in order: the path file, the program behind a link, its folder, and the Node beside the link.
STEPS = [
    "open path", "fstat path", "read path",
    "lstat link", "readlink link", "lstat program", "stat program", "stat folder",
    "lstat node", "stat node", "stat node folder",
]
THREAD = "31313131-1313-4313-8313-131313131313"


class Files:
    """Count what is asked about the files of one test, and let one question fail."""

    def __init__(self, folder: Path, names: dict[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked: list[str] = []
        self.fail: tuple[str, int] | None = None
        self.skip = 0  # So many times the step to fail still succeeds.
        self._folder, self._names, self._open = folder, names, {}
        for call in ("open", "stat", "lstat", "readlink", "fstat", "fdopen", "close"):
            monkeypatch.setattr(os, call, self._watched(call, getattr(os, call)))

    def ask(self, call: str, name: str) -> None:
        self.asked.append(step := f"{call} {name}")
        if self.fail is not None and self.fail[0] == step:
            self.skip -= 1
            if self.skip >= 0:
                return
            raise OSError(self.fail[1], os.strerror(self.fail[1]))

    def _watched(self, call, real):
        def asked(target, *arguments, **options):
            name = self._open.get(target) if isinstance(target, int) else self._names.get(Path(target))
            if name is None:
                return real(target, *arguments, **options)
            if call == "close":
                del self._open[target]  # The number is given out again.
                return real(target)
            if call == "fdopen":
                return _Read(real(target, *arguments, **options), self)
            self.ask(call, name)
            found = real(target, *arguments, **options)
            if call == "open":
                self._open[found] = name
            return found

        return asked


class _Read:
    def __init__(self, file, files: Files) -> None:
        self._file, self._files = file, files

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._file.close()

    def read(self, limit: int) -> bytes:
        self._files.ask("read", "path")
        return self._file.read(limit)


@pytest.fixture
def paths(tmp_path, monkeypatch):
    for name, folder in (("BOARD_HOME", "home"), ("BOARD_STATE", "state")):
        (tmp_path / folder).mkdir(mode=0o700)
        monkeypatch.setenv(name, str(tmp_path / folder))
    return Paths()


@pytest.fixture
def files(paths, tmp_path, monkeypatch):
    """A harmless stand-in program behind a link, as a package manager installs it, with a Node beside the link."""
    root = tmp_path.resolve()
    for folder in ("links", "package"):
        (root / folder).mkdir(mode=0o700)
    program, link, node = root / "package/codex", root / "links/codex", root / "links/node"
    for file in (program, node):
        file.write_text('#!/bin/sh\necho "codex-cli 0.172.0"\n')
        file.chmod(0o700)
    link.symlink_to(program)
    paths.codex_path_file.write_text(f"{link}\n")
    paths.codex_path_file.chmod(0o600)
    return Files(root, {
        paths.codex_path_file: "path", link: "link", program: "program", program.parent: "folder", node: "node",
        node.parent: "node folder",
    }, monkeypatch)


def _never(*_args, **_options):
    pytest.fail("an unchecked program was started")


def _good(argv, **_options):
    return subprocess.CompletedProcess(argv, 0, stdout=b"codex-cli 0.172.0\n")


def _steps(files: Files) -> list[str]:
    """The questions that the test names. The way to a file asks about its folders too, with ``lstat``."""
    return list(dict.fromkeys(step for step in files.asked if not (step.startswith("lstat") and step.endswith("folder"))))


def test_the_steps_are_all_the_questions_of_one_check(paths, files):
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_good) == "supported"
    assert _steps(files) == STEPS


@pytest.mark.parametrize("code", NO_ROOM, ids=errno.errorcode.get)
@pytest.mark.parametrize("step", [*STEPS, "lstat folder", "lstat node folder"])
def test_a_check_without_room_is_no_answer_and_the_next_one_succeeds(paths, files, step, code):
    files.fail = step, code
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "no_answer"
    files.fail = None
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_good) == "supported"


@pytest.mark.parametrize("code", NO_ROOM, ids=errno.errorcode.get)
def test_without_room_a_missing_path_file_is_not_taken_for_a_choice(paths, files, code):
    paths.codex_path_file.unlink()
    files.fail = "lstat path", code
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "no_answer"
    files.fail = None
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "not_set_up"


@pytest.mark.parametrize("code", [errno.ENOENT, errno.EACCES, errno.ELOOP, errno.EIO], ids=errno.errorcode.get)
@pytest.mark.parametrize("step", STEPS[:8])
def test_every_other_failure_still_refuses_the_program(paths, files, step, code):
    files.fail = step, code
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "not_allowed"


def test_the_running_board_asks_again_after_a_check_without_room(paths, files, tmp_path):
    clock = FakeClock(1_000)
    files.fail = "open path", errno.EMFILE
    with closing(Store(tmp_path / "board.db", clock=clock)) as store:
        runtime = PickupRuntime(store, paths, lambda: None)
        try:
            assert runtime.start()
            assert (runtime.wake_available, runtime.codex_reason) == (False, "codex_no_answer")
            files.fail = None
            clock.advance(30)
            ends = time.monotonic() + MUST_HAPPEN
            while not (runtime._scheduler.tick() and runtime.wake_available):
                assert time.monotonic() < ends, "it did not happen in time"
                time.sleep(0.01)
            assert runtime.codex_reason is None
        finally:
            assert runtime.stop()


@pytest.mark.parametrize("job", [
    lambda paths: DoorbellJob(1, THREAD, paths.codex_path_file, paths.state),
    lambda paths: HandshakeJob(THREAD, "w-" + "0" * 16, paths.codex_path_file, paths.state, "seat@0123456789ab"),
], ids=["notice", "confirmation"])
@pytest.mark.parametrize("step", STEPS)
def test_a_send_without_room_starts_nothing_and_says_that_nothing_went_out(paths, files, step, job):
    files.fail = step, errno.EMFILE
    result = run_wake(job(paths), runner=_never)
    assert (result.outcome, result.native_item_id) == ("unavailable", None)


def test_a_path_file_that_cannot_be_reached_counts_as_a_choice(paths, files):
    paths.codex_path_file.unlink()
    files.fail = "lstat path", errno.EACCES
    assert probe_codex_version(paths.codex_path_file, paths.state, runner=_never) == "not_allowed"


macos = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")


@pytest.fixture
def opencode(paths, files, tmp_path, monkeypatch):
    """The named program, and another valid one in a default place. Nothing may start."""
    other = tmp_path.resolve() / "links/other"
    other.write_text("#!/bin/sh\nexit 9\n")
    other.chmod(0o700)
    monkeypatch.setattr(wake_opencode, "_PLACES", (tmp_path.resolve() / "links/codex", other))
    monkeypatch.setattr(wake_opencode.subprocess, "Popen", _never)
    chosen = []
    trusted = wake_opencode.trusted_executable
    monkeypatch.setattr(wake_opencode, "trusted_executable", lambda path: chosen.append(path.name) or trusted(path))
    host = OpenCode(paths.codex_path_file, paths.state)

    def refused() -> str:
        with pytest.raises(HostUnavailable) as held:
            host.look("ses_firstchat00000Aab12")
        assert "other" not in chosen
        return held.value.reason

    return SimpleNamespace(refused=refused, find=host._find)


@macos
@pytest.mark.parametrize("code", NO_ROOM, ids=errno.errorcode.get)
@pytest.mark.parametrize("step", ["lstat path", *STEPS[:8]])
def test_opencode_without_room_is_unclear_and_no_other_program_is_chosen(files, opencode, step, code):
    files.fail = step, code
    assert opencode.refused() == "opencode_unclear"
    files.fail = None
    assert opencode.find().name == "codex"


@macos
@pytest.mark.parametrize("code", NO_ROOM, ids=errno.errorcode.get)
def test_opencode_without_room_for_the_last_look_at_its_program_is_unclear(files, opencode, code):
    files.fail, files.skip = ("stat program", code), 1
    assert opencode.refused() == "opencode_unclear"


@macos
@pytest.mark.parametrize("code", NO_ROOM, ids=errno.errorcode.get)
def test_a_default_place_without_room_does_not_lead_to_the_next_one(paths, files, opencode, code):
    paths.codex_path_file.unlink()
    files.fail = "stat link", code
    assert opencode.refused() == "opencode_unclear"
    files.fail = None
    assert opencode.find().name == "codex"


@macos
@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO], ids=errno.errorcode.get)
def test_a_choice_that_cannot_be_reached_is_refused_and_not_passed_over(paths, files, opencode, code):
    files.fail = "lstat path", code
    paths.codex_path_file.chmod(0)  # A file that cannot be asked about cannot be read either.
    assert opencode.refused() == "opencode_missing"


@macos
@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO], ids=errno.errorcode.get)
def test_a_default_place_that_cannot_be_reached_still_has_to_pass_the_whole_check(paths, files, opencode, code):
    paths.codex_path_file.unlink()
    files.fail = "stat link", code
    assert opencode.find().name == "codex"
    files.fail = "stat program", code
    assert opencode.refused() == "opencode_missing"


@macos
@pytest.mark.parametrize("code", [errno.ENOENT, errno.ENOTDIR, errno.ELOOP], ids=errno.errorcode.get)
def test_a_default_place_without_a_program_leads_to_the_next_one(paths, files, tmp_path, monkeypatch, code):
    other = tmp_path.resolve() / "links/node"
    monkeypatch.setattr(wake_opencode, "_PLACES", (tmp_path.resolve() / "links/codex", other))
    paths.codex_path_file.unlink()
    files.fail = "stat link", code
    assert OpenCode(paths.codex_path_file, paths.state)._find() == other


@macos
def test_a_wake_held_without_room_goes_out_at_the_next_look(tmp_path, monkeypatch):
    with chat_board(tmp_path, monkeypatch) as board:
        files = Files(tmp_path, {board.paths.opencode_path_file: "path"}, monkeypatch)
        files.fail = "lstat path", errno.EMFILE
        board.ask()
        board.step(3)
        shown = board.show()
        assert (shown["wake"], shown["unavailable_reason"], board.sends(), board.charges()) == ("unavailable", "opencode_unclear", 0, 0)
        files.fail = None
        board.run(60)
        assert (board.show()["wake"], board.sends(), board.charges()) == ("verified", 1, 1)
