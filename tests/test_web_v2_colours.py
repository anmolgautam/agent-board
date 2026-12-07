"""Keep browser identity colours aligned with the legacy renderer."""

import json
from pathlib import Path

from agent_board.colours import slot


def test_shared_agent_colour_vectors() -> None:
    vectors = Path(__file__).resolve().parents[1] / "web-v2/src/lib/agent-colour-vectors.json"
    for name, expected in json.loads(vectors.read_text()).items():
        assert slot(name) == expected
