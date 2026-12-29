"""The OpenCode adapter: which program runs, the guard around it, and how its answers are read."""

import errno
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

from agent_board import store_repo, wake_opencode
from agent_board.errors import NotGitRoot
from agent_board.wake_opencode import HostUnavailable, OpenCode
import opencode_standin as standin

CHAT = "ses_d43572d12ffeR0rLZvmgZJPqtd"
macos = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> OpenCode:
    program = standin.install(tmp_path / "host", chats={CHAT: standin.chat(tmp_path)})
    path_file = tmp_path / "opencode-path"
    path_file.write_text(f"{program}\n")
    path_file.chmod(0o600)
    monkeypatch.setattr(wake_opencode, "_PLACES", ())
    (tmp_path / "state").mkdir()
    return OpenCode(path_file, tmp_path / "state")


def _program(tmp_path: Path) -> Path:
    return tmp_path / "host" / "opencode"


def _reason(host: OpenCode, chat: str = CHAT) -> str:
    with pytest.raises(HostUnavailable) as error:
        host.look(chat)
    assert str(error.value) == error.value.reason
    return error.value.reason


@macos
def test_a_look_reads_the_chat_and_its_service(host: OpenCode, tmp_path: Path) -> None:
    look = host.look(CHAT)
    assert (look.service_pid, look.title, look.folder, look.is_sub_agent, look.is_archived) == (
        4242, "Fix the login page", str(tmp_path), False, False)
    assert "login" not in repr(look) and str(tmp_path) not in repr(look)


@macos
def test_only_the_listed_commands_run_and_the_version_is_asked_once(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_PASSWORD", "secret")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("SOMETHING_ELSE", "x")
    host.look(CHAT)
    host.look(CHAT)
    calls = standin.calls(_program(tmp_path))
    look = [["service", "status"], ["api", "get", "/api/info"], ["api", "session.get", "--param", f"sessionID={CHAT}"]]
    assert [call["arguments"] for call in calls] == [["--version"], *look, *look]
    allowed = {"HOME", "USER", "LANG", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"}
    for call in calls:
        # macOS and Python add their own names. Nothing of the caller's may come through.
        assert set(call["environment"]) - allowed <= {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
        assert Path(call["folder"]) == (tmp_path / "state").resolve()
    assert "XDG_DATA_HOME" in calls[0]["environment"]


# The guard.

@macos
def test_the_guard_stops_a_child_and_a_signal(tmp_path: Path) -> None:
    child = [*wake_opencode.guarded(Path("/bin/sh")), "-c", "(echo child)"]
    assert subprocess.run(child, capture_output=True, check=False).stdout == b""
    target = subprocess.Popen(["/bin/sleep", "30"])
    try:
        stop = [*wake_opencode.guarded(Path("/bin/sh")), "-c", f"kill -TERM {target.pid}"]
        assert subprocess.run(stop, capture_output=True, check=False).returncode != 0
        assert target.poll() is None
    finally:
        target.kill()
        target.wait()


@macos
def test_a_stopped_service_is_never_started(host: OpenCode, tmp_path: Path) -> None:
    program = _program(tmp_path)
    standin.write(program, service="stopped")
    assert _reason(host) == "opencode_stopped"
    # The status answer comes first, so the command that could start a service is not even run.
    assert [call["arguments"] for call in standin.calls(program)] == [["--version"], ["service", "status"]]
    # Between two commands the service can stop. Then the guard is what holds.
    standin.write(program, service="stopped", looks_alive=True)
    assert _reason(host) == "opencode_unclear"
    assert standin.calls(program)[-1]["arguments"] == ["api", "get", "/api/info"]
    assert not (program.parent / "started").exists()


def test_the_stand_in_is_as_dangerous_as_the_real_command(tmp_path: Path) -> None:
    program = standin.install(tmp_path / "host", service="stopped")
    subprocess.run([str(program), "api", "get", "/api/info"], capture_output=True, check=True)
    assert (program.parent / "started").exists()


@macos
def test_a_hanging_service_is_never_killed(host: OpenCode, tmp_path: Path) -> None:
    service = subprocess.Popen(["/bin/sleep", "60"])
    try:
        standin.write(_program(tmp_path), service="hanging", looks_alive=True, pid=service.pid)
        started = time.monotonic()
        assert _reason(host) in ("opencode_stopped", "opencode_unclear")
        assert time.monotonic() - started < 8
        assert service.poll() is None
    finally:
        service.kill()
        service.wait()


@macos
def test_a_slow_command_ends_after_its_own_limit(host: OpenCode, tmp_path: Path) -> None:
    standin.write(_program(tmp_path), slow=30)
    started = time.monotonic()
    assert _reason(host) == "opencode_stopped"
    assert time.monotonic() - started < 6
    leftover = subprocess.run(["/bin/ps", "-axo", "command"], capture_output=True, text=True, check=True).stdout
    assert str(_program(tmp_path)) not in leftover


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_without_a_guard_nothing_runs(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    if platform == "darwin":
        monkeypatch.setattr(wake_opencode, "_SANDBOX", tmp_path / "absent")
    assert _reason(host) == "opencode_guard"
    assert standin.calls(_program(tmp_path)) == []


@macos
@pytest.mark.parametrize("profile", [
    "(version 1)(allow default)", "(version 1)(allow default)(deny signal)", "(version 1)(allow default)(deny process-fork)", "(not a profile",
], ids=["nothing denied", "a child may start", "a signal may go out", "broken"])
def test_a_guard_that_does_not_hold_is_not_used(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str) -> None:
    monkeypatch.setattr(wake_opencode, "_PROFILE", profile)
    assert _reason(host) == "opencode_guard"
    assert standin.calls(_program(tmp_path)) == []


# Which program.

@macos
def test_the_first_place_that_exists_is_used(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = standin.install(tmp_path / "other", version="2.1.4", chats={CHAT: standin.chat(tmp_path, "Other")})
    monkeypatch.setattr(wake_opencode, "_PLACES", (tmp_path / "absent", other))
    assert host.look(CHAT).title == "Fix the login page"
    (tmp_path / "opencode-path").unlink()
    assert host.look(CHAT).title == "Other"


@pytest.mark.parametrize("content", ["", "relative/opencode\n", "/absent/opencode\n"])
def test_a_bad_path_file_never_falls_through(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    other = standin.install(tmp_path / "other", chats={CHAT: standin.chat(tmp_path)})
    monkeypatch.setattr(wake_opencode, "_PLACES", (other,))
    monkeypatch.setattr(wake_opencode, "_SANDBOX", Path("/bin/sh"))
    (tmp_path / "opencode-path").write_text(content)
    assert _reason(host) == "opencode_missing"
    assert standin.calls(other) == []


@pytest.mark.parametrize("break_it", ["writable", "folder", "absent", "plain"])
def test_a_program_others_can_change_is_refused(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, break_it: str) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(wake_opencode, "_SANDBOX", Path("/bin/sh"))
    program = _program(tmp_path)
    if break_it == "writable":
        program.chmod(0o722)
    elif break_it == "folder":
        program.parent.chmod(0o777)
    elif break_it == "plain":
        program.chmod(0o600)
    else:
        program.unlink()
    assert _reason(host) == "opencode_missing"
    assert standin.calls(program) == []


def test_the_search_path_is_never_used(host: OpenCode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(wake_opencode, "_SANDBOX", Path("/bin/sh"))
    monkeypatch.setenv("PATH", str(tmp_path / "host"))
    (tmp_path / "opencode-path").unlink()
    assert _reason(host) == "opencode_missing"


@pytest.mark.parametrize(("printed", "supported"), [
    ("opencode v2.1.4", True), ("2.1.4", True), ("opencode v2.4.5", True), ("opencode v2.99.0", True),
    ("opencode v2.1.3", False), ("opencode v2.1.4-beta.1", False), ("opencode v3.0.0", False), ("1.19.0", False),
    ("opencode v2.4.5 and more", False), ("", False),
])
def test_the_supported_versions(printed: str, supported: bool) -> None:
    assert wake_opencode.supported(printed) is supported


@macos
def test_a_changed_program_is_checked_again(host: OpenCode, tmp_path: Path) -> None:
    host.look(CHAT)
    program = _program(tmp_path)
    standin.write(program, version="3.0.0", service_version="2.4.5", chats={CHAT: standin.chat(tmp_path)})
    host.look(CHAT)
    replaced = program.with_name("new")
    replaced.write_bytes(program.read_bytes())
    replaced.chmod(0o700)
    replaced.replace(program)
    assert _reason(host) == "opencode_version"


@macos
@pytest.mark.parametrize(("command", "service"), [("2.4.5", "2.1.4"), ("2.1.4", "2.4.5"), ("2.1.4", "2.1.4")])
def test_a_supported_command_and_service_may_differ(host: OpenCode, tmp_path: Path, command: str, service: str) -> None:
    standin.write(_program(tmp_path), version=command, service_version=service, chats={CHAT: standin.chat(tmp_path)})
    assert host.look(CHAT).service_pid == 4242


@macos
def test_a_replaced_service_is_checked_at_every_look(host: OpenCode, tmp_path: Path) -> None:
    program, chats = _program(tmp_path), {CHAT: standin.chat(tmp_path)}
    host.look(CHAT)
    for service in ("3.0.0", "2.1.3", "2.1.4-beta.1", ""):
        standin.write(program, service_version=service, chats=chats)
        assert _reason(host) == "opencode_version"
        # The chat is not asked for.
        assert standin.calls(program)[-1]["arguments"] == ["api", "get", "/api/info"]
    standin.write(program, service_version="2.5.0", chats=chats)
    assert host.look(CHAT).service_pid == 4242


# Reading the answers.

@macos
@pytest.mark.parametrize(("state", "reason"), [
    ({"url": "http://0.0.0.0:49374"}, "opencode_not_local"),
    ({"url": "http://192.168.1.4:49374"}, "opencode_not_local"),
    ({"url": "http://127.0.0.1.example.com:49374"}, "opencode_not_local"),
    ({"urls": ["http://127.0.0.1:49374", "http://192.168.1.4:49374"]}, "opencode_not_local"),
    # Measured with 2.1.4 and 2.4.5: a service on all addresses says so in its status and lists every address.
    ({"url": "http://[::]:49374"}, "opencode_not_local"),
    ({"urls": ["http://[::1]:49374", "http://[fe80::1]:49374"]}, "opencode_not_local"),
    # A local status alone does not prove that no other address is open.
    ({"urls": []}, "opencode_unclear"),
    ({"urls": None}, "opencode_unclear"),
    ({"omit": ["urls"]}, "opencode_unclear"),
    ({"omit": ["version"]}, "opencode_unclear"),
    ({"service_version": 2}, "opencode_unclear"),
    ({"url": "file:///tmp/x"}, "opencode_unclear"),
    ({"url": "running somewhere"}, "opencode_unclear"),
    ({"pid": 0}, "opencode_unclear"),
    ({"pid": "12"}, "opencode_unclear"),
    ({"raw": "{", "exit": 0}, "opencode_unclear"),
    ({"raw": "stopped", "exit": 1}, "opencode_unclear"),
    ({"raw": "x" * 1000, "times": 1000}, "opencode_unclear"),
    ({"chats": {}}, "opencode_gone"),
], ids=str)
def test_an_answer_that_cannot_be_used_is_refused(host: OpenCode, tmp_path: Path, state: dict[str, object], reason: str) -> None:
    standin.write(_program(tmp_path), **{"chats": {CHAT: standin.chat(tmp_path)}, **state})
    assert _reason(host) == reason


@macos
@pytest.mark.parametrize("url", ["http://localhost:49374", "http://[::1]:49374"])
def test_each_name_of_this_computer_is_local(host: OpenCode, tmp_path: Path, url: str) -> None:
    standin.write(_program(tmp_path), url=url, chats={CHAT: standin.chat(tmp_path)})
    assert host.look(CHAT).service_pid == 4242


@macos
@pytest.mark.parametrize("wrong", [{"id": "ses_anotherchat"}, {"location": {}}, {"location": {"directory": "relative"}}, {"title": 5}, {"time": None}], ids=str)
def test_a_chat_that_does_not_fit_is_unclear(host: OpenCode, tmp_path: Path, wrong: dict[str, object]) -> None:
    standin.write(_program(tmp_path), chats={CHAT: standin.chat(tmp_path, **wrong)})
    assert _reason(host) == "opencode_unclear"


@macos
def test_a_sub_agent_and_an_archived_chat_are_seen(host: OpenCode, tmp_path: Path) -> None:
    standin.write(_program(tmp_path), chats={
        CHAT: standin.chat(tmp_path, parentID="ses_parentparent"), "ses_archivedone": standin.chat(tmp_path, time={"archived": 5})})
    assert host.look(CHAT).is_sub_agent
    assert host.look("ses_archivedone").is_archived


@pytest.mark.parametrize("chat", ["", "ses_short", "ses_" + "a" * 65, "ses_abcdefgh1/..", "msg_abcdefgh1234", "ses_abcdefgh\n", "ses_ábcdefgh"])
def test_an_id_of_another_form_is_never_passed_on(host: OpenCode, tmp_path: Path, chat: str) -> None:
    assert not wake_opencode.is_chat_id(chat)
    with pytest.raises(ValueError, match="chat id"):
        host.look(chat)
    assert standin.calls(_program(tmp_path)) == []


@macos
def test_one_command_runs_at_a_time(host: OpenCode, tmp_path: Path) -> None:
    host.look(CHAT)
    standin.write(_program(tmp_path), slow=0.3, chats={CHAT: standin.chat(tmp_path)})
    running, peak = [0], [0]
    original, lock = host._run, threading.Lock()

    def watched(*arguments: object, **options: object) -> tuple[int, bytes]:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        try:
            return original(*arguments, **options)  # type: ignore[arg-type]
        finally:
            with lock:
                running[0] -= 1

    host._run = watched  # type: ignore[method-assign]
    threads = [threading.Thread(target=host.look, args=(CHAT,)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert peak[0] == 1


# What a person is shown.

@pytest.mark.parametrize(("text", "limit", "shown"), [
    ("Fix the login page", 80, "Fix the login page"),
    ("a\x1b[31mred\x07\r\nb", 80, "a[31mredb"),
    ("left\u202eright\u200b\u2028", 80, "leftright"),
    ("x" * 100, 80, "x" * 79 + "…"),
    ("x" * 80, 80, "x" * 80),
])
def test_control_characters_go_and_long_text_is_cut(text: str, limit: int, shown: str) -> None:
    assert wake_opencode.plain(text, limit) == shown


# The chat's project.

def _git(folder: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], check=True, capture_output=True)


def test_subfolders_and_linked_worktrees_belong_to_the_project(tmp_path: Path) -> None:
    project, other = tmp_path / "project", tmp_path / "other"
    for folder in (project, other):
        folder.mkdir()
        _git(folder, "init", "-q")
        _git(folder, "commit", "-q", "--allow-empty", "-m", "first")
    (project / "sub").mkdir()
    _git(project, "worktree", "add", "-q", str(tmp_path / "linked"))
    git_dir = str((project / ".git").resolve())
    for inside in (project, project / "sub", tmp_path / "linked"):
        assert wake_opencode.in_project(str(inside), git_dir)
    (tmp_path / "plain").mkdir()
    for outside in (other, tmp_path / "plain", tmp_path / "absent"):
        assert not wake_opencode.in_project(str(outside), git_dir)


@pytest.fixture
def project(tmp_path: Path) -> tuple[str, str]:
    """A folder inside a repository, and its Git directory."""
    _git(tmp_path, "init", "-q")
    return str(tmp_path), str((tmp_path / ".git").resolve())


@pytest.mark.parametrize("error", [
    BlockingIOError(errno.EAGAIN, "no process"), OSError(errno.EMFILE, "no file"), FileNotFoundError(errno.ENOENT, "no git"),
    subprocess.TimeoutExpired("git", 2), subprocess.CalledProcessError(-9, "git"), subprocess.CalledProcessError(128, "git"),
], ids=["no process", "no file", "no git", "too slow", "killed", "refused"])
def test_without_an_answer_from_git_the_project_is_not_known(project: tuple[str, str], monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fails(*_: object, **__: object) -> None:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(store_repo.subprocess, "run", fails)
        with pytest.raises(HostUnavailable, match="opencode_unclear"):
            wake_opencode.in_project(*project)
        # Every other user of Git still sees one kind of refusal.
        with pytest.raises(NotGitRoot):
            store_repo.git(Path(project[0]), "rev-parse")
    assert wake_opencode.in_project(*project)


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENOMEM, errno.EACCES, errno.ENOENT])
def test_two_git_folders_that_cannot_be_compared_are_not_two_projects(
    project: tuple[str, str], monkeypatch: pytest.MonkeyPatch, code: int,
) -> None:
    def fails(*_: object) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(Path, "samefile", fails)
    _is_unclear(*project)


def _is_unclear(folder: Path | str, git_dir: str) -> None:
    with pytest.raises(HostUnavailable, match="opencode_unclear"):
        wake_opencode.in_project(str(folder), git_dir)


def test_a_damaged_checkout_is_not_another_project(tmp_path: Path) -> None:
    project, linked = tmp_path / "project", tmp_path / "linked"
    (project / "sub").mkdir(parents=True)
    _git(project, "init", "-q")
    _git(project, "commit", "-q", "--allow-empty", "-m", "first")
    _git(project, "worktree", "add", "-q", str(linked))
    git_dir, config = str((project / ".git").resolve()), project / ".git" / "config"
    sound = config.read_text()
    config.write_text(f"{sound}[broken\n")
    for folder in (project, project / "sub", project / ".git", linked):
        _is_unclear(folder, git_dir)
    config.write_text(sound)
    for folder in (project, project / "sub", linked):
        assert wake_opencode.in_project(str(folder), git_dir)


def test_a_damaged_project_inside_another_repository_is_not_that_one(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    for folder in (tmp_path, project):
        _git(folder, "init", "-q")
    git_dir, head = str((project / ".git").resolve()), project / ".git" / "HEAD"
    sound = head.read_text()
    # Git passes over a folder without a sound HEAD and answers for the repository around it.
    head.write_text("")
    for folder in (project, tmp_path):
        _is_unclear(folder, git_dir)
    head.write_text(sound)
    assert wake_opencode.in_project(str(project), git_dir)
    assert not wake_opencode.in_project(str(tmp_path), git_dir)


@pytest.fixture
def nested(tmp_path: Path) -> tuple[Path, str]:
    """A repository inside another one, and the Git directory of the outer one."""
    inner = tmp_path / "outer" / "inner"
    (inner / "sub").mkdir(parents=True)
    for folder in (inner.parent, inner):
        _git(folder, "init", "-q")
        _git(folder, "commit", "-q", "--allow-empty", "-m", "first")
    return inner, str((inner.parent / ".git").resolve())


@pytest.mark.parametrize("damage", ["HEAD is empty", "no HEAD", "no objects", "no refs", "bare without refs", "link to nowhere"])
def test_a_damaged_repository_inside_the_project_is_not_the_project(nested: tuple[Path, str], damage: str) -> None:
    inner, git_dir = nested
    assert not wake_opencode.in_project(str(inner), git_dir)
    if damage == "HEAD is empty":
        (inner / ".git" / "HEAD").write_text("")
    elif damage == "link to nowhere":
        shutil.rmtree(inner / ".git")
        (inner / ".git").symlink_to(inner / "gone")
    elif damage == "bare without refs":
        shutil.rmtree(inner)
        inner.mkdir()
        _git(inner, "init", "-q", "--bare")
        (inner / "sub").mkdir()
        shutil.rmtree(inner / "refs")
    else:
        part = inner / ".git" / damage.removeprefix("no ")
        part.rename(inner / "sub" / "kept")
    # Git says nothing about it and answers for the repository around it.
    assert Path(store_repo.git(inner, "rev-parse", "--path-format=absolute", "--git-common-dir")).samefile(git_dir)
    for folder in (inner, inner / "sub"):
        _is_unclear(folder, git_dir)
    assert wake_opencode.in_project(str(inner.parent), git_dir)


def test_a_damaged_repository_is_not_another_project_either(nested: tuple[Path, str], tmp_path: Path) -> None:
    inner, _ = nested
    third = tmp_path / "third"
    third.mkdir()
    _git(third, "init", "-q")
    git_dir = str((third / ".git").resolve())
    assert not wake_opencode.in_project(str(inner), git_dir)
    (inner / ".git" / "HEAD").write_text("")
    _is_unclear(inner, git_dir)


@pytest.mark.parametrize("damage", ["", "gitdir: nowhere\n"], ids=["empty", "names nothing"])
def test_a_damaged_link_to_a_repository_is_not_the_project(tmp_path: Path, damage: str) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "first")
    linked, git_dir = tmp_path / ".board" / "worktrees" / "one", str((tmp_path / ".git").resolve())
    _git(tmp_path, "worktree", "add", "-q", str(linked))
    assert wake_opencode.in_project(str(linked), git_dir)
    # Git refuses this one by itself.
    (linked / ".git").write_text(damage)
    _is_unclear(linked, git_dir)


def test_every_sound_way_into_the_project_stays_the_project(nested: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inner, git_dir = nested
    outer = inner.parent
    linked = outer / ".board" / "worktrees" / "one"
    _git(outer, "worktree", "add", "-q", str(linked))
    (linked / "deep" / "er").mkdir(parents=True)
    # Git looks through these: an empty folder named .git, and a folder that only holds a file named HEAD.
    for ignored in ("plain/.git", "notes/sub"):
        (outer / ignored).mkdir(parents=True)
    (outer / "notes" / "HEAD").write_text("a note")
    (tmp_path / "link").symlink_to(outer / "notes")
    (tmp_path / "moved.git").symlink_to(outer / ".git")
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / ".git").symlink_to(outer / ".git")
    inside = [outer, linked, linked / "deep" / "er", outer / "plain", outer / "notes" / "sub", tmp_path / "link" / "sub", tmp_path / "second",
              outer / ".git", outer / ".git" / "refs", outer / ".git" / "worktrees" / "one"]
    started: list[object] = []
    run = subprocess.run
    monkeypatch.setattr(store_repo.subprocess, "run", lambda *args, **options: started.append(args) or run(*args, **options))
    for folder in inside:
        assert wake_opencode.in_project(str(folder), git_dir), folder
    assert wake_opencode.in_project(str(outer), str(tmp_path / "moved.git"))
    # One start of Git for each.
    assert len(started) == len(inside) + 1


def test_a_submodule_and_a_bare_repository_are_projects_of_their_own(nested: tuple[Path, str], tmp_path: Path) -> None:
    inner, git_dir = nested
    outer, bare = inner.parent, tmp_path / "bare.git"
    _git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "module")
    assert not wake_opencode.in_project(str(outer / "module"), git_dir)
    assert wake_opencode.in_project(str(outer / "module"), str((outer / ".git" / "modules" / "module").resolve()))
    _git(tmp_path, "clone", "-q", "--bare", str(outer), str(bare))
    _git(bare, "worktree", "add", "-q", str(tmp_path / "of-bare"))
    for folder in (bare, bare / "refs", tmp_path / "of-bare"):
        assert wake_opencode.in_project(str(folder), str(bare.resolve()))
        assert not wake_opencode.in_project(str(folder), git_dir)


@pytest.mark.parametrize("closed", [".git", "."])
def test_a_checkout_that_may_not_be_read_is_not_another_project(project: tuple[str, str], closed: str) -> None:
    folder, git_dir = project
    place = Path(folder) / closed
    place.chmod(0)
    try:
        _is_unclear(folder, git_dir)
    finally:
        place.chmod(0o700)
    assert wake_opencode.in_project(folder, git_dir)


def test_only_a_sound_checkout_or_none_at_all_is_another_project(project: tuple[str, str], tmp_path_factory: pytest.TempPathFactory) -> None:
    _, git_dir = project
    outside = tmp_path_factory.mktemp("outside")
    other, plain, bare = outside / "other", outside / "plain", outside / "bare"
    for folder in (other, plain, bare):
        folder.mkdir()
    _git(other, "init", "-q")
    _git(bare, "init", "-q", "--bare")
    (outside / "file").write_text("")
    for folder in (other, plain, bare, outside / "absent", outside / "absent" / "deeper", outside / "file"):
        assert not wake_opencode.in_project(str(folder), git_dir)
    # Git cannot answer for these, so nothing says that they are another project.
    for damaged in (other / ".git", bare):
        (damaged / "config").write_text("[broken\n")
    _is_unclear(other, git_dir)
    _is_unclear(bare, git_dir)
    # Nor is anything known without the board's own Git folder.
    third = outside / "third"
    third.mkdir()
    _git(third, "init", "-q")
    _is_unclear(third, str(outside / "gone" / ".git"))


def test_a_folder_without_a_checkout_needs_no_git_to_be_known(
    project: tuple[str, str], tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails(*_: object, **__: object) -> None:
        raise OSError(errno.EMFILE, "no file")

    monkeypatch.setattr(store_repo.subprocess, "run", fails)
    assert not wake_opencode.in_project(str(tmp_path_factory.mktemp("plain")), project[1])
