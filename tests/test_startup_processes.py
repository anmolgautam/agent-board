"""Race two detached servers against the same private runtime directory."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
from threading import Barrier
from urllib.parse import urlsplit

import pytest

from agent_board import cli_lifecycle
from agent_board.errors import NotAllowed
from agent_board.paths import Paths

_EPHEMERAL_SERVER = """
import sys
from agent_board import cli_lifecycle

serve = cli_lifecycle.serve
cli_lifecycle.serve = lambda db, **fields: serve(db, port=0, **fields)
sys.exit(cli_lifecycle._detached())
"""


def test_concurrent_fresh_starts_share_one_detached_listener(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "working", str(repo)], check=True, timeout=5)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Board Test", "-c", "user.email=board@example.org",
         "commit", "-q", "--allow-empty", "-m", "initial commit"],
        check=True, timeout=5,
    )
    # A normal project may have modules sharing names with Python's standard library.
    (repo / "json.py").touch()
    monkeypatch.chdir(repo)
    paths = Paths()
    barrier = Barrier(2, timeout=5)
    original_popen = subprocess.Popen
    children = []

    def ephemeral_popen(args, *positional, **kwargs):
        if args[-2:] != ["-m", "agent_board.cli_lifecycle"]:
            return original_popen(args, *positional, **kwargs)
        assert "-P" in args
        assert kwargs["cwd"] == paths.state.resolve()
        assert kwargs["env"]["PYTHONPATH"] == str(Path(cli_lifecycle.__file__).resolve().parents[1])
        barrier.wait()
        process = original_popen([*args[:-2], "-c", _EPHEMERAL_SERVER], *positional, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", ephemeral_popen)

    def start(name):
        return cli_lifecycle.up(paths, None, name=name, kind="codex", channel="race", branch=None)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            alice = executor.submit(start, "codex-lead-alice")
            bob = executor.submit(start, "codex-lead-bob")
            results = [alice.result(timeout=15), bob.result(timeout=15)]

        assert len(children) == 2
        assert len({record["lead"] for record in results}) == 1
        (lead,) = [record for record in results if record["name"] == record["lead"]]
        (member,) = [record for record in results if record["name"] != record["lead"]]
        assert "login_url" not in member
        assert all("secret" not in record for record in results)
        assert ".board/" in (repo / ".git/info/exclude").read_text().splitlines()

        # These files and child processes were created by this test's isolated board.
        pid = int(paths.pidfile.read_text())
        (serving,) = [child for child in children if child.pid == pid]
        (losing,) = [child for child in children if child.pid != pid]
        assert serving.poll() is None
        assert losing.wait(timeout=5) == 3
        assert paths.socket.is_socket()
        assert "login_url" not in lead
        port = urlsplit(lead["url"]).port
        assert port not in (None, 0, 7400)

        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: True)
        with pytest.raises(NotAllowed):
            cli_lifecycle.down(paths, f"{member['name']}@{member['handle']}")
        assert cli_lifecycle.down(paths, f"{lead['name']}@{lead['handle']}") == {"stopped": True}
        assert serving.wait(timeout=5) == 0
        assert not paths.pidfile.exists()
        assert not paths.socket.exists()
        log = paths.logfile.read_text()
        assert "board_running" in log
        contains_sensitive_output = "key=" in log or "secret" in log
        assert not contains_sensitive_output
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
