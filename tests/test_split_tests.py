"""The parts of a split test run must together be the whole run."""

from collections import Counter
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/split_tests.py"


def load() -> ModuleType:
    spec = spec_from_file_location("split_tests", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def every_test_file(root: Path) -> set[str]:
    found = {*root.glob("tests/**/test_*.py"), *root.glob("tests/**/*_test.py")}
    return {path.relative_to(root).as_posix() for path in found}


def run(*args: str, script: Path = SCRIPT) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, script, *args], capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("parts", [1, 4, 7])
def test_the_parts_are_exactly_all_test_files(parts: int) -> None:
    listed: list[str] = []
    for part in range(1, parts + 1):
        done = run(str(part), str(parts))
        assert done.returncode == 0, done.stderr
        listed += done.stdout.splitlines()
    assert Counter(listed) == Counter(every_test_file(ROOT))


def test_a_new_file_runs_once_without_a_recorded_time(tmp_path: Path) -> None:
    for name in ["scripts/split_tests.py", "tests/test_old.py", "tests/test_new.py",
                 "tests/deep/test_nested.py", "tests/other_test.py", "tests/helper.py"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(SCRIPT.read_text() if name.startswith("scripts/") else "")
    (tmp_path / "scripts/test_timings.json").write_text('{"tests/test_old.py": 9.0, "tests/test_gone.py": 50.0}')
    listed: list[str] = []
    for part in ("1", "2"):
        done = run(part, "2", script=tmp_path / "scripts/split_tests.py")
        assert done.returncode == 0, done.stderr
        listed += done.stdout.splitlines()
    assert Counter(listed) == Counter(every_test_file(tmp_path))
    assert "tests/test_new.py" in listed and "tests/test_gone.py" not in listed


def test_parts_are_balanced_by_recorded_time() -> None:
    times = {"a": 8.0, "b": 5.0, "c": 4.0, "d": 3.0, "e": 2.0}
    parts = load().split(sorted(times), 2, times)
    assert [sum(times[name] for name in part) for part in parts] == [11.0, 11.0]
    assert parts == load().split(sorted(times, reverse=True), 2, times)
    assert all(part == sorted(part) for part in parts)


def test_the_recorded_times_balance_the_real_files() -> None:
    module = load()
    times = module.recorded_times()
    parts = module.split(module.test_files(), 4, times)
    totals = [sum(times.get(name, 0.0) for name in part) for part in parts]
    assert max(totals) - min(totals) < 0.1 * max(totals)


@pytest.mark.parametrize("args", [(), ("1",), ("0", "4"), ("5", "4"), ("1", "0"), ("x", "4"), ("1000", "1000")])
def test_a_request_that_could_run_the_wrong_tests_fails(args: tuple[str, ...]) -> None:
    # An empty list would make pytest run everything, so an empty part is an error too.
    done = run(*args)
    assert done.returncode != 0 and not done.stdout

