"""A computer of its own for `board init`: home, project, apps, programs and board, and the whole text it shows."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import pty
import selectors
import shutil
import subprocess
import sys
from threading import Event, Thread
from time import monotonic

import pytest

from agent_board.paths import Paths
from agent_board.server import create_server
from agent_board.store import Store
from conftest import init_committed_git
from waits import MUST_HAPPEN

ROOT = Path(__file__).resolve().parents[1]
GATE = (".board/gate.conf", "skills/agent-board/scripts/gate.sh", ".github/workflows/agent-board-gate.yml")
CREATED = "".join(f"Created {path}\n" for path in GATE)
COMMIT = f'Next: git add -f {" ".join(GATE)} && git commit --only -m "Add the Agent Board gate" -- {" ".join(GATE)} && board init\n'
TOOLS = {"claude": ".claude.json", "codex": ".codex/config.toml", "grok": ".cursor/mcp.json"}
ON = {
    "claude": '{"mcpServers": {"agent-board": {"type": "stdio", "command": "board", "args": ["mcp"]}}}\n',
    "codex": '[mcp_servers.agent-board]\ncommand = "board"\nargs = ["mcp"]\n',
    "grok": '{"mcpServers": {"agent-board": {"command": "board", "args": ["mcp"]}}}\n',
}
EMPTY = {"claude": "{}\n", "codex": 'model = "test"\n', "grok": "{}\n"}
_ASKS = b"[y/N] "
_TAKE_TERMINAL = "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execvp(sys.argv[1], sys.argv[1:])"


@dataclass
class Computer:
    """One pretended computer. Nothing outside ``base`` is used."""

    base: Path
    home: Path
    project: Path
    env: dict[str, str] = field(repr=False)
    token: str | None = field(default=None, repr=False)

    @property
    def bin(self) -> Path:
        return self.base / "bin"

    @property
    def path_file(self) -> Path:
        return Path(self.env["BOARD_HOME"]) / "codex-path"

    def folder(self, name: str) -> Path:
        """Add a project with one commit on main."""
        path = self.home / "projects" / name
        init_committed_git(path)
        subprocess.run(["git", "-C", str(path), "branch", "-M", "main"], check=True, timeout=5)
        return path

    def app(self, *names: str, tools: str | None = "empty") -> None:
        """Install an app: its folder, and a settings file that is empty, has the board tools or is missing."""
        for name in names:
            folders = {"grok": (".grok", ".cursor"), "opencode": (".config/opencode",)}.get(name, (f".{name}",))
            for folder in folders:
                (self.home / folder).mkdir(parents=True, exist_ok=True)
            if name in TOOLS and tools is not None:
                (self.home / TOOLS[name]).write_text((ON if tools == "on" else EMPTY)[name])

    def never_ran(self, *names: str) -> None:
        """Install an app that has not been opened yet: its command is there, its folder is not."""
        for name in names:
            self.program(f"bin/{name}", text="#!/bin/sh\n")

    def skill(self, *names: str) -> None:
        for name in names:
            folder = self.home / {"grok": ".cursor", "opencode": ".config/opencode"}.get(name, f".{name}") / "skills"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "agent-board").symlink_to(self.env["TEST_SKILL"])

    def program(self, path: str = "bin/codex", *, text: str = "#!/bin/sh\necho codex-cli 0.171.0\n", mode: int = 0o755) -> Path:
        file = self.base / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        file.chmod(mode)
        file.parent.chmod(0o755)  # Whatever the umask is: the board refuses a program whose folder others can change.
        return file

    def codex_path(self, program: Path) -> None:
        self.path_file.parent.mkdir(parents=True, exist_ok=True)
        self.path_file.write_text(f"{program}\n")
        self.path_file.chmod(0o600)

    def git(self, *args: str, project: Path | None = None) -> str:
        return subprocess.check_output(
            ["git", "-C", str(project or self.project), "-c", "user.name=Board Test", "-c", "user.email=board@example.invalid", *args],
            text=True, timeout=10, env=self.env,
        ).strip()

    def shell(self, line: str, *, project: Path | None = None) -> None:
        """Run a line that init told the owner to paste, exactly as it stands."""
        git = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        subprocess.run(["/bin/sh", "-ec", line], cwd=project or self.project, env={**self.env, **git}, check=True, timeout=20, capture_output=True)

    def commit_gate(self, *, project: Path | None = None) -> None:
        """Put the three gate files in place and commit them, as after an earlier init."""
        project = project or self.project
        assert self.run("--no-attach", project=project, terminal=False)[0] == 0
        self.shell(COMMIT.removeprefix("Next: ").removesuffix(" && board init\n"), project=project)

    def run(
        self, *args: str, answers: Sequence[str] = (), terminal: bool = True, project: Path | None = None,
        command: str = "init", early: str = "", meanwhile: Callable[[], object] | None = None, **env: str,
    ) -> tuple[int, str]:
        """Run ``board init`` and return its exit code and everything that it showed, in order."""
        argv = [sys.executable, str(ROOT / "tests/init_child.py"), command, *args]
        every, cwd = {**self.env, **env}, str(project or self.project)
        if not terminal:
            done = subprocess.run(
                argv, cwd=cwd, env=every, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True, timeout=MUST_HAPPEN, check=False,
            )
            return _checked(done.returncode, done.stdout)
        # A control key is pressed alone. Anything else is a line.
        keys = [answer.encode() if answer in ("\x03", "\x04") else f"{answer}\n".encode() for answer in answers]
        return _checked(*_in_terminal(argv, cwd, every, keys, early.encode(), meanwhile))

    def paste(self, text: str, *, answers: str = "", project: Path | None = None) -> str:
        """Run the command after "Next:" in a shell, as the owner would, and return what it showed."""
        board = self.bin / "board"
        if not board.exists():
            board.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{ROOT / "tests/init_child.py"}" "$@"\n')
            board.chmod(0o755)
        self.env.update(GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.invalid")
        keys = [f"{answer}\n".encode() for answer in answers]
        code, shown = _checked(*_in_terminal(["/bin/sh", "-c", next_step(text)], str(project or self.project), self.env, keys, b"", None))
        assert code == 0, shown
        return shown

    def json(self, *args: str, **kwargs: object) -> tuple[int, dict[str, object]]:
        code, text = self.run("--json", *args, **kwargs)  # type: ignore[arg-type]
        return code, json.loads(text)

    @contextmanager
    def board(self) -> Iterator[Store]:
        """Run a board on this computer's own socket and a free port."""
        paths = Paths()
        paths.home.mkdir(parents=True, exist_ok=True)
        with closing(Store(paths.db)) as store:
            if self.token is None:
                self.token = store.bootstrap_owner()
                paths.save_owner_token(self.token)
            with create_server(paths.db, port=0, owner_token=self.token) as service:
                ready = Event()
                thread = Thread(target=service.serve_forever, kwargs={"poll_interval": 0.01, "on_ready": ready.set})
                thread.start()
                try:
                    assert ready.wait(timeout=MUST_HAPPEN)
                    yield store
                finally:
                    service.shutdown()
                    thread.join(timeout=5)
                    assert not thread.is_alive()


def next_step(text: str) -> str:
    """Return the next step. It must be the last line, and the only one of its kind."""
    lines = text.splitlines()
    assert [line for line in lines if line.startswith("Next:")] == lines[-1:], text
    return lines[-1].removeprefix("Next: ")


def _checked(code: int, shown: bytes) -> tuple[int, str]:
    text = shown.decode("utf-8", "replace").replace("\r\n", "\n")
    assert code != 97 and "TOUCHED THE REAL HOME" not in text, text
    assert "Traceback" not in text, text
    return code, text


def _in_terminal(argv: list[str], cwd: str, env: dict[str, str], answers: list[bytes], early: bytes,
                 meanwhile: Callable[[], object] | None) -> tuple[int, bytes]:
    terminal, inside = pty.openpty()
    # A board of the test runs in threads here, so nothing is forked. The new program takes the terminal as its own.
    child = subprocess.Popen(  # noqa: S603 - this Python and a file of the tests
        [sys.executable, "-I", "-S", "-c", _TAKE_TERMINAL, *argv], cwd=cwd, env=env, stdin=inside, stdout=inside, stderr=inside, start_new_session=True,
    )
    os.close(inside)
    shown, sent, deadline = b"", 0, monotonic() + MUST_HAPPEN
    if early:
        os.write(terminal, early)
    ready = selectors.DefaultSelector()
    ready.register(terminal, selectors.EVENT_READ)
    try:
        while True:
            if not ready.select(max(0.0, deadline - monotonic())):
                raise AssertionError(f"init did not finish:\n{shown.decode('utf-8', 'replace')}")
            try:
                chunk = os.read(terminal, 65536)
            except OSError:
                break
            if not chunk:
                break
            shown += chunk
            if shown.endswith(_ASKS) and shown.count(_ASKS) > sent:
                assert sent < len(answers), f"a question without an answer:\n{shown.decode('utf-8', 'replace')}"
                if meanwhile is not None and sent == 0:
                    meanwhile()  # Another program works while the question stands there.
                os.write(terminal, answers[sent])
                sent += 1
        code = child.wait(timeout=MUST_HAPPEN)
    except BaseException:
        child.kill()
        child.wait()
        raise
    finally:
        ready.close()
        os.close(terminal)
    assert sent == len(answers), f"{len(answers) - sent} answers were never asked for:\n{shown.decode('utf-8', 'replace')}"
    return code, shown


@pytest.fixture
def computer(tmp_path, monkeypatch) -> Computer:
    """Give a test its own computer with a project named shop, git on PATH, and no app and no board."""
    home, skill, programs = tmp_path / "me", tmp_path / "package/skill", tmp_path / "bin"
    for folder in (home, skill / "scripts", programs, tmp_path / "Applications"):
        folder.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Agent Board\n")
    shutil.copy(ROOT / "skills/agent-board/scripts/gate.sh", skill / "scripts/gate.sh")
    git = shutil.which("git")
    assert git is not None
    (programs / "git").symlink_to(git)
    env = {
        "HOME": str(home), "PATH": f"{programs}:/usr/bin:/bin", "LANG": "en_US.UTF-8", "TERM": "dumb", "TMPDIR": str(tmp_path),
        "BOARD_HOME": os.environ["BOARD_HOME"], "BOARD_STATE": os.environ["BOARD_STATE"],
        "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1",
        "TEST_SKILL": str(skill), "TEST_APPS": str(tmp_path / "Applications"),
    }
    monkeypatch.setenv("HOME", str(home))
    result = Computer(tmp_path, home, home / "projects/shop", env)
    result.folder("shop")
    return result
