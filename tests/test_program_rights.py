"""A program that others can change is refused, and the owner reads what to do: a command only where it is safe to give one."""

import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys

import pytest

from agent_board import cli, cli_lifecycle, cli_owner, cli_status, program_rights, wake_opencode
from agent_board.cli_opencode import not_confirmed, waits
from agent_board.errors import InvalidTransition
from agent_board.install_look import check_program
from agent_board.next_steps import codex_wake_off
from agent_board.paths import Paths
from agent_board.trusted_program import trusted_executable
from agent_board.wake_codex import probe_codex_version
from conftest import BUILDER, OWNER
from helpers_init import Computer, computer  # noqa: F401
from helpers_server import http_board  # noqa: F401

FIRST = "If other people use this computer, install the program again first: they could have changed it. "
ASK = f"{FIRST}To repair it, run this, then run board init again: "
RUN = f"{FIRST}To repair it, run: "
DECIDE = ("Others may have this right on purpose, so decide yourself: take it away, or install the program in a folder that only you can change")
CODEX_FILE = ("Others could have changed the file codex-path, so do not trust what it names. "
              "Choose the program again: run board init with Codex on your PATH.")
OPENCODE_FILE = ("Others could have changed the file opencode-path, so do not trust what it names. Remove it, then write the program's "
                 "full path in it again, so that only you can change the file.")
MINE = pwd.getpwuid(os.getuid()).pw_gid


@pytest.fixture
def codex(computer) -> Computer:  # noqa: F811
    computer.app("codex", tools="on")
    return computer


def install(program: Path, *, umask: int = 0o002) -> Path:
    """Put a program in place as an installer does under this umask. Ubuntu gives its users 0002."""
    before = os.umask(umask)
    try:
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text("#!/bin/sh\necho codex-cli 0.171.0\n")
        program.chmod(0o777 & ~umask)
    finally:
        os.umask(before)
    for place in (program, program.parent):
        os.chown(place, -1, MINE)  # On macOS a new file has the group of its folder.
    return program


def shell(command: str) -> None:
    subprocess.run(["/bin/sh", "-ec", command], check=True, timeout=5)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def paths() -> Paths:
    found = Paths()
    found.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return found


def name(path_file: Path, program: object, rights: int = 0o600) -> None:
    path_file.write_text(f"{program}\n")
    path_file.chmod(rights)


def test_with_the_umask_of_ubuntu_setup_names_the_command_and_accepts_the_program_after_it(codex):
    program = install(codex.home / ".local/bin/codex")
    folder = program.parent
    assert (mode(program), mode(folder)) == (0o775, 0o775)
    path = f"{folder}:{codex.env['PATH']}"
    text = codex.run(PATH=path)[1]
    assert (f"Codex found at {program}\nThe board does not use it: other users of this computer can change it or its folder.\n"
            f"{ASK}chmod go-w {program} {folder}\n") in text
    assert "[y/N]" not in text and (mode(program), mode(folder)) == (0o775, 0o775)  # The board changed nothing by itself.
    shell(next(line for line in text.splitlines() if line.startswith(ASK)).removeprefix(ASK))
    text = codex.run(answers="y", PATH=path)[1]
    assert "Wrote the Codex path." in text and ASK not in text
    assert probe_codex_version(codex.path_file, codex.base) == "supported"


def test_the_command_names_what_a_link_leads_to(codex):
    program = install(codex.base / "made/codex")
    (codex.bin / "codex").symlink_to(program)
    assert f"{ASK}chmod go-w {program} {program.parent}\n" in codex.run()[1]


def test_setup_says_the_same_about_a_saved_program(codex):
    program = install(codex.base / "open/codex")
    codex.codex_path(program)
    text = codex.run()[1]
    assert f"{codex_wake_off('codex_not_allowed')} {RUN}chmod go-w {program} {program.parent}\n" in text


@pytest.mark.parametrize("folder", ["my apps", "it's", "$(touch hurt)", "a;touch hurt;b", "`touch hurt`", 'say "x" \\ *', "-rf", "~", "h\u00e9 \u4e16"])
def test_the_command_does_only_what_it_says_for_any_name(tmp_path, folder):
    program = install(tmp_path / folder / "codex")
    command = program_rights.program_advice(program).removeprefix(RUN)
    subprocess.run(["/bin/sh", "-ec", command], check=True, timeout=5, cwd=tmp_path)
    assert trusted_executable(program) == program and (mode(program), mode(program.parent)) == (0o755, 0o755)
    assert sorted(place.name for place in tmp_path.rglob("*")) == sorted({folder, "codex", *(["home"] if (tmp_path / "home").exists() else [])})


@pytest.mark.parametrize("folder", ["a\nb", "a\x1b[2Jb", "a\rb", "a\tb", "a\x7fb", "a\u202eb", "a\u2028b"])
def test_a_path_that_cannot_be_shown_gets_no_command(tmp_path, paths, folder):
    program = install(tmp_path / folder / "codex")
    assert trusted_executable(program) is None and program_rights.program_advice(program) is None
    link = tmp_path / "codex"
    link.symlink_to(program)
    assert program_rights.program_advice(link) is None
    name(paths.codex_path_file, link)
    assert program_rights.codex_advice(paths) is None


def _seen_as(monkeypatch, *places: Path, field: int, value: int) -> None:
    """Let these places seem to belong to somebody else, for every way to look at them."""
    for owner, call in ((Path, "stat"), (Path, "lstat"), (os, "fstat")):
        real = getattr(owner, call)

        def seen(target, *, real=real, **options):
            info = real(target, **options)
            if not any(os.path.lexists(place) and os.path.samestat(info, os.lstat(place)) for place in places):
                return info
            fields = list(info)
            fields[field] = value
            return os.stat_result(fields)

        monkeypatch.setattr(owner, call, seen)


@pytest.mark.parametrize("other", [0, 54321], ids=["root", "another user"])
@pytest.mark.parametrize("which", ["program", "folder", "both"])
def test_what_belongs_to_somebody_else_gets_no_command(tmp_path, monkeypatch, which, other):
    program = install(tmp_path / "open/codex")
    places = {"program": [program], "folder": [program.parent]}.get(which, [program, program.parent])
    _seen_as(monkeypatch, *places, field=stat.ST_UID, value=other)
    assert trusted_executable(program) is None and program_rights.program_advice(program) is None


@pytest.mark.parametrize("wrong", ["good", "gone", "a folder", "not executable"])
def test_a_program_that_the_command_would_not_repair_gets_none(tmp_path, wrong):
    program = install(tmp_path / "open/codex", umask=0o022 if wrong == "good" else 0o002)
    match wrong:
        case "gone":
            program.unlink()
        case "a folder":
            program = program.parent
        case "not executable":
            program.chmod(0o664)
    assert program_rights.program_advice(program) is None


@pytest.mark.parametrize("loose", ["program", "folder"])
def test_the_command_names_only_what_others_can_change(tmp_path, loose):
    program = install(tmp_path / "open/codex")
    good, bad = (program.parent, program) if loose == "program" else (program, program.parent)
    good.chmod(0o755)
    assert program_rights.program_advice(program) == f"{RUN}chmod go-w {bad}"


@pytest.mark.parametrize("why", ["everyone", "everyone, the folder", "sticky", "another group", "another group, the folder", "group unknown",
                                 "home", "above home"])
def test_a_right_that_may_be_there_on_purpose_gets_a_sentence_and_no_command(tmp_path, monkeypatch, why):
    program = install(tmp_path / "open/codex")
    folder = program.parent
    match why:
        case "everyone":
            program.chmod(0o777)
        case "everyone, the folder":
            folder.chmod(0o777)
        case "sticky":
            folder.chmod(0o1775)
        case "another group" | "another group, the folder":
            _seen_as(monkeypatch, *([folder] if "folder" in why else [program]), field=stat.ST_GID, value=54321)
        case "group unknown":
            monkeypatch.setattr(program_rights.pwd, "getpwuid", lambda uid: {}[uid])
        case "home":
            monkeypatch.setenv("HOME", str(folder))
        case "above home":
            (folder / "me").mkdir()
            monkeypatch.setenv("HOME", str(folder / "me"))
    assert program_rights.program_advice(program) == f"{DECIDE}."
    assert program_rights.program_advice(program, setup=True) == f"{DECIDE}, then run board init again."


def test_a_place_that_needs_no_change_does_not_hold_the_command_back(tmp_path, monkeypatch):
    program = install(tmp_path / "open/codex")
    program.parent.chmod(0o755)
    monkeypatch.setenv("HOME", str(program.parent))
    assert program_rights.program_advice(program) == f"{RUN}chmod go-w {program}"


@pytest.mark.parametrize("fault", ["group", "everyone", "a link", "a folder", "another user"])
def test_a_path_file_that_cannot_be_trusted_is_not_read_and_gets_no_command(tmp_path, paths, monkeypatch, fault):
    program = install(tmp_path / "open/codex")
    for path_file, words in ((paths.codex_path_file, CODEX_FILE), (paths.opencode_path_file, OPENCODE_FILE)):
        name(path_file, program, {"group": 0o620, "everyone": 0o602}.get(fault, 0o600))
        match fault:
            case "a link":
                path_file.rename(tmp_path / "elsewhere")
                path_file.symlink_to(tmp_path / "elsewhere")
            case "a folder":
                path_file.unlink()
                path_file.mkdir()
            case "another user":
                _seen_as(monkeypatch, path_file, field=stat.ST_UID, value=54321)
        if fault not in ("group", "everyone"):
            words = words.replace("Choose the program again: run", "Remove it, then choose the program again: run")
        advice = program_rights.codex_advice(paths) if path_file == paths.codex_path_file else program_rights.opencode_advice(paths)
        assert advice == words and "chmod" not in advice and str(tmp_path) not in advice


def test_setup_replaces_a_path_file_that_others_could_have_changed(codex):
    program = codex.program()
    codex.codex_path(install(codex.base / "planted/codex"))
    codex.path_file.chmod(0o664)
    text = codex.run(answers="y")[1]
    assert f"{codex_wake_off('codex_not_allowed')} {CODEX_FILE}\n" in text and "planted" not in text and "chmod" not in text
    assert (codex.path_file.read_text(), mode(codex.path_file)) == (f"{program}\n", 0o600)


def test_setup_outside_the_owners_terminal_names_no_command(codex):
    codex.codex_path(install(codex.base / "saved/codex"))
    install(codex.base / "open/codex")
    text = codex.run(terminal=False, PATH=f"{codex.base}/open:{codex.env['PATH']}")[1]
    assert "Codex was found on your PATH.\n" in text
    assert text.count("To see what to do, run board init in your own terminal.\n") == 2
    for shown in (text, json.dumps(codex.json(terminal=False, PATH=f"{codex.base}/open:{codex.env['PATH']}")[1])):
        assert "chmod" not in shown and str(codex.base / "saved") not in shown and str(codex.base / "open") not in shown


@pytest.mark.parametrize("why", ["others can change it", "in the project", "not a full path"])
def test_only_the_owner_reads_where_a_refused_program_was_found(tmp_path, why):
    program = install(tmp_path / "project/bin/codex")
    found = "project/bin/codex" if why == "not a full path" else str(program)
    project = tmp_path / ("project" if why == "in the project" else "elsewhere")
    owner, other = (check_program(found, project, owner=who) for who in (True, False))
    assert owner[0] == f"Codex found at {found}" and other[0] == "Codex was found on your PATH." and other[1] == owner[1]
    assert str(tmp_path) not in " ".join(other) and found not in " ".join(other)


@pytest.mark.parametrize("content", ["codex\n", "\n", "/gone/codex\n", "/" + "x" * 5000, "/a\nb\n", "/a\0b\n"])
def test_a_path_file_that_names_no_program_gets_no_command(tmp_path, paths, monkeypatch, content):
    monkeypatch.chdir(install(tmp_path / "here/codex").parent)  # A short name must not mean the program that lies here.
    paths.codex_path_file.write_text(content)
    paths.codex_path_file.chmod(0o600)
    assert program_rights.codex_advice(paths) is None


def test_without_a_path_file_there_is_nothing_to_say(paths):
    assert program_rights.codex_advice(paths) is None and program_rights.opencode_advice(paths) is None


def test_board_up_ends_with_the_command(tmp_path, paths, monkeypatch, capsys):
    program = install(tmp_path / "my apps/codex")
    name(paths.codex_path_file, program)
    opened = {"origin": "http://127.0.0.1:7401", "code": "c" * 32, "codex_wake": "codex_not_allowed"}
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(cli_lifecycle, "_ensure_listener", lambda *_: None)
    monkeypatch.setattr(cli_owner, "owner_operation", lambda *_: dict(opened))
    monkeypatch.setattr(cli_owner.subprocess, "run", lambda *_args, **_options: None)
    monkeypatch.setattr(sys, "argv", ["board", "up"])
    assert cli.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{codex_wake_off('codex_not_allowed')} {RUN}chmod go-w '{program}' '{program.parent}'")
    monkeypatch.setattr(sys, "argv", ["board", "--json", "up"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == {"opened": True, "codex_wake": "codex_not_allowed"}
    monkeypatch.setattr(sys, "argv", ["board", "up"])
    opened["codex_wake"] = "codex_too_old"
    assert cli.main() == 0
    assert "chmod" not in capsys.readouterr().out


@pytest.fixture
def opencode(tmp_path, monkeypatch) -> Path:
    program = install(tmp_path / "opencode/opencode")
    monkeypatch.setattr(wake_opencode, "_PLACES", (tmp_path / "absent", program))
    return program


THERE = "It is there, but other users of this computer can change it, its folder or opencode-path. "


@pytest.mark.parametrize("named", [False, True])
def test_a_refused_opencode_program_shows_an_agent_no_path_and_no_command(tmp_path, paths, opencode, named, capsys):
    if named:
        opencode = install(tmp_path / "chosen/opencode")
        name(paths.opencode_path_file, opencode)
    command = f"chmod go-w {opencode} {opencode.parent}"
    assert program_rights.opencode_advice(paths) == RUN + command
    for as_json in (False, True):
        cli._Output(as_json).error(InvalidTransition(reason="opencode_missing"))
        shown = capsys.readouterr().err
        assert f" {THERE}The owner can run board status in their own terminal to see what to do." in shown and shown.count("\n") == 1
        assert "chmod" not in shown and str(tmp_path) not in shown
    shell(command)
    cli._Output(False).error(InvalidTransition(reason="opencode_missing"))
    assert "It is there" not in capsys.readouterr().err


@pytest.mark.parametrize("step", [waits("opencode_missing"), waits(not_confirmed("opencode_missing"))])
def test_board_status_adds_the_command_below_the_step(tmp_path, paths, opencode, step):
    program = install(tmp_path / "open/codex")
    name(paths.codex_path_file, program)
    off = codex_wake_off("codex_not_allowed")
    lines = ["2 problems.", "1. ada waits.", f"   {off} Then more.", "2. bob waits.", f"   {step}", "Also for you."]
    assert cli_status.with_repairs(lines, paths) == [
        *lines[:3], f"   {RUN}chmod go-w {program} {program.parent}",
        *lines[3:5], f"   {THERE}{RUN}chmod go-w {opencode} {opencode.parent}", lines[5],
    ]
    shell(f"chmod go-w {program} {program.parent} {opencode} {opencode.parent}")
    assert cli_status.with_repairs(lines, paths) == lines


@pytest.mark.parametrize(("platform", "said"), [("darwin", True), ("linux", False)])
def test_board_status_names_a_refused_opencode_also_before_any_agent_waits_for_it(paths, opencode, monkeypatch, platform, said):
    """The refusal of a wake command sends the owner here. OpenCode wake exists on macOS only."""
    monkeypatch.setattr(sys, "platform", platform)
    note = ["", "Optional: OpenCode cannot be woken yet, because other users of this computer can change its program, its folder or opencode-path.",
            f"   {RUN}chmod go-w {opencode} {opencode.parent}"]
    assert cli_status.with_repairs(["All is well."], paths) == ["All is well.", *(note if said else [])]
    shell(f"chmod go-w {opencode} {opencode.parent}")
    assert cli_status.with_repairs(["All is well."], paths) == ["All is well."]


@pytest.fixture
def status(http_board, monkeypatch, capsys):  # noqa: F811
    """A running board that says that a Codex and an OpenCode program were refused."""
    Paths().save_owner_token(http_board.tokens[OWNER])
    steps = [f"   {codex_wake_off('codex_not_allowed')}", f"   {waits('opencode_missing')}"]
    monkeypatch.setattr(cli_status, "render", lambda *_args, **_options: (1, ["2 problems.", *steps]))
    monkeypatch.setattr(cli_status, "look_at_apps", lambda _paths: [])

    def run(*args, terminal):
        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: terminal)
        monkeypatch.setattr(sys, "argv", ["board", *args, "status"])
        cli.main()
        return capsys.readouterr().out

    return run


def test_only_the_owner_in_a_terminal_reads_a_path_or_a_command_in_status(tmp_path, paths, opencode, status, http_board):  # noqa: F811
    program = install(tmp_path / "open/codex")
    name(paths.codex_path_file, program)
    agent = http_board.tokens[BUILDER].partition(".")[0]
    for args, terminal in ((("--as", agent), False), (("--as", agent), True), ((), False), (("--json",), True), (("--json", "--as", agent), True)):
        shown = status(*args, terminal=terminal)
        assert shown and "chmod" not in shown and str(tmp_path) not in shown
    shown = status(terminal=True)
    assert f"chmod go-w {program} {program.parent}\n" in shown and f"chmod go-w {opencode} {opencode.parent}\n" in shown


def test_the_optional_note_leaves_the_exit_code_of_status(opencode, status, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(cli_status, "render", lambda *_args, **_options: (0, ["All is well."]))
    monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
    monkeypatch.setattr(sys, "argv", ["board", "status"])
    assert cli.main() == 0
    assert "All is well.\n\nOptional: OpenCode cannot be woken yet, " in capsys.readouterr().out
