"""Exercise the release artifacts in CI with build and twine installed."""

import json
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import tomllib
from zipfile import ZipFile

import pytest


_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def scratch():
    # macOS Unix sockets need a short path even when the system temp path is long.
    with TemporaryDirectory(prefix="ab-package-", dir="/tmp") as directory:
        yield Path(directory)


def test_source_and_wheel_install(scratch, monkeypatch):
    # Use the same interpreter to build and test, away from any editable install.
    monkeypatch.chdir(scratch)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("BOARD_HOME", str(scratch / "home"))
    monkeypatch.setenv("BOARD_STATE", str(scratch / "state"))
    monkeypatch.delenv("BOARD_AS", raising=False)
    artifacts = scratch / "dist"
    subprocess.run([sys.executable, "-m", "build", "--outdir", artifacts, _ROOT],
                   check=True, timeout=180)
    source, = artifacts.glob("*.tar.gz")
    wheel, = artifacts.glob("*.whl")
    version = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["version"]
    artifact_prefix = f"agent_board_cli-{version}"
    assert source.name == f"{artifact_prefix}.tar.gz"
    assert wheel.name.startswith(f"{artifact_prefix}-")
    subprocess.run([sys.executable, "-m", "twine", "check", "--strict", source, wheel],
                   check=True, timeout=30)

    # The default build produces the wheel from the sdist. Check both archives
    # against the tracked resources so a missing skill or hashed bundle is visible.
    resources = {
        "skills/agent-board": "skill",
        "src/agent_board/templates": "templates",
        "src/agent_board/web_dist": "web_dist",
    }
    with ZipFile(wheel) as archive, tarfile.open(source) as sdist:
        members = {Path(name).relative_to(Path(name).parts[0]).as_posix() for name in sdist.getnames()}
        for directory, destination in resources.items():
            tracked = subprocess.check_output(["git", "ls-files", "--", directory], cwd=_ROOT, text=True)
            assert tracked.strip(), directory
            for path in tracked.splitlines():
                resource = (Path("agent_board") / destination / Path(path).relative_to(directory)).as_posix()
                assert "src/" + resource in members, resource
                assert archive.read(resource) == (_ROOT / path).read_bytes(), resource

    env_dir = scratch / "venv"
    subprocess.run([sys.executable, "-m", "venv", env_dir], check=True, timeout=90)
    python = env_dir / "bin/python"
    subprocess.run([python, "-m", "pip", "--disable-pip-version-check", "install", wheel],
                   check=True, timeout=180)
    name = subprocess.check_output(
        [python, "-c", "from importlib.metadata import metadata; print(metadata('agent-board-cli')['Name'])"],
        text=True, timeout=15,
    )
    assert name.strip() == "agent-board-cli"
    subprocess.run([python, "-c", """
from pathlib import Path
from agent_board.attachment_files import BlobFiles
from agent_board.attachment_types import classify

name, media = classify("report.txt", b"installed")
assert (name, media) == ("report.txt", "text/plain")
disk = BlobFiles(Path("wheel-smoke.db"))
with disk.stage(b"installed") as snapshot:
    disk.publish(snapshot)
    with disk.open(snapshot.digest, snapshot.byte_size) as stream:
        assert stream.read() == b"installed"
assert disk.root.is_dir()
"""], check=True, timeout=30, cwd=scratch)
    board = env_dir / "bin/board"
    actual = subprocess.check_output([board, "--version"], text=True, timeout=15)
    assert actual.strip() == version

    with subprocess.Popen([board, "--json", "serve", "--port", "0"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, text=True) as server:
        try:
            assert server.stdout is not None
            with DefaultSelector() as selector:
                selector.register(server.stdout, EVENT_READ)
                assert selector.select(timeout=20), "installed server did not become ready"
            assert json.loads(server.stdout.readline())["running"] is True
            assert (scratch / "state/board.sock").is_socket()
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                raise
        assert server.returncode == 0

    if os.environ.get("U7_BROWSER_SMOKE") == "1":
        subprocess.run(
            ["node", "node_modules/@playwright/test/cli.js", "test", "--config", "e2e/u7-owner.config.ts"],
            cwd=_ROOT / "web-v2", env={**os.environ, "U7_WHEEL_PYTHON": str(python)}, check=True, timeout=240,
        )
