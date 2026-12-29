"""``board init --mcp`` writes where a tool's config-folder variable points, and accepts ``cursor``.

Every test uses a temporary home and temporary variable values.
"""

import json
from pathlib import Path
import tomllib
from typing import cast

import pytest

from agent_board import cli, cli_parser, install, release
from agent_board.paths import Paths
from conftest import init_git

ENTRY = {"type": "stdio", "command": "board", "args": ["mcp"]}
TOML_ENTRY = {"command": "board", "args": ["mcp"]}
VARIABLES = {
    "claude": ("CLAUDE_CONFIG_DIR", ".claude.json", ".claude.json"),
    "codex": ("CODEX_HOME", "config.toml", ".codex/config.toml"),
}


class _Output:
    def __init__(self) -> None:
        self.payload: dict[str, object] = {}
        self.text = ""

    def show(self, result: dict[str, object], text: str) -> None:
        self.payload, self.text = result, text

    @property
    def mcp(self) -> list[dict[str, str]]:
        return cast("list[dict[str, str]]", self.payload["mcp"])


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".cursor").mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BOARD_HOME", str(tmp_path / "board-home"))
    monkeypatch.setenv("BOARD_STATE", str(tmp_path / "board-state"))
    for name, _, _ in VARIABLES.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    init_git(repo)
    monkeypatch.chdir(repo)
    skill = tmp_path / "package/skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Agent Board\n")
    (skill / "scripts/gate.sh").write_text("#!/bin/sh\n")
    monkeypatch.setattr(release, "packaged_skill", lambda: skill)
    monkeypatch.setattr(release, "which", lambda _name: None)
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "Applications")
    return home


def _init(*apps: str, dry_run: bool = False) -> _Output:
    args = cli_parser.parser().parse_args(
        ["init", "--no-attach", *(["--dry-run"] if dry_run else []), *(part for app in apps for part in ("--mcp", app))]
    )
    out = _Output()
    assert install.execute_cli(args, Paths(), out) == 0
    return out


def _entry(app: str, path: Path) -> object:
    text = path.read_text()
    if app == "codex":
        return tomllib.loads(text)["mcp_servers"]["agent-board"]
    return json.loads(text)["mcpServers"]["agent-board"]


def _files(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


@pytest.mark.parametrize("app", VARIABLES)
def test_unset_variable_writes_under_the_home_folder(home: Path, app: str) -> None:
    out = _init(app)
    path = home / VARIABLES[app][2]
    assert [row["action"] for row in out.mcp] == ["added"]
    assert out.mcp[0]["path"] == f"~/{VARIABLES[app][2]}"
    assert _entry(app, path) == (TOML_ENTRY if app == "codex" else ENTRY)


@pytest.mark.parametrize("app", VARIABLES)
def test_set_variable_writes_in_that_folder_and_names_the_file(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    variable, filename, default = VARIABLES[app]
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv(variable, str(moved))
    out = _init(app)
    assert [row["action"] for row in out.mcp] == ["added"]
    assert out.mcp[0]["path"] == str(moved / filename)
    assert str(moved / filename) in out.text
    assert _entry(app, moved / filename) == (TOML_ENTRY if app == "codex" else ENTRY)
    assert not (home / default).exists()


@pytest.mark.parametrize("app", VARIABLES)
def test_moved_folder_is_enough_without_the_default_folder(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    variable, filename, _ = VARIABLES[app]
    (home / ".codex").rmdir()
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv(variable, str(moved))
    assert [row["action"] for row in _init(app).mcp] == ["added"]
    assert (moved / filename).is_file()


def _invalid(kind: str, tmp_path: Path) -> tuple[str, str]:
    if kind == "empty":
        return "", "is set but empty"
    if kind == "relative":
        (tmp_path / "repo" / "relative").mkdir()
        return "relative", "is not an absolute path"
    if kind == "missing":
        return str(tmp_path / "absent"), "is not an existing folder"
    (tmp_path / "a-file").write_text("x")
    return str(tmp_path / "a-file"), "is not an existing folder"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("kind", ["empty", "relative", "missing", "file"])
@pytest.mark.parametrize("app", VARIABLES)
def test_invalid_variable_is_refused_and_nothing_is_written(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str, kind: str, dry_run: bool) -> None:
    variable = VARIABLES[app][0]
    value, reason = _invalid(kind, tmp_path)
    monkeypatch.setenv(variable, value)
    before = _files(tmp_path)
    out = _init(app, dry_run=dry_run)
    row = out.mcp[0]
    assert row["action"] == "skipped"
    assert f"{variable} {reason}" in row["note"] and "nothing was written" in row["note"]
    assert [name for name in _files(tmp_path) if name not in before and not name.startswith(("board-", "repo/"))] == []


def test_one_refused_app_does_not_stop_the_others(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", "")
    out = _init("claude", "codex")
    assert [row["action"] for row in out.mcp] == ["added", "skipped"]
    assert not (home / ".codex/config.toml").exists()


@pytest.mark.parametrize("app", VARIABLES)
def test_dry_run_with_a_set_variable_previews_that_file_and_writes_nothing(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    variable, filename, default = VARIABLES[app]
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv(variable, str(moved))
    out = _init(app, dry_run=True)
    assert [row["action"] for row in out.mcp] == ["would add"]
    assert out.mcp[0]["path"] == str(moved / filename)
    assert not (moved / filename).exists() and not (home / default).exists()


@pytest.mark.parametrize("app", VARIABLES)
def test_an_existing_entry_in_the_moved_folder_is_kept(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    variable, filename, _ = VARIABLES[app]
    moved = tmp_path / "moved"
    moved.mkdir()
    original = (
        '[mcp_servers.agent-board]\ncommand = "mine"\n'
        if app == "codex"
        else '{"mcpServers": {"agent-board": {"command": "mine"}}}'
    )
    (moved / filename).write_text(original)
    monkeypatch.setenv(variable, str(moved))
    assert [row["action"] for row in _init(app).mcp] == ["kept"]
    assert (moved / filename).read_text() == original


@pytest.mark.parametrize("app", VARIABLES)
def test_a_symlinked_config_outside_the_moved_folder_follows_the_usual_rule(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str) -> None:
    variable, filename, _ = VARIABLES[app]
    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / filename).symlink_to("/dev/null")
    monkeypatch.setenv(variable, str(moved))
    row = _init(app).mcp[0]
    assert row["action"] == "skipped" and "not a regular file" in row["note"]


@pytest.mark.parametrize("app", VARIABLES)
def test_uninstall_removes_the_recorded_file_after_the_variable_is_gone(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str,
) -> None:
    variable, filename, _ = VARIABLES[app]
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv(variable, str(moved))
    _init(app)
    assert (moved / filename).is_file()
    monkeypatch.delenv(variable)
    monkeypatch.setattr("sys.argv", ["board", "uninstall"])
    assert cli.main() == 0
    assert not (moved / filename).exists()


@pytest.mark.parametrize("app", VARIABLES)
def test_a_variable_naming_a_symlinked_folder_writes_in_the_real_folder(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str,
) -> None:
    variable, filename, _ = VARIABLES[app]
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv(variable, str(link))
    before = _files(home)
    out = _init(app)
    assert [row["action"] for row in out.mcp] == ["added"]
    assert out.mcp[0]["path"] == str(link / filename)
    assert _entry(app, real / filename) == (TOML_ENTRY if app == "codex" else ENTRY)
    assert link.is_symlink() and not (real / filename).is_symlink()
    assert _files(home) == before


@pytest.mark.parametrize("name", ["grok", "cursor"])
def test_cursor_and_grok_write_the_same_file_with_the_same_result(home: Path, name: str) -> None:
    out = _init(name)
    row = out.mcp[0]
    assert (row["app"], row["action"], row["path"]) == ("grok", "added", "~/.cursor/mcp.json")
    assert _entry(name, home / ".cursor/mcp.json") == {"command": "board", "args": ["mcp"]}
    assert "~/.cursor/mcp.json" in out.text


def test_cursor_and_grok_together_are_one_change(home: Path) -> None:
    assert [row["app"] for row in _init("cursor", "grok").mcp] == ["grok"]


def test_config_folder_variables_do_not_move_the_cursor_file(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved))
    monkeypatch.setenv("CODEX_HOME", str(moved))
    assert _init("cursor").mcp[0]["path"] == "~/.cursor/mcp.json"
    assert not (moved / "mcp.json").exists()
