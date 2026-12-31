"""The Codex program for wakes in `board init`: which one is offered, which one is refused and why, and what is saved."""

import stat

import pytest

from agent_board.wake_codex import probe_codex_version
from helpers_init import Computer, computer, next_step  # noqa: F401

TOO_OLD = "#!/bin/sh\necho codex-cli 0.150.0\n"
OFF = "Codex wake is off. "


def offer(program):
    return f"Codex found at {program}\nUse {program} to deliver wakes to individually approved Codex chats? [y/N] "


@pytest.fixture
def codex(computer) -> Computer:  # noqa: F811
    computer.app("codex", tools="on")
    return computer


def test_the_path_on_path_is_saved_and_not_what_it_links_to(codex):
    """A package manager puts a link beside ``node``. Behind the link there is no ``node``, so only the link starts."""
    script = codex.program("lib/codex.js", text="#!/usr/bin/env node\n")
    codex.program("bin/node", text="#!/bin/sh\necho codex-cli 0.171.0\n")
    link = codex.bin / "codex"
    link.symlink_to(script)
    code, text = codex.run(answers="y")
    assert code == 0 and offer(link) in text and "Wrote the Codex path. The board uses it from its next start.\n" in text
    assert str(script) not in text and codex.path_file.read_text() == f"{link}\n"
    assert stat.S_IMODE(codex.path_file.stat().st_mode) == 0o600
    assert probe_codex_version(codex.path_file, codex.base) == "supported"
    codex.path_file.write_text(f"{script}\n")
    assert probe_codex_version(codex.path_file, codex.base) == "unavailable"  # What saving the target would have led to.


@pytest.mark.parametrize("text, words", [
    (TOO_OLD, "Codex is too old for wake: it needs Codex CLI 0.171.0 or later. Update Codex, then run board init again."),
    ("#!/bin/sh\nexit 1\n", "The Codex program did not say its version. Repair or reinstall it, then run board init again."),
])
def test_a_program_that_fails_the_check_is_not_saved(codex, text, words):
    codex.program(text=text)
    code, shown = codex.run(answers="y")
    assert code == 0 and f"The Codex path was not saved. {words}\n" in shown and "Wrote" not in shown
    assert not codex.path_file.exists() and not list(codex.path_file.parent.glob(".codex-path*"))


def test_no_leaves_nothing_behind(codex):
    codex.program()
    code, text = codex.run(answers="n")
    assert code == 0 and not codex.path_file.exists()
    assert "[y/N] n\nCodex wake stays off. To be asked again: board init --mcp codex\n" in text


@pytest.mark.parametrize("place", ["file", "folder", "target"])
def test_a_program_that_others_can_change_is_refused_with_the_reason(codex, place):
    program = codex.program("bin/codex" if place == "file" else "open/codex", mode=0o777 if place == "file" else 0o755)
    if place != "file":
        program.parent.chmod(0o777)
    if place == "target":
        program = codex.bin / "codex"
        program.symlink_to(codex.base / "open/codex")
    path = f"{codex.base}/open:{codex.env['PATH']}" if place == "folder" else codex.env["PATH"]
    _, text = codex.run(PATH=path)
    assert f"Codex found at {program}\nThe board does not use it: other users of this computer can change it or its folder.\n" in text
    assert "[y/N]" not in text and not codex.path_file.exists()


def test_a_program_in_this_project_is_refused(codex):
    folder = codex.project / "node_modules/.bin"
    folder.mkdir(parents=True)
    program = folder / "codex"
    program.symlink_to(codex.program("real/codex"))
    _, text = codex.run(PATH=f"{folder}:{codex.env['PATH']}")
    assert f"Codex found at {program}\nThe board does not use it: it lies in this project, where agents can change it.\n" in text
    outside = codex.bin / "codex"
    outside.symlink_to(codex.project / "tool")
    codex.program("me/projects/shop/tool")
    _, text = codex.run()
    assert f"Codex found at {outside}\nThe board does not use it: it lies in this project" in text and "[y/N]" not in text


def test_a_short_entry_on_path_is_refused(codex):
    (codex.project / "codex").write_text("#!/bin/sh\n")
    (codex.project / "codex").chmod(0o755)
    _, text = codex.run(PATH=f".:{codex.env['PATH']}")
    assert "The board does not use it: PATH names it without its full path" in text and "[y/N]" not in text


def test_control_characters_never_reach_the_terminal(codex):
    program = codex.program("a\x1b[2Jb/codex")
    _, text = codex.run(PATH=f"{program.parent}:{codex.env['PATH']}")
    assert "\x1b" not in text and "its path holds characters that cannot be shown" in text and "[y/N]" not in text


# What is saved already.


def test_a_saved_program_that_is_gone_is_not_called_set(codex):
    codex.codex_path(codex.base / "gone/codex")
    program = codex.program()
    _, text = codex.run(answers="y")
    assert f"{OFF}The program named in codex-path is missing" in text and "path already set" not in text and offer(program) in text
    assert codex.path_file.read_text() == f"{program}\n"
    assert "Codex wake: path already set." in codex.run()[1]


def test_a_saved_program_that_is_too_old_is_named_and_not_offered_again(codex):
    codex.codex_path(codex.program(text=TOO_OLD))
    _, text = codex.run()
    assert f"{OFF}Codex is too old for wake: it needs Codex CLI 0.171.0 or later. Update Codex, then run board down and board up.\n" in text
    assert "[y/N]" not in text and "Codex found at" not in text


def test_a_saved_program_in_this_project_is_not_called_set(codex):
    codex.codex_path(codex.program("me/projects/shop/tools/codex"))
    _, text = codex.run()
    assert f"{OFF}The saved Codex program lies in this project, where agents can change it.\n" in text and "path already set" not in text


def test_a_path_file_that_is_a_link_is_named_before_any_question(codex):
    program = codex.program()
    other = codex.base / "elsewhere"
    other.write_text(f"{program}\n")
    codex.path_file.parent.mkdir(parents=True, exist_ok=True)
    codex.path_file.symlink_to(other)
    _, text = codex.run()
    assert "The file codex-path in the board's folder is a link, so the board does not use it. Remove it, then run board init again.\n" in text
    assert "[y/N]" not in text and codex.path_file.is_symlink() and other.read_text() == f"{program}\n"


def test_everything_is_not_set_up_while_wake_is_off(codex):
    codex.program()
    codex.skill("codex")
    codex.commit_gate()
    with codex.board():
        codex.paste("Next: board init --channel shop --branch shop-work --create-branch")
        text = codex.run(answers="n")[1]
        assert "Everything is set up." not in text
        assert "Restart the board when no agent is in the middle of work: board down, then board up." in codex.run("--mcp", "codex", answers="y")[1]
        assert codex.run()[1].startswith("Everything is set up.\n")
    next_step(text)
