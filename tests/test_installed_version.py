"""One version for the server, `board status`, `board --version` and the board tools, also for an install from a checkout."""

from importlib.metadata import PackageNotFoundError
import sys

import pytest

from agent_board import BUILD_HEADER, TOOLS_HEADER, cli_parser, release, server_connection
from agent_board.client import Client
from agent_board.mcp_context import StdioClient
from agent_board.paths import Paths
from conftest import REVIEWER
from helpers_server import http_board  # noqa: F401


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A running package in src/ of a folder, with the metadata of an older install beside it."""
    root = tmp_path / "checkout"
    (root / "src" / "agent_board").mkdir(parents=True)
    monkeypatch.setattr(release, "_PACKAGE", root / "src" / "agent_board")
    monkeypatch.setattr(release, "version", lambda name: "0.1.2")
    return root


def _project(root, text):
    (root / "pyproject.toml").write_text(text)


def test_a_checkout_tells_its_own_version_and_not_the_one_of_the_first_install(package):
    _project(package, '[project]\nname = "agent-board-cli"\nversion = "0.3.0"\n')
    assert release.installed_version() == "0.3.0"


def test_a_normal_install_tells_the_version_of_its_metadata(package):
    assert release.installed_version() == "0.1.2"


def test_the_project_file_of_someone_else_says_nothing_about_this_package(package):
    _project(package, '[project]\nname = "another-project"\nversion = "7.0"\n')
    assert release.installed_version() == "0.1.2"


@pytest.mark.parametrize("text", [
    "not toml [", '[project]\nname = "agent-board-cli"\n', '[project]\nname = "agent-board-cli"\nversion = 3\n', "\udcff",
    '[project]\nname = "agent-board-cli"\nversion = "1.0\\r\\nX: y"\n',
])
def test_a_checkout_that_cannot_be_read_gives_no_version_rather_than_a_wrong_one(package, text):
    (package / "pyproject.toml").write_bytes(text.encode("utf-8", "surrogateescape"))
    assert release.installed_version() is None


def test_a_normal_install_never_reads_a_project_file_that_lies_above_it(package, monkeypatch):
    installed = package / "python3.12" / "site-packages" / "agent_board"
    installed.mkdir(parents=True)
    monkeypatch.setattr(release, "_PACKAGE", installed)
    (package / "python3.12" / "pyproject.toml").write_text('[project]\nname = "agent-board-cli"\nversion = "9.0"\n')
    assert release.installed_version() == "0.1.2"


def test_an_older_name_of_the_package_still_counts(package, monkeypatch):
    def only_the_old_name(name):
        if name != "agent-board":
            raise PackageNotFoundError(name)
        return "0.1.1"

    monkeypatch.setattr(release, "version", only_the_old_name)
    assert release.installed_version() == "0.1.1"


def test_without_any_metadata_there_is_no_version(package, monkeypatch):
    def nothing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(release, "version", nothing)
    assert release.installed_version() is None


@pytest.mark.parametrize(("version", "shown"), [("0.3.0", "0.3.0"), (None, "unknown")])
def test_the_version_option_uses_the_same_answer(monkeypatch, capsys, version, shown):
    monkeypatch.setattr(cli_parser, "installed_version", lambda: version)
    monkeypatch.setattr(sys, "argv", ["board", "--version"])
    with pytest.raises(SystemExit) as stopped:
        cli_parser.parser().parse_args(["--version"])
    assert (stopped.value.code, capsys.readouterr().out.strip()) == (0, shown)


def test_the_board_tools_name_their_version_and_a_plain_command_does_not(http_board, monkeypatch):  # noqa: F811
    """Nothing shows it yet. A later board can only name old tools if the tools of this release already send it."""
    seen = []
    monkeypatch.setattr("agent_board.server.server_connection.request_scope", _recording(seen))
    monkeypatch.setattr("agent_board.mcp_context.installed_version", lambda: "0.4.0")
    session = Paths().read_session(http_board.tokens[REVIEWER].partition(".")[0])
    tools = StdioClient(Paths())
    # A package that is replaced under the running tools must not change what they say about themselves.
    monkeypatch.setattr("agent_board.mcp_context.installed_version", lambda: "9.9.9")
    tools.request(session, "GET", "/whoami", {})
    Client(Paths().socket, session).request("GET", "/whoami")
    tools.close()
    assert [headers.get(TOOLS_HEADER) for path, headers in seen if path == "/whoami"] == ["0.4.0", None]
    assert BUILD_HEADER != TOOLS_HEADER


def _recording(seen):
    original = server_connection.request_scope

    def record(store, headers, path, **over):
        seen.append((path, headers))
        return original(store, headers, path, **over)

    return record
