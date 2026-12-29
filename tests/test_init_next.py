"""The last line of `board init`. A next step that is a command is pasted into a shell here and has to work."""

from argparse import Namespace
from contextlib import closing
import json
import os
import socket
from time import monotonic

import pytest

from agent_board import install_next
from agent_board.install_look import BoardLook
from agent_board.paths import Paths
from agent_board.store_repo import owner_attach
from helpers_init import COMMIT, GATE, ON, computer, next_step  # noqa: F401

ATTACH = "board init --channel shop --branch shop-work --create-branch"


def lead(store, name, channel):
    store.join(name, name.split("-")[0], channels=[channel])
    store.coordinator_take(name, channel)


def test_the_commit_names_only_files_that_are_there_and_works_from_any_folder(computer):
    inner = computer.project / "src/deep"
    inner.mkdir(parents=True)
    _, text = computer.run("--no-ci", project=inner)
    assert "agent-board-gate.yml" not in text and "../../.board/gate.conf" in next_step(text)
    assert next_step(text).endswith(" && board init --no-ci")
    assert next_step(computer.paste(text, project=inner)) == "board up && board init --no-ci"
    assert set(computer.git("ls-files").splitlines()) == set(GATE[:2])


@pytest.mark.parametrize("folder, channel", [("My Shop! 2", "my-shop-2"), ("...", "project")])
def test_after_the_commit_the_attach_works_as_it_stands(computer, folder, channel):
    project = computer.folder(folder)
    computer.app("claude", tools="on")
    with computer.board() as store:
        text = computer.paste(computer.run("--no-ci", project=project)[1], project=project)
        assert next_step(text) == f"board init --no-ci --channel {channel} --branch {channel}-work --create-branch"
        shown = computer.paste(text, project=project)
        assert f"to channel {channel} on branch {channel}-work.\nLead seat open." in shown
        lead(store, "claude-lead", channel)
        assert next_step(computer.run(project=project)[1]) == "board open"
        assert not (project / GATE[2]).exists()


def test_a_name_that_another_project_has_is_not_proposed(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    twin = computer.home / "work/shop"
    twin.parent.mkdir()
    computer.git("clone", "-q", str(computer.project), str(twin))
    with computer.board():
        text = computer.run()[1]
        assert next_step(text) == ATTACH
        computer.paste(text)
        text = computer.run(project=twin)[1]
        assert next_step(text) == ATTACH.replace("shop", "shop-2")
        computer.paste(text, project=twin)


def test_an_attached_project_without_a_lead_asks_for_one(computer):
    computer.app("codex", tools="on")
    computer.skill("codex")
    computer.commit_gate()
    with computer.board():
        computer.paste(f"Next: {ATTACH}")
        text = computer.run()[1]
    folder = "~/projects/shop"
    assert "Lead seat open." in text
    assert next_step(text) == f"open Codex in {folder} and paste: Use the Agent Board skill in {folder}. Join channel shop as lead."


def test_one_lead_is_enough_and_an_old_open_seat_stays_visible(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board() as store:
        for channel in ("a-old", "shop"):
            computer.paste(f"Next: {ATTACH.replace('shop', channel)}")
        lead(store, "claude-lead", "shop")
        text = computer.run()[1]
    assert text == (
        "Everything is set up.\n\n"
        "Already attached ~/projects/shop to channel shop on branch shop-work.\nLead: claude-lead.\n"
        "Already attached ~/projects/shop to channel a-old on branch a-old-work.\nLead seat open.\n\nNext: board open\n"
    )


def test_a_gate_file_that_was_changed_afterwards_comes_first(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board() as store:
        computer.paste(f"Next: {ATTACH}")
        lead(store, "claude-lead", "shop")
        with (computer.project / GATE[0]).open("a") as gate:
            gate.write("# mine\n")
        text = computer.run()[1]
        assert "Everything is set up." not in text and next_step(text).startswith(f"git add -f {GATE[0]} && ")
        assert "Everything is set up.\n" in computer.paste(text)


def test_an_app_that_stays_off_does_not_hide_where_the_project_is_attached(computer):
    computer.app("claude", tools="on")
    computer.app("codex")
    computer.commit_gate()
    with computer.board() as store:
        for channel in ("a-old", "shop"):
            computer.paste(f"Next: {ATTACH.replace('shop', channel)}")
        lead(store, "claude-lead", "shop")
        computer.run(answers="n")
        text = computer.run()[1]
    assert text == (
        "Claude Code: skill on, board tools on.\n\nCodex: skill on, board tools off.\n"
        "Board tools for Codex stay off. Run board init --mcp codex when you want them.\n\n"
        "Already attached ~/projects/shop to channel shop on branch shop-work.\nLead: claude-lead.\n"
        "Already attached ~/projects/shop to channel a-old on branch a-old-work.\nLead seat open.\n\nNext: board open\n"
    )


def test_settings_of_the_project_that_hide_the_tools_are_not_all_set_up(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board() as store:
        computer.paste(f"Next: {ATTACH}")
        lead(store, "claude-lead", "shop")
        assert "Everything is set up." in computer.run()[1]
        (computer.project / ".mcp.json").write_text('{"mcpServers": {"agent-board": {"command": "board", "args": ["mcp"]}}}')
        text = computer.run()[1]
        assert "Everything is set up." in text and "shadow" not in text
        (computer.project / ".mcp.json").write_text('{"mcpServers": {"agent-board": {"command": "other"}}}')
        text = computer.run()[1]
    assert "Everything is set up." not in text and "would shadow the user entry.\n" in text and next_step(text) == "board open"


def test_the_options_of_the_project_stay(computer):
    """A project without the check keeps it so, and a refusal alone never leaves the check out."""
    computer.app("claude", tools="on")
    with computer.board():
        text = computer.run("--no-ci")[1]
        assert next_step(text).endswith("&& board init --no-ci")
        text = computer.run()[1]
        assert "Created" not in text and not (computer.project / GATE[2]).exists()
        computer.paste(computer.paste(text))
        blog = computer.folder("blog")
        code, text = computer.run("--channel", "shop", "--branch", "q", "--create-branch", project=blog)
        assert code == 3 and next_step(text) == "board init"
        for _ in range(3):
            text = computer.paste(text, project=blog)
            if next_step(text).startswith("open "):
                break
        assert "Join channel blog as lead." in text and (blog / GATE[2]).exists()


def test_a_board_from_before_the_upgrade(computer, monkeypatch):
    from agent_board import store_repo

    attach = store_repo.owner_attach
    monkeypatch.setattr(store_repo, "owner_attach", lambda store, values: attach(store, {"channel": "", **values}))
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board():
        text = computer.run(TEST_BUILD="0" * 16)[1]
    assert "\nThe running board is older than this program, so it cannot tell whether the project is attached. " \
        "Restart it when no agent is in the middle of work.\n" in text
    assert next_step(text) == "board down && board up && board init"
    assert "board upgrade" not in text and "differ" not in text and text.count("board down") == 1


def test_an_older_board_that_still_answers_is_only_named(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board() as store:
        computer.paste(f"Next: {ATTACH}")
        lead(store, "claude-lead", "shop")
        text = computer.run(TEST_BUILD="0" * 16)[1]
        opened = computer.run(command="open", TEST_BUILD="0" * 16)[1]
    assert text.endswith("\nThe running board is another version than this program.\n\nNext: board open\n")
    assert "board upgrade" not in text and "board down" not in text and "differ" not in text
    assert "Run board upgrade. Restart in the owner terminal with `board down && board up`." in opened


def test_a_board_that_hangs_costs_a_few_seconds_once(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    with computer.board():
        pass
    with closing(socket.socket(socket.AF_UNIX)) as silent:
        Paths().socket.unlink(missing_ok=True)
        silent.bind(str(Paths().socket))
        silent.listen(16)
        started = monotonic()
        text = computer.run()[1]
        assert monotonic() - started < 9 and next_step(text) == "board status"
        assert "\nThe board does not answer, so this cannot tell whether the project is attached.\n" in text
        started = monotonic()
        code, text = computer.run(*ATTACH.split()[2:])
        assert monotonic() - started < 9 and code == 3 and next_step(text) == "board status"


def test_a_look_creates_nothing(computer):
    computer.app("claude", "codex")
    fresh = computer.base / "fresh"
    text = computer.run("--dry-run", BOARD_HOME=str(fresh))[1]
    assert "Nothing was asked or changed." in text and not fresh.exists()


def test_only_an_app_with_the_skill_is_invited(computer):
    (computer.base / "Applications/Claude.app").mkdir()
    computer.app("codex", tools="on")
    computer.commit_gate()
    with computer.board():
        text = computer.paste(f"Next: {ATTACH}")
    folder = "~/projects/shop"
    line = f"Use the Agent Board skill in {folder}. Join channel shop as lead."
    assert "Claude Code" not in text and text.count("Join channel") == 2 and next_step(text) == f"open Codex in {folder} and paste: {line}"


def test_without_an_app_that_has_the_skill_the_app_comes_first(computer):
    computer.commit_gate()
    with computer.board():
        text = computer.run()[1]
        assert next_step(text) == "install Claude Code, Codex, Grok Build or OpenCode, open it once, then run board init"
        (computer.base / "Applications/Claude.app").mkdir()
        assert next_step(computer.run()[1]) == "open Claude Code once, then run board init"
        text = computer.paste(f"Next: {ATTACH}")
        assert "Join channel" not in text and next_step(text) == "open Claude Code once, then run board init"
        computer.app("claude", tools="on")
        assert "Join channel shop as lead." in next_step(computer.run()[1])


def test_grok_build_alone_needs_its_folder_first(computer):
    (computer.home / ".grok").mkdir()
    computer.commit_gate()
    with computer.board():
        text = computer.run(answers="n")[1]
        assert next_step(text) == "board init --mcp grok"
        assert next_step(computer.paste(text)) == ATTACH


def test_a_checkout_links_its_skill_first(computer):
    checkout = computer.base / "checkout-skill"
    checkout.symlink_to(computer.env["TEST_SKILL"], target_is_directory=True)
    computer.env["TEST_SKILL"] = str(checkout)
    computer.app("claude", tools="on")
    with computer.board():
        text = computer.run("--no-ci")[1]
        assert "skill off" in text and next_step(text) == "board init --no-ci --dev"
        text = computer.paste(text)
        assert "Claude Code: skill on" in text and next_step(text).endswith(" && board init --no-ci --dev")
        text = computer.paste(text)
        assert "Join channel shop as lead." in computer.paste(text)
        assert "Join channel shop as lead." in next_step(computer.run()[1])


def test_names_for_the_channel_run_out(monkeypatch, tmp_path):
    asked = []

    class Board:
        def is_free(self, _root, channel):
            asked.append(channel)
            return len(asked) > free

    args = Namespace(no_ci=False, dev=False)
    root = tmp_path / "shop"
    for free, names in ((8, 9), (9, 10), (99, 10)):
        asked.clear()
        step = install_next.attach_command(args, Board(), root)
        assert len(asked) == names and "shop-9" in asked
        if free == 99:
            assert step == ("choose a channel name that no other project has, for example the name of your team, and use it in both places: "
                            "board init --channel NAME --branch NAME-work --create-branch")
        else:
            assert step == f"board init --channel {asked[-1]} --branch {asked[-1]}-work --create-branch"
    assert asked[-1].startswith("shop-") and len(set(asked)) == 10


def test_a_long_list_never_hides_the_lead(computer):
    computer.app("claude", tools="on")
    computer.commit_gate()
    computer.git("branch", "work")
    with computer.board() as store:
        for number in range(10, 22):
            owner_attach(store, {"channel": f"c{number}", "repo": str(computer.project), "branch": "work"})
        lead(store, "claude-lead", "c21")
        text = computer.run()[1]
    assert text.count("Already attached") == 10 and "Lead: claude-lead.\n" in text and "\nand 2 more channels\n" in text
    assert next_step(text) == "board open"


def test_the_question_about_channels_changes_nothing_and_knows_only_this_project(computer, monkeypatch):
    computer.commit_gate()
    blog = computer.folder("blog")
    with computer.board() as store:
        computer.paste(f"Next: {ATTACH}")
        before = list(store._db.iterdump())
        monkeypatch.setattr("agent_board.cli_lifecycle.owner_terminal", lambda: True)
        assert [item.channel for item in BoardLook(Paths()).attached(computer.project).items] == ["shop"]
        assert BoardLook(Paths()).attached(blog).items == ()
        assert list(store._db.iterdump()) == before


def test_an_agent_is_never_told_that_the_project_is_attached(computer):
    computer.commit_gate()
    with computer.board():
        code, text = computer.run(CLAUDECODE="1")
    assert (code, text) == (0, (
        "No app found. Agent Board works with Claude Code, Codex, Grok Build and OpenCode.\n\n"
        "Only your own terminal can tell whether the project is attached.\n\nNext: run this in your own terminal: board init\n"
    ))
    text = computer.run("--no-ci", CLAUDECODE="1")[1]
    assert "The board is not running" in text and next_step(text) == "run this in your own terminal: board up && board init --no-ci"


def test_the_seat_of_a_lead_is_not_offered_again(computer):
    computer.app("claude", "codex")
    computer.commit_gate()
    with computer.board() as store:
        computer.paste(f"Next: {ATTACH}")
        lead(store, "grok-lead", "shop")
        text = computer.run("--channel", "shop")[1]
    assert text.startswith("Already attached ~/projects/shop to channel shop on branch shop-work.\nLead: grok-lead.\n")
    assert text.count("Join channel shop as builder.") == 2 and "as lead" not in text and next_step(text) == "board open"


# Refusals.


def test_a_link_that_leads_elsewhere(computer):
    computer.app("claude")
    link = computer.home / ".claude/skills/agent-board"
    link.parent.mkdir()
    link.symlink_to(computer.base)
    code, text = computer.run("--no-ci")
    assert (code, text) == (3, (
        "Conflict ~/.claude/skills/agent-board. Symlink points elsewhere. To replace it, rerun board init --force.\n"
        "Nothing was changed.\n\nNext: board init --force --no-ci --dry-run\n"
    ))
    preview = computer.paste(text)
    assert f"~/.claude/skills/agent-board: Previous target: {computer.base}." in preview and link.readlink() == computer.base
    assert next_step(preview) == "board init --force --no-ci"


@pytest.mark.parametrize("names, words", [
    (["SKILL.md", "b", "c", "d", "e"], "A folder of your own lies there. It holds SKILL.md, b, c and 2 more."),
    ([], "An empty folder of your own lies there."), (None, "A file of your own lies there."),
])
def test_a_skill_of_their_own_is_named_and_moved_aside(computer, names, words):
    (computer.home / ".claude/skills").mkdir(parents=True)
    own, old = computer.home / ".claude/skills/agent-board", computer.home / "agent-board-skill-old"
    old.write_text("another")
    if names is None:
        own.write_text("mine")
    else:
        own.mkdir()
        for name in names:
            (own / name).write_text("mine")
    (computer.home / ".claude.json").write_text(ON["claude"])
    code, text = computer.run()
    kind = "File" if names is None else "Directory"
    assert (code, text) == (3, (
        f"Conflict ~/.claude/skills/agent-board. {kind} already exists. Move it aside and rerun board init.\n{words}\n"
        "It is yours and is kept: the step below moves it, unchanged, to ~/agent-board-skill-old-2.\n"
        f"Nothing was changed.\n\nNext: mv {own} {old}-2 && board init\n"
    ))
    assert "Claude Code: skill on, board tools on." in computer.paste(text)
    kept = old.with_name(f"{old.name}-2")
    assert old.read_text() == "another"
    assert kept.read_text() == "mine" if names is None else sorted(item.name for item in kept.iterdir()) == names


def test_a_skill_in_a_dotfiles_checkout(computer):
    computer.app("claude")
    own = computer.home / ".claude/skills/agent-board"
    own.parent.mkdir()
    own.write_text("mine")
    computer.git("init", "-q", str(computer.home / ".claude"))
    computer.git("add", "skills/agent-board", project=computer.home / ".claude")
    code, text = computer.run()
    assert code == 3 and "Git tracks this destination." in text
    assert next_step(text) == "take ~/.claude/skills/agent-board out of the Git checkout that tracks it, then run board init"


@pytest.mark.parametrize("args, reason, step", [
    (("--branch", "main"), "protected_branch", ATTACH), (("--branch", "a..b"), "invalid_branch", ATTACH), ((), "branch_required", ATTACH),
    (("--branch", "other"), "branch_missing", "board init --channel shop --branch other --create-branch"),
])
def test_a_refused_branch_leads_to_one_that_works(computer, args, reason, step):
    computer.commit_gate()
    with computer.board():
        code, text = computer.run("--channel", "shop", *args)
        assert code == 3 and text.startswith(f"Attach refused ({reason}).")
        assert next_step(text) == step
        assert computer.paste(text).startswith("Attached ~/projects/shop to channel shop")


def test_a_channel_that_has_another_branch_or_another_project(computer):
    computer.commit_gate()
    blog = computer.folder("blog")
    computer.commit_gate(project=blog)
    with computer.board():
        computer.paste(f"Next: {ATTACH}")
        code, text = computer.run("--channel", "shop", "--branch", "other", "--create-branch")
        assert code == 3 and "(branch_mismatch)" in text and next_step(text) == "board init --channel shop"
        assert "Already attached" in computer.paste(text)
        code, text = computer.run("--channel", "shop", "--branch", "blog-work", "--create-branch", project=blog)
        assert code == 3 and "(channel_bound_elsewhere)" in text and next_step(text) == ATTACH.replace("shop", "blog")
        computer.paste(text, project=blog)


def test_attaching_before_the_gate_is_committed(computer):
    attach = ATTACH.split()[2:]
    with computer.board():
        code, text = computer.run(*attach)
        assert code == 3 and "(gate_files_uncommitted)" in text and next_step(text) == "board init"
        assert not (computer.project / ".board").exists()
        assert next_step(computer.paste(text)) == next_step(COMMIT)
        code, text = computer.run(*attach)
        assert code == 3 and next_step(text) == f"{next_step(COMMIT).removesuffix('board init')}{ATTACH}"
        assert "Attached ~/projects/shop to channel shop" in computer.paste(text)


@pytest.mark.parametrize("others", [0, 11])
def test_ctrl_c_right_after_the_board_attached_the_project(computer, others):
    computer.commit_gate()
    computer.git("branch", "work")
    with computer.board() as store:
        for number in range(10, 10 + others):
            owner_attach(store, {"channel": f"c{number}", "repo": str(computer.project), "branch": "work"})
        code, text = computer.run(*ATTACH.split()[2:], TEST_INTERRUPT="attached:")
        assert (code, text) == (130, f"Stopped. Changed until then: the project is attached to its channel.\n\nNext: {ATTACH}\n")
        assert "Already attached" in computer.paste(text)


def test_a_folder_name_cannot_steer_the_terminal(computer):
    project = computer.folder("a\x1b[2Jb\nNext: rm -rf x")
    computer.app("claude", tools="on")
    computer.commit_gate(project=project)
    with computer.board():
        for args in ((), ("--channel", "shop", "--branch", "shop-work", "--create-branch")):
            code, text = computer.run(*args, project=project)
            assert code == 0 and "\x1b" not in text, text
            next_step(text)


def test_attaching_while_the_board_is_stopped(computer):
    code, text = computer.run(*ATTACH.split()[2:])
    assert code == 3 and "(unreachable)" in text and next_step(text) == f"board up && {ATTACH}"
    text = computer.run("--no-ci", "--mcp", "codex", *ATTACH.split()[2:])[1]
    assert next_step(text) == f"board up && board init --no-ci --mcp codex {ATTACH.removeprefix('board init ')}"


def test_attaching_from_an_agent(computer):
    code, text = computer.run(*ATTACH.split()[2:], CODEX_THREAD_ID="x")
    assert code == 3 and text.startswith("owner_terminal_only") and next_step(text) == f"run this in your own terminal: {ATTACH}"


@pytest.mark.parametrize("place, name", [
    ("projects/shop/.board", "~/projects/shop/.board"), (".codex/skills", "~/.codex/skills"), (".claude", "~/.claude"), (".cursor", "~/.cursor"),
])
def test_a_folder_that_cannot_be_used_is_named(computer, place, name):
    path = computer.home / place
    path.parent.mkdir(exist_ok=True)
    if place == ".cursor":
        path.write_text("a file")
        (computer.base / "Applications/Cursor.app").mkdir()
    else:
        path.symlink_to(computer.base)
    code, text = computer.run()
    assert code == 3 and text.startswith("unsafe_install_path")
    assert next_step(text) == f"put a real folder in the place of {name}, then run board init"


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
def test_a_project_that_cannot_be_written_has_a_next_step(computer):
    computer.project.chmod(0o500)
    try:
        code, text = computer.run()
    finally:
        computer.project.chmod(0o700)
    assert code == 3 and next_step(text) == "make sure that you can write in this project and in your home folder, then run board init"


def test_errors_also_end_with_a_next_step(computer):
    code, text = computer.run(project=computer.base)
    assert code == 3 and text.startswith("not_git_root") and "Git checkout" in next_step(text)
    code, text = computer.run("--branch", "shop-work")
    assert code == 3 and text.startswith("invalid_input") and next_step(text) == "board init --channel shop --branch shop-work"
    code, text = computer.run("--json", project=computer.base)
    assert code == 3 and json.loads(text)["error"] == "not_git_root"
