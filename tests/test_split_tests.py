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


WORKFLOW = (ROOT / ".github/workflows/ci.yml").read_text()
VERSIONS = [("py3.12", "3.12"), ("py3.13", "3.13")]


def jobs() -> dict[str, str]:
    """Return each job's text by its check name."""
    blocks: list[list[str]] = []
    for line in WORKFLOW.split("\njobs:\n")[1].splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
            blocks.append([line.strip()[:-1]])
        elif blocks:
            blocks[-1].append(line)
    named: dict[str, str] = {}
    for block in blocks:
        name = next(line.removeprefix("    name: ") for line in block if line.startswith("    name: "))
        assert name not in named
        named[name] = "\n".join(block)
    return named


def test_the_required_check_names_exist() -> None:
    assert {"ruff", "py3.12", "py3.13", "Locked web runtime", "web-v2", "gate rules"} <= set(jobs())


@pytest.mark.parametrize(("check", "version"), VERSIONS)
def test_every_part_of_a_version_is_started(check: str, version: str) -> None:
    part = next(text for name, text in jobs().items() if name.startswith(f"{check} part "))
    assert "        part: [1, 2, 3, 4]\n" in part
    assert 'split_tests.py "${{ matrix.part }}" 4' in part
    assert f'python-version: "{version}"' in part
    assert "fail-fast: false" in part
    assert "continue-on-error" not in WORKFLOW and "xdist" not in part


@pytest.mark.parametrize(("check", "version"), VERSIONS)
def test_a_named_check_fails_unless_all_it_needs_succeeded(check: str, version: str) -> None:
    job = jobs()[check]
    assert "    if: ${{ always() }}\n" in job
    needs = job.split("    needs: [")[1].split("]")[0].split(", ")
    gate = job.split("      - name: Require every part\n")[1].split("\n      - ")[0]
    assert "if:" not in gate
    variables = dict(line.strip().split(": ", 1) for line in gate.split("        env:\n")[1].split("        run: |\n")[0].splitlines())
    assert sorted(variables.values()) == sorted(f"${{{{ needs.{name}.result }}}}" for name in needs)
    script = gate.split("        run: |\n")[1]

    def status(results: dict[str, str]) -> int:
        return subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=results,
                              capture_output=True, timeout=30).returncode

    assert status({name: "success" for name in variables}) == 0
    for broken in variables:
        for result in ("failure", "cancelled", "skipped", ""):
            assert status({name: result if name == broken else "success" for name in variables}) != 0


@pytest.mark.parametrize(("check", "version"), VERSIONS)
def test_coverage_is_judged_over_all_parts_of_one_version(check: str, version: str) -> None:
    job = jobs()[check]
    assert f"pattern: coverage-{check}-part-*" in job
    assert 'test "${#data[@]}" -eq 4' in job
    assert "coverage report --fail-under=86" in job


def test_the_locked_job_no_longer_runs_the_tests_and_the_single_checks_run_once() -> None:
    assert "pytest" not in jobs()["Locked web runtime"].split("    steps:\n")[1]
    assert WORKFLOW.count("tests/packaging_smoke.py") == 1
    assert WORKFLOW.count("mypy --strict") == 1
