"""The swarm benchmark runs end to end on a disposable board at five agents."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "swarm_bench.py"


def _load():
    spec = importlib.util.spec_from_file_location("swarm_bench", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_five_agents_exchange_every_message_exactly_once(monkeypatch):
    for name in ("BOARD_HOME", "BOARD_STATE", "BOARD_AS"):
        monkeypatch.delenv(name, raising=False)
    bench = _load()
    result = bench.run_level(5, rounds=1, gap=2.0, drain=2.0, spread=1.0, warm=1.5, workers=2)
    assert result["join"]["failed"] == 0
    assert result["listeners"]["held_a_wait_slot_at_load_start"] == 5
    assert result["messages"]["expected_deliveries"] == 15
    assert result["messages"]["lost"] == 0
    assert result["messages"]["duplicates"] == 0
    assert result["worker_errors"] == {}
    assert result["owner_page_ms"]["errors"] == 0
