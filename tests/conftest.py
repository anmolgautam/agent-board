from collections.abc import Iterator
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory

import pytest

from agent_board.clock import FakeClock
from agent_board.store import Claim, Event, Store


pytest_plugins = ("web_v2_fallback_guard",)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Give CLI children a normal Ctrl-C and this checkout's own code."""
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    # A CLI child runs in another folder, where a relative path would silently load an installed board instead.
    if paths := os.environ.get("PYTHONPATH"):
        os.environ["PYTHONPATH"] = os.pathsep.join(str(Path(path).absolute()) for path in paths.split(os.pathsep) if path)


BUILDER = "codex-builder-1"
REVIEWER = "claude-reviewer"
REPLACEMENT = "codex-builder-2"
COORDINATOR = "ctx-lead"
OWNER = "owner"
OBSERVER = "observer"


@dataclass
class Board:
    store: Store
    clock: FakeClock
    path: Path
    worktree: Path
    replacement: Path
    primary_task: str | None = None

    created: int = 0

    def create(self, brief: str = "Clear old tool results") -> str:
        self.created += 1
        prefix = "" if self.created == 1 else f"task-{self.created}/"
        return self.store.create_task(
            COORDINATOR, "#ctx-fix", brief, builder=BUILDER, reviewer=REVIEWER,
            owned_files=[prefix + "context/clear.py", prefix + "tests/unit/context/test_clear.py"],
        ).task_id

    def start(self) -> tuple[str, Claim]:
        task = self.create()
        if self.primary_task is None:
            self.primary_task = task
        checkout = self.worktree if task == self.primary_task else self.worktree.parent / task
        init_git(checkout)
        return task, self.store.claim(BUILDER, task, worktree=checkout)

    def question(self, task: str, claim: Claim) -> Event:
        cause = self.store.post(BUILDER, task, "@coordinator per tool or overall?")
        return self.store.decision_ask(
            COORDINATOR, task, "per tool or overall?", "overall",
            ["per tool", "overall"], cause=cause.id, claim_id=claim.id,
        )


@pytest.fixture
def board(tmp_path: Path) -> Iterator[Board]:
    clock = FakeClock(100)
    db = tmp_path / "board.sqlite"
    worktree = tmp_path / "worktrees" / "ctx-t2"
    replacement = tmp_path / "worktrees" / "ctx-other"
    init_git(worktree)
    init_git(replacement)
    store = Store(db, clock=clock)
    store.bootstrap_owner("claude", channels=["#ctx-fix"])
    for name, kind in [
        (COORDINATOR, "claude"), (BUILDER, "codex"), (REVIEWER, "claude"),
        (REPLACEMENT, "codex"), (OBSERVER, "claude"),
    ]:
        store.join(name, kind, channels=["#ctx-fix"], team=None if name == COORDINATOR else "claude")
    store.coordinator_take(COORDINATOR, "#ctx-fix")
    try:
        yield Board(store, clock, db, worktree.resolve(), replacement.resolve())
    finally:
        store.close()


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """Keep test checkouts and databases in a fresh directory under /tmp."""
    with TemporaryDirectory(dir="/tmp", prefix="j2-test-") as temporary:
        yield Path(temporary).resolve()


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    with TemporaryDirectory(dir="/tmp", prefix="j2-") as short:
        monkeypatch.setenv("BOARD_HOME", str(tmp_path / "home"))
        monkeypatch.setenv("BOARD_STATE", short)
        for key in (
            "BOARD_AS", "BOARD_AGENT", "BOARD_TOKEN", "BOARD_URL",
            "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CURSOR_AGENT",
        ):
            monkeypatch.delenv(key, raising=False)
        # No test may reach the OpenCode of the person who runs the tests. A stand-in is named in the path file.
        monkeypatch.setattr("agent_board.wake_opencode._PLACES", ())
        yield


@pytest.fixture
def git_root(tmp_path: Path) -> Path:
    """Create a throwaway checkout beneath pytest's temporary root."""
    root = tmp_path / "checkout"
    init_git(root)
    return root.resolve()


def init_git(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, timeout=5)


def init_committed_git(path: Path) -> None:
    init_git(path)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=Board Test",
         "-c", "user.email=board-test@example.invalid", "commit", "-q",
         "--allow-empty", "--no-gpg-sign", "-m", "Initial test commit"],
        check=True, timeout=5,
    )


def add_worktree(repo: Path, path: Path) -> Path:
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(path)],
        check=True, timeout=5,
    )
    return path.resolve()


def legacy_channels(store, agent, channels, *, team=None):
    """Model a migrated window whose v3 channel list contained several channels."""
    import json
    from agent_board.store_identity import ensure_channel

    with store._write():
        kind = team or store._agent(agent).kind
        for channel in channels:
            ensure_channel(store._db, channel)
            store._db.execute("INSERT OR IGNORE INTO teams(channel,name,coordinator,generation) VALUES(?,?,?,1)",
                              (channel, kind, agent))
            store._db.execute("INSERT OR IGNORE INTO team_members(channel,agent,team) VALUES(?,?,?)",
                              (channel, agent, kind))
        store._db.execute("UPDATE agents SET channels=? WHERE name=?", (json.dumps(channels), agent))
