"""A program that others can change is refused, and the owner gets the command that repairs it."""

import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from agent_board import cli, cli_lifecycle, cli_owner, cli_status, program_rights, wake_opencode
from agent_board.cli_opencode import not_confirmed, waits
from agent_board.errors import InvalidTransition
from agent_board.next_steps import codex_wake_off
from agent_board.paths import Paths
from agent_board.trusted_program import configured_path, trusted_executable
from agent_board.wake_codex import probe_codex_version
from helpers_init import Computer, computer  # noqa: F401

ASK = "To repair it, run this, then run board init again: "
RUN = "To repair it, run: "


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
    program = install(codex.base / "package/codex")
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
    command = program_rights.program_repair(program)
    subprocess.run(["/bin/sh", "-ec", command], check=True, timeout=5, cwd=tmp_path)
    assert trusted_executable(program) == program and (mode(program), mode(program.parent)) == (0o755, 0o755)
    assert sorted(place.name for place in tmp_path.rglob("*")) == sorted({folder, "codex", *(["home"] if (tmp_path / "home").exists() else [])})


@pytest.mark.parametrize("folder", ["a\nb", "a\x1b[2Jb", "a\rb", "a\tb", "a\x7fb", "a\u202eb", "a\u2028b"])
def test_a_path_that_cannot_be_shown_gets_no_command(tmp_path, paths, folder):
    program = install(tmp_path / folder / "codex")
    assert trusted_executable(program) is None and program_rights.program_repair(program) is None
    link = tmp_path / "codex"
    link.symlink_to(program)
    assert program_rights.program_repair(link) is None
    name(paths.codex_path_file, link)
    assert program_rights.codex_repair(paths) is None


def _owned_by(monkeypatch, *places: Path, uid: int) -> None:
    real = Path.stat

    def seen(path, **options):
        fields = list(info := real(path, **options))
        fields[stat.ST_UID] = uid
        return os.stat_result(fields) if path in places else info

    monkeypatch.setattr(Path, "stat", seen)


@pytest.mark.parametrize("other", [0, 54321], ids=["root", "another user"])
@pytest.mark.parametrize("which", ["program", "folder", "both"])
def test_what_belongs_to_somebody_else_gets_no_command(tmp_path, monkeypatch, which, other):
    program = install(tmp_path / "open/codex")
    _owned_by(monkeypatch, *{"program": [program], "folder": [program.parent]}.get(which, [program, program.parent]), uid=other)
    assert trusted_executable(program) is None and program_rights.program_repair(program) is None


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
    assert program_rights.program_repair(program) is None


def test_a_path_file_that_others_can_change_is_in_the_command(tmp_path, paths):
    loose = install(tmp_path / "open/codex")
    name(paths.codex_path_file, loose, 0o664)
    command = program_rights.codex_repair(paths)
    assert command == f"chmod go-w {loose} {loose.parent} {paths.codex_path_file}"
    shell(command)
    assert configured_path(paths.codex_path_file) == loose == trusted_executable(loose)
    paths.codex_path_file.chmod(0o664)
    assert program_rights.codex_repair(paths) == f"chmod go-w {paths.codex_path_file}"
    paths.codex_path_file.chmod(0o600)
    assert program_rights.codex_repair(paths) is None


@pytest.mark.parametrize("content", ["codex\n", "\n", "/gone/codex\n", "/" + "x" * 5000, "/a\nb\n", "/a\0b\n"])
def test_a_path_file_that_names_no_program_gets_no_command(tmp_path, paths, monkeypatch, content):
    monkeypatch.chdir(install(tmp_path / "here/codex").parent)  # A short name must not mean the program that lies here.
    paths.codex_path_file.write_text(content)
    paths.codex_path_file.chmod(0o664)
    assert program_rights.codex_repair(paths) is None


def test_a_path_file_that_is_a_link_or_missing_gets_no_command(tmp_path, paths):
    assert program_rights.codex_repair(paths) is None
    name(tmp_path / "elsewhere", install(tmp_path / "open/codex"))
    paths.codex_path_file.symlink_to(tmp_path / "elsewhere")
    assert program_rights.codex_repair(paths) is None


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
def test_a_refused_opencode_program_gets_its_command(tmp_path, paths, opencode, named, capsys):
    command = f"chmod go-w {opencode} {opencode.parent}"
    if named:
        chosen = install(tmp_path / "chosen/opencode")
        name(paths.opencode_path_file, chosen, 0o664)
        command = f"chmod go-w {chosen} {chosen.parent} {paths.opencode_path_file}"
    assert program_rights.opencode_repair(paths) == command
    cli._Output(False).error(InvalidTransition(reason="opencode_missing"))
    shown = capsys.readouterr().err
    assert shown.endswith(f" {THERE}The owner can repair it with: {command}\n") and shown.count("\n") == 1
    shell(command)
    cli._Output(False).error(InvalidTransition(reason="opencode_missing"))
    assert "chmod" not in capsys.readouterr().err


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
