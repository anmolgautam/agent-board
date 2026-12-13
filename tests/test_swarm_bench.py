"""The swarm benchmark runs end to end on a disposable board at five agents."""

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

import pytest

from agent_board.client import Client
from agent_board.errors import Busy

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "swarm_bench.py"
SMALL = {"rounds": 1, "gap": 2.0, "drain": 2.0, "spread": 1.0, "warm": 1.5, "workers": 2}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("swarm_bench", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for name in ("BOARD_HOME", "BOARD_STATE", "BOARD_AS"):
        monkeypatch.delenv(name, raising=False)
    return _load()


def test_five_agents_exchange_every_message_exactly_once(bench: ModuleType) -> None:
    result = bench.run_level(5, **SMALL)
    assert "invalid_run" not in result
    assert result["join"]["failed"] == 0
    assert result["listeners"]["no_refusal_seen_before_load"] == 5
    assert result["messages"]["expected_deliveries"] == 15
    assert result["messages"]["lost"] == 0
    assert result["messages"]["duplicates"] == 0
    assert result["worker_errors"] == {}
    assert result["owner_page_ms"]["errors"] == 0
    for name in ("ask", "answer", "post"):
        counts = result["operations"][name]
        assert counts["planned"] == counts["attempted"] == counts["accepted"] == counts["received"] == 5
        assert counts["failed"] == 0


def test_failed_lead_posts_are_counted_not_dropped(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Client.request

    def refuse_posts(self: Client, method: str, path: str, /, **fields: object) -> dict[str, object]:
        if method == "POST" and path.endswith("/post"):
            raise Busy()
        return real(self, method, path, **fields)

    monkeypatch.setattr(Client, "request", refuse_posts)
    result = bench.run_level(5, **SMALL)
    post = result["operations"]["post"]
    assert (post["planned"], post["attempted"], post["accepted"], post["failed"], post["received"]) == (5, 5, 0, 5, 0)
    assert result["worker_errors"]["post:Busy"] == 5
    assert result["operations"]["ask"]["accepted"] == 5


def test_a_dead_worker_makes_the_run_invalid(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "_worker_argv", lambda: [sys.executable, "-c", "import sys; sys.exit(3)"])
    result = bench.run_level(5, **SMALL)
    assert result["invalid_run"].startswith("worker_failed")
    assert "operations" not in result


def test_a_missing_agent_in_the_roster_is_invalid(bench: ModuleType) -> None:
    assert bench._invalid_reason(3, [0], {0: {}, 1: {}}).startswith("roster_mismatch")
    assert bench._invalid_reason(2, [0, 1], {0: {}, 1: {}}).startswith("worker_failed")
    assert bench._invalid_reason(2, [0], {0: {}, 1: {}}) is None
