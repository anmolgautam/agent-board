"""Whether an entry in an app's settings is this board's own. What the program itself would do is the measure."""

from collections import UserDict
import json
import os
from pathlib import Path
import sys

import pytest

from agent_board import cli
from agent_board.install_mcp import HOSTS, configure
from agent_board.paths import Paths

NOT_TOOLS = "It starts board, but not the board tools."
OTHER_BOARD = "It uses the board of another folder."
OTHER_PATH = "Its PATH does not lead to this board."
# The variables that decide which board the program reaches. Paths reads them, and nothing else.
PLACES = {"HOME", "BOARD_HOME", "BOARD_STATE"}

SERVES = [
    ["mcp"], ["mcp", "--json"], ["--json", "mcp"], ["--as", "builder@abc", "mcp"], ["--as=builder@abc", "mcp"],
    *(["mcp", "--host", host] for host in HOSTS), *(["mcp", f"--host={host}"] for host in HOSTS),
    ["mcp", "--hos", "codex"], ["mcp", "--ho=codex"], ["mcp", "--host", "opencode", "--host=codex"], ["--json", "mcp", "--host=codex", "--json"],
]
DOES_NOT_SERVE = [
    [], ["--help"], ["--version"], ["mcp", "--help"], ["mcp", "-h"], ["--help", "mcp"], ["--version", "mcp"], ["mcp", "--host", "codex", "--help"],
    ["mcp", "--host"], ["mcp", "--host="], ["mcp", "--h=codex"], ["mcp", "--host", "vim"], ["mcp", "--host=vim"], ["mcp", "--host=CODEX"], ["mcp", "--host codex"],
    ["mcp", "-host", "codex"], ["mcp", "--port", "1"], ["mcp", "extra"], ["mcp", "mcp"], ["mcp", "--", "extra"], ["mcp "], [""], ["MCP"],
    ["--as", "mcp"], ["wake", "channel"], ["status"], ["init"],
]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A home with this board in folders of its own, and one program ``board`` on PATH."""
    home = tmp_path / "home"
    for folder in (home, tmp_path / "bin", tmp_path / "other"):
        folder.mkdir()
        if folder != home:
            (folder / "board").write_text("#!/bin/sh\n")
            (folder / "board").chmod(0o755)
    (tmp_path / "link").symlink_to(tmp_path)
    values = {"HOME": home, "BOARD_HOME": tmp_path / "data", "BOARD_STATE": tmp_path / "state", "PATH": tmp_path / "bin"}
    for name, value in values.items():
        monkeypatch.setenv(name, str(value))
    return tmp_path


def _claude(world, entry, project=None):
    (world / "home/.claude.json").write_text(json.dumps({"mcpServers": {"agent-board": entry}}))
    change, = configure(("claude",), home=world / "home", record=Paths().home / "mcp-entries.json", project=project, dry_run=True)
    return change


def _board(**fields):
    return {"command": "board", "args": ["mcp"], **fields}


def _served(monkeypatch, args):
    """Whether the program starts the tools with these words."""
    started = []
    monkeypatch.setattr(cli, "_serve_mcp", lambda *_, **__: started.append(True) or 0)
    monkeypatch.setattr(cli, "_execute", lambda *_: 0)
    monkeypatch.setattr(sys, "argv", ["board", *args])
    try:
        cli.main()
    except SystemExit:
        pass
    return bool(started)


@pytest.mark.parametrize("args", SERVES, ids=" ".join)
def test_every_spelling_that_starts_the_tools_counts(world, monkeypatch, capfd, args):
    assert _claude(world, _board(args=args)).state == "on"
    assert capfd.readouterr() == ("", "")
    assert _served(monkeypatch, args)


@pytest.mark.parametrize("args", DOES_NOT_SERVE, ids=lambda args: " ".join(args) or "nothing")
def test_words_that_do_not_start_the_tools_do_not_count(world, monkeypatch, capfd, args):
    change = _claude(world, _board(args=args))
    assert (change.state, change.foreign) == ("foreign", NOT_TOOLS)
    assert capfd.readouterr() == ("", "")
    if args != ["init"]:
        assert not _served(monkeypatch, args)


@pytest.mark.parametrize("args", [["mcp", "--"], ["--", "mcp"], ["mcp", "--", "--host", "codex"]], ids=" ".join)
def test_a_double_dash_means_what_this_python_makes_of_it(world, monkeypatch, args):
    assert (_claude(world, _board(args=args)).state == "on") == _served(monkeypatch, args)


@pytest.mark.parametrize("args", [None, "mcp", {"mcp": 1}, 7, ["mcp", 7], ["mcp", None], [["mcp"]], ["--as", "a\0", "mcp"]], ids=repr)
def test_arguments_that_no_app_can_start_do_not_count(world, args):
    assert _claude(world, _board(args=args)).foreign == NOT_TOOLS


# "T" stands for the folder of the test.
SAME = [
    {}, {"LANG": "C"}, {"BOARD_AS": "builder@abc"}, {"BOARD_HOME": "T/data"}, {"BOARD_STATE": "T/state"}, {"HOME": "T/home"}, {"HOME": "T/other"},
    {"BOARD_HOME": "T/data", "BOARD_STATE": "T/state", "HOME": "T/other"}, {"BOARD_HOME": "T/data/", "BOARD_STATE": "T/link/state"},
    {"BOARD_HOME": "T/other/../data"},
]
OTHER = [
    {"BOARD_HOME": "T/elsewhere"}, {"BOARD_STATE": "T/elsewhere"}, {"BOARD_HOME": "T/data", "BOARD_STATE": "T/elsewhere"},
    {"BOARD_HOME": "T/elsewhere", "BOARD_STATE": "T/state"}, {"BOARD_HOME": ""}, {"BOARD_STATE": ""}, {"BOARD_HOME": "data"}, {"BOARD_STATE": "state"},
    {"BOARD_HOME": "~/data"}, {"BOARD_HOME": "T/data\0"}, {"BOARD_STATE": "T/state\0"}, {"BOARD_STATE": "T/\udcff"},
]


@pytest.mark.parametrize("env, same", [*((env, True) for env in SAME), *((env, False) for env in OTHER)], ids=repr)
def test_the_board_that_the_variables_lead_to_decides(world, monkeypatch, env, same):
    env = {name: value.replace("T/", f"{world}/") for name, value in env.items()}
    monkeypatch.chdir(world)
    before = Paths()
    change = _claude(world, _board(env=env))
    assert (change.state, change.foreign) == (("on", "") if same else ("foreign", OTHER_BOARD))
    assert "elsewhere" not in f"{change.note} {change.foreign}"
    if not any("\0" in value or not value.startswith("/") for value in env.values()):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        there = Paths()
        assert same == all(os.path.realpath(getattr(there, name)) == os.path.realpath(getattr(before, name)) for name in ("home", "state", "socket"))


@pytest.mark.parametrize("env, same", [
    ({"HOME": "T/other"}, False), ({"HOME": ""}, False), ({"HOME": "T/link/home"}, True), ({"BOARD_STATE": "T/home/.local/state/agent-board"}, True),
    ({"HOME": "T/other", "BOARD_HOME": "T/home/.agent-board"}, False),
    ({"HOME": "T/other", "BOARD_HOME": "T/home/.agent-board", "BOARD_STATE": "T/home/.local/state/agent-board"}, True),
], ids=repr)
def test_the_home_folder_decides_where_the_board_has_no_folders_of_its_own(world, monkeypatch, env, same):
    monkeypatch.delenv("BOARD_HOME")
    monkeypatch.delenv("BOARD_STATE")
    env = {name: value.replace("T/", f"{world}/") for name, value in env.items()}
    assert _claude(world, _board(env=env)).state == ("on" if same else "foreign")


@pytest.mark.parametrize("name", sorted(PLACES - {"HOME"}))
@pytest.mark.parametrize("value", [None, 7, ["x"], {"x": 1}], ids=repr)
def test_a_place_that_is_no_text_is_another_board(world, name, value):
    assert _claude(world, _board(env={name: value})).foreign == OTHER_BOARD


@pytest.mark.parametrize("path, words", [
    ("T/bin", ""), ("T/link/bin:T/other", ""),
    ("T/other:T/bin", OTHER_PATH), ("T/home", OTHER_PATH), ("", OTHER_PATH), (7, OTHER_PATH),
])
def test_a_path_in_the_entry_must_lead_to_this_program(world, path, words):
    path = path.replace("T/", f"{world}/") if isinstance(path, str) else path
    assert _claude(world, _board(env={"PATH": path})).foreign == words
    assert _claude(world, {**_board(env={"PATH": path}), "command": str(world / "bin/board")}).foreign == ""


class _Seen(UserDict):
    """An environment that remembers the names that were asked for."""

    def __init__(self, values):
        self.names = set()
        super().__init__(values)

    def __getitem__(self, name):
        self.names.add(name)
        return super().__getitem__(name)

    def __contains__(self, name):
        self.names.add(name)
        return super().__contains__(name)


def test_a_new_variable_that_moves_the_board_must_be_added_to_these_tests(world, monkeypatch):
    # A new name here needs its rows in SAME and OTHER, and a word in the guide.
    process, entry = _Seen(os.environ), _Seen(os.environ)
    monkeypatch.setattr(os, "environ", process)
    Paths()
    assert process.names == PLACES
    process.names.clear()
    Paths(entry)
    assert entry.names == PLACES and process.names == set()


@pytest.mark.parametrize("home", [None, "", "/", "/x/", "/x//y", "x"], ids=repr)
def test_a_given_environment_and_the_one_of_the_process_lead_to_the_same_places(world, monkeypatch, home):
    for name in PLACES:
        monkeypatch.delenv(name)
    if home is not None:
        monkeypatch.setenv("HOME", home)
    given = dict(os.environ)
    there = Paths()
    monkeypatch.setenv("HOME", "/somewhere-else")
    if home is not None:
        assert vars(Paths(given)) == vars(there)
        assert there.home == Path(home or "/") / ".agent-board"


def test_every_place_of_the_board_is_compared(world):
    for name in vars(Paths()):
        there = Paths()
        assert there.same_places(Paths())
        setattr(there, name, Path("/elsewhere"))
        assert not there.same_places(Paths()) and not Paths().same_places(there)


# Entries of the project itself.


@pytest.mark.parametrize("app, folder, file", [("claude", "", ".mcp.json"), ("codex", ".codex", ".codex/config.toml"), ("grok", ".cursor", ".cursor/mcp.json")])
@pytest.mark.parametrize("args, state, hides", [
    ('["mcp"]', "state", False), ('["mcp", "--host=codex"]', "state", False), ('["mcp", "x"]', "state", True), ('["mcp"]', "elsewhere", True),
])
def test_a_correct_entry_of_the_project_hides_nothing(world, app, folder, file, args, state, hides):
    project = world / "project"
    for root in (project, world / "home"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    env = f'"BOARD_STATE"SEP"{world / state}"'
    (project / file).write_text(
        f'[mcp_servers.agent-board]\ncommand = "board"\nargs = {args}\nenv = {{{env.replace("SEP", " = ")}}}\n' if app == "codex"
        else f'{{"mcpServers": {{"agent-board": {{"command": "board", "args": {args}, "env": {{{env.replace("SEP", ": ")}}}}}}}}}'
    )
    change, = configure((app,), home=world / "home", record=Paths().home / "mcp-entries.json", project=project, dry_run=True)
    assert bool(change.hidden) == hides and ("shadow" in change.note) == hides
    assert str(world) not in " ".join(change.hidden)


def test_only_wrong_entries_of_the_projects_in_the_claude_settings_are_counted(world):
    def project(entry):
        return {"mcpServers": {"agent-board": entry}}

    entries = {"/a": project(_board()), "/b": project(_board(args=["x"])), "/c": project(_board(disabled=True)), "/d": {"mcpServers": {"x": {}}}}
    settings = world / "home/.claude.json"
    settings.write_text(json.dumps({"projects": entries}))
    change, = configure(("claude",), home=world / "home", record=Paths().home / "mcp-entries.json", dry_run=True)
    assert change.hidden == ("2 per-project entry named agent-board in the Claude config would shadow the user entry",)
    settings.write_text(json.dumps({"projects": {"/a": entries["/a"]}}))
    change, = configure(("claude",), home=world / "home", record=Paths().home / "mcp-entries.json", dry_run=True)
    assert change.hidden == ()
