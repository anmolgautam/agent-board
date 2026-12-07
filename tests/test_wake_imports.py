"""The binding and control modules load independently in a fresh interpreter."""

from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("modules", [
    ("store_wake", "store_wake_controls"),
    ("store_wake_controls", "store_wake"),
])
def test_wake_import_order(modules):
    source = Path(__file__).resolve().parents[1] / "src"
    script = (
        "import importlib, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "for name in sys.argv[2:]: importlib.import_module('agent_board.' + name)"
    )
    subprocess.run([sys.executable, "-I", "-c", script, str(source), *modules], check=True, timeout=5)
