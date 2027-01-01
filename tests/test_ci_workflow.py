"""CI must run every check, judge them in one required job and install only locked libraries."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import shutil
import subprocess
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]
CI = (ROOT / ".github/workflows/ci.yml").read_text()
NIGHTLY = (ROOT / ".github/workflows/nightly.yml").read_text()
ACTION = (ROOT / ".github/actions/install-python-and-locked-libraries/action.yml").read_text()
FINAL = "all-checks"


def jobs(workflow: str = CI) -> dict[str, str]:
    """Return each job's text by its id."""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in workflow.split("\njobs:\n")[1].splitlines():
        if re.fullmatch(r"  [a-z0-9-]+:", line):
            current = found.setdefault(line.strip()[:-1], [])
        elif current is not None:
            current.append(line)
    return {job: "\n".join(lines) for job, lines in found.items()}


def step_script(job: str, step: str) -> str:
    """Return the shell script of one named step, without its indentation."""
    text = jobs()[job].split(f"      - name: {step}\n")[1].split("\n      - ")[0]
    lines = text.split("        run: |\n")[1].splitlines()
    return "\n".join(line.removeprefix("          ") for line in lines)


def load(name: str) -> ModuleType:
    spec = spec_from_file_location(name, ROOT / f"scripts/{name}.py")
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_final_job_waits_for_every_other_job() -> None:
    job = jobs()[FINAL]
    assert "    name: All checks passed\n" in job
    assert "    if: ${{ always() }}\n" in job
    needs = job.split("    needs: [")[1].split("]")[0].split(", ")
    assert sorted(needs) == sorted(set(jobs()) - {FINAL})


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq, as on the GitHub runner")
def test_the_final_job_passes_success_and_skips_and_fails_anything_else() -> None:
    script = step_script(FINAL, "Fail if any job failed or was cancelled")
    others = sorted(set(jobs()) - {FINAL})

    def status(results: dict[str, str]) -> int:
        needs = json.dumps({job: {"result": result, "outputs": {}} for job, result in results.items()})
        return subprocess.run(["bash", "-e", "-c", script], env={"RESULTS": needs, "PATH": "/usr/bin:/bin"},
                              capture_output=True, timeout=30).returncode

    assert status(dict.fromkeys(others, "success")) == 0
    assert status(dict.fromkeys(others, "skipped")) == 0
    for broken in others:
        for result in ("failure", "cancelled", ""):
            assert status({job: result if job == broken else "success" for job in others}) != 0


def test_every_python_version_runs_every_part() -> None:
    job = jobs()["tests"]
    assert '        python: ["3.12", "3.13"]\n' in job
    assert "        part: [1, 2, 3, 4]\n" in job
    assert 'split_tests.py "$PART" 4' in job
    assert "fail-fast: false" in job
    assert "continue-on-error" not in CI and "xdist" not in job


def test_the_nightly_splits_the_macos_tests_into_four_parts() -> None:
    job = jobs(NIGHTLY)["tests"]
    assert "    runs-on: macos-latest\n" in job
    assert "        part: [1, 2, 3, 4]\n" in job
    assert 'split_tests.py "$PART" 4' in job
    assert "fail-fast: false" in job
    assert "mypy" not in job and "mypy --strict" in jobs(NIGHTLY)["types"]
    # Each run tests the branch it was started on: main when scheduled.
    assert "ref:" not in NIGHTLY


@pytest.mark.parametrize("workflow", [CI, NIGHTLY], ids=["ci", "nightly"])
def test_the_part_script_runs_on_the_old_bash_of_macos(workflow: str) -> None:
    # macOS runners have bash 3.2: no mapfile, readarray, associative arrays or ${x,,}.
    script = jobs(workflow)["tests"].split("        run: |\n")[1]
    for newer in ("mapfile", "readarray", "declare -A", ",,}", "^^}"):
        assert newer not in script, newer


def test_coverage_is_judged_over_all_eight_parts() -> None:
    job = jobs()["coverage"]
    assert "    needs: tests\n" in job
    assert "pattern: coverage-py*-part-*" in job
    assert 'test "${#data[@]}" -eq 8' in job
    assert "coverage report --fail-under=86" in job


def test_every_job_and_step_has_a_plain_name() -> None:
    for workflow in (CI, NIGHTLY):
        for job, text in jobs(workflow).items():
            assert "\n    name: " in "\n" + text, job
        assert not re.search(r"^\s+- uses:", workflow, re.M)
    assert not re.search(r"^\s+- uses:", ACTION, re.M)


def test_the_single_checks_run_once() -> None:
    assert CI.count("tests/packaging_smoke.py") == 1
    assert CI.count("mypy --strict") == 1
    assert CI.count("scripts/verify-locks.sh") == 1
    assert CI.count("scripts/smoke_web_runtime.py") == 1
    assert CI.count("scripts/check-web-build.sh") == 1


def test_the_triggers_follow_the_branching_rules() -> None:
    assert "  pull_request:\n    branches: [main, dev]\n" in CI
    assert '  push:\n    branches: [main, dev, "*/dev", "hotfix/**"]\n' in CI


@pytest.mark.parametrize(("head", "repo", "passes"), [
    ("dev", "owner/agent-board", True),
    ("hotfix/60-crash", "owner/agent-board", True),
    ("hotfix/", "owner/agent-board", False),
    ("such/dev", "owner/agent-board", False),
    ("fix/42-select-class", "owner/agent-board", False),
    ("dev", "fork/agent-board", False),
    ("hotfix/60-crash", "fork/agent-board", False),
])
def test_only_dev_or_a_hotfix_may_go_into_main(head: str, repo: str, passes: bool) -> None:
    assert "    if: github.event_name == 'pull_request' && github.base_ref == 'main'\n" in jobs()["main-source-branch"]
    script = step_script("main-source-branch", "Check the pull request's source branch")
    env = {"HEAD_REF": head, "HEAD_REPO": repo, "THIS_REPO": "owner/agent-board", "PATH": "/usr/bin:/bin"}
    done = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, timeout=30)
    assert (done.returncode == 0) is passes


@pytest.mark.parametrize("workflow", [CI, NIGHTLY], ids=["ci", "nightly"])
def test_every_python_job_installs_through_the_locked_action(workflow: str) -> None:
    assert "setup-python" not in workflow and "pip install" not in workflow
    for job, text in jobs(workflow).items():
        if "python " in text or "python3 " in text:
            uses_action = "uses: ./.github/actions/install-python-and-locked-libraries" in text
            # "Find what changed" runs the runner's own Python on a script that needs no libraries.
            assert uses_action or job in {"changes"}, job
    assert "--require-hashes --only-binary=:all:" in ACTION
    assert "-r requirements/ci-bootstrap.lock -r requirements/ci-dev.lock" in ACTION
    assert "pip install --no-deps --no-build-isolation -e ." in ACTION
    assert "pip check" in ACTION


@pytest.mark.parametrize("text", [CI, NIGHTLY, ACTION], ids=["ci", "nightly", "action"])
def test_actions_are_pinned_and_checkouts_keep_no_credentials(text: str) -> None:
    for action in re.findall(r"uses: (\S+)", text):
        if not action.startswith("./"):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), action
    assert text.count("actions/checkout@") == text.count("persist-credentials: false")


@pytest.mark.parametrize(("path", "docs"), [
    ("docs/branching.md", True),
    ("docs/assets/banner-dark.svg", True),
    ("CONTRIBUTING.md", True),
    (".github/CODEOWNERS", True),
    ("docs/guide.md", False),
    ("README.md", False),
    ("CHANGELOG.md", False),
    ("skills/agent-board/SKILL.md", False),
    (".github/workflows/ci.yml", False),
    ("src/agent_board/cli.py", False),
])
def test_only_documentation_no_test_reads_counts_as_docs(path: str, docs: bool) -> None:
    assert load("ci_docs_only").is_docs(path) is docs


def test_no_test_reads_a_file_that_counts_as_docs() -> None:
    # A docs-only change skips the tests, so a file they read must not count as docs.
    module = load("ci_docs_only")
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    docs = [path for path in tracked if module.is_docs(path)]
    assert docs
    tests = "\n".join(path.read_text() for path in (ROOT / "tests").rglob("*.py") if path.name != Path(__file__).name)
    for path in docs:
        assert path not in tests and Path(path).name not in tests, path


def test_a_change_to_code_is_not_docs_only(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=tmp_path,
                              check=True, capture_output=True, text=True, timeout=30).stdout.strip()

    def docs_only(base: str) -> str:
        return subprocess.run(["python3", ROOT / "scripts/ci_docs_only.py", base, "HEAD"], cwd=tmp_path,
                              check=True, capture_output=True, text=True, timeout=30).stdout.strip()

    git("init", "-q")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/branching.md").write_text("one\n")
    git("add", ".")
    git("commit", "-qm", "start")
    base = git("rev-parse", "HEAD")
    (tmp_path / "docs/branching.md").write_text("two\n")
    git("commit", "-qam", "docs")
    assert docs_only(base) == "true"
    (tmp_path / "app.py").write_text("")
    git("add", ".")
    git("commit", "-qm", "code")
    assert docs_only(base) == "false"
    assert docs_only("not-a-commit") == "false"
