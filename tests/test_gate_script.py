"""Behaviour tests for skills/agent-board/scripts/gate.sh, run against temp git repos."""

import json
import os
import re
from pathlib import Path
import shlex
import stat
import subprocess
import textwrap
import venv

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = Path(os.environ.get("GATE_SCRIPT", ROOT / "skills" / "agent-board" / "scripts" / "gate.sh"))
REAL_CONF = ROOT / ".board" / "gate.conf"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
SENTINEL = "SENTINEL-ENV-SECRET-9f3a"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)

    def commit(self, files: dict[str, str], message: str = "c") -> str:
        write(self.path, files)
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", message)
        return git(self.path, "rev-parse", "HEAD")

    def branch(self, name: str) -> None:
        git(self.path, "checkout", "-q", "-b", name)

    def checkout(self, name: str) -> None:
        git(self.path, "checkout", "-q", name)

    def reconf(self, conf: str) -> None:
        """Change the trusted policy on the base branch and bring it into the candidate branch."""
        git(self.path, "checkout", "-q", "main")
        self.commit({".board/gate.conf": conf}, "policy")
        git(self.path, "checkout", "-q", "feature")
        git(self.path, "merge", "-q", "--no-edit", "main")

    def worktrees(self) -> int:
        return len(git(self.path, "worktree", "list").splitlines())


STEP_CONF = """\
allow = docs/build/**/{task}-*
step ok :: . :: echo fine-output
"""


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    made = Repo(tmp_path / "repo")
    made.commit({"README.md": "base\n", ".board/gate.conf": STEP_CONF})
    made.branch("feature")
    return made


def run_gate(repo: Repo, sha: str, *args: str, env: dict[str, str] | None = None, tmp: Path | None = None) -> subprocess.CompletedProcess[str]:
    scratch = tmp if tmp is not None else repo.path.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    full = {**os.environ, "TMPDIR": str(scratch), **(env or {})}
    return subprocess.run(["bash", str(GATE), sha, *args], cwd=repo.path, capture_output=True, text=True, env=full, timeout=120)


def test_passing_gate_exits_zero_and_prints_summary(repo: Repo) -> None:
    sha = repo.commit({"src/a.txt": "x\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS" in done.stdout and "ok" in done.stdout
    assert sha in done.stdout


def test_failing_step_fails_the_gate_with_exit_code_and_last_lines(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "step boom :: . :: bash -c 'printf \"line1\\nline2\\nthe-reason\\n\"; exit 3'\nstep later :: . :: echo still-ran\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 1
    assert "FAIL boom" in done.stdout and "exit 3" in done.stdout
    assert "the-reason" in done.stdout
    assert "later" in done.stdout  # later steps still run and are reported


def test_step_runs_in_its_directory_inside_the_worktree(repo: Repo) -> None:
    repo.reconf("step where :: sub :: test -f marker.txt\n")
    sha = repo.commit({"sub/marker.txt": "m\n"})
    assert run_gate(repo, sha).returncode == 0


def test_skip_option_marks_the_gate_partial(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "step boom :: . :: false\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--skip", "boom")
    assert done.returncode == 1 and "GATE PARTIAL" in done.stdout
    assert "SKIP" in done.stdout


def test_throwaway_worktree_is_removed_after_pass_and_after_failure(repo: Repo, tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    sha = repo.commit({"a": "1\n"})
    assert run_gate(repo, sha, tmp=scratch).returncode == 0
    assert repo.worktrees() == 1 and list(scratch.iterdir()) == []
    repo.reconf(STEP_CONF + "step boom :: . :: false\n")
    bad = repo.commit({"b": "1\n"})
    assert run_gate(repo, bad, tmp=scratch).returncode == 1
    assert repo.worktrees() == 1 and list(scratch.iterdir()) == []


def test_base_is_merged_before_the_steps_run(repo: Repo) -> None:
    repo.commit({"feature.txt": "f\n"})
    repo.checkout("main")
    repo.commit({"base-only.txt": "b\n", ".board/gate.conf": "step both :: . :: bash -c 'test -f base-only.txt && test -f feature.txt'\n"})
    repo.checkout("feature")
    sha = git(repo.path, "rev-parse", "HEAD")
    done = run_gate(repo, sha)
    assert done.returncode == 0, done.stdout


def test_merge_conflict_with_base_fails_the_gate(repo: Repo) -> None:
    repo.commit({"shared.txt": "feature\n"})
    repo.checkout("main")
    repo.commit({"shared.txt": "main\n"})
    repo.checkout("feature")
    sha = git(repo.path, "rev-parse", "HEAD")
    done = run_gate(repo, sha)
    assert done.returncode == 1
    assert "merge" in done.stdout and "FAIL" in done.stdout
    assert repo.worktrees() == 1


def test_base_option_chooses_the_base_and_its_policy(repo: Repo) -> None:
    repo.checkout("main")
    git(repo.path, "checkout", "-q", "-b", "trunk")
    repo.commit({"only-trunk.txt": "t\n", ".board/gate.conf": "step needs :: . :: test -f only-trunk.txt\n"})
    repo.checkout("feature")
    sha = repo.commit({"x": "1\n"})
    assert run_gate(repo, sha).returncode == 0  # default base main: its policy is the ok step
    done = run_gate(repo, sha, "--base", "trunk")
    assert done.returncode == 0 and "needs" in done.stdout


# ---- the candidate is not trusted

def test_policy_comes_from_the_base_not_the_candidate(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "step must-pass :: . :: false\n")
    sha = repo.commit({".board/gate.conf": "step ok :: . :: true\n"})  # candidate deletes the failing check
    done = run_gate(repo, sha)
    assert done.returncode == 1
    assert "FAIL must-pass" in done.stdout


@pytest.mark.parametrize("path", [".board/gate.conf", "skills/agent-board/scripts/gate.sh"])
def test_a_change_to_the_gate_itself_needs_the_lead(repo: Repo, path: str) -> None:
    sha = repo.commit({path: "# changed\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 1
    assert "lead review required" in done.stdout and path in done.stdout


def test_protect_lines_add_paths_that_need_the_lead(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "protect = .github/workflows/*\n")
    sha = repo.commit({".github/workflows/ci.yml": "x\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 1 and "lead review required" in done.stdout


def test_missing_policy_on_base_cannot_be_replaced(tmp_path: Path) -> None:
    bare = Repo(tmp_path / "bare")
    bare.commit({"README.md": "x\n"})
    bare.branch("feature")
    sha = bare.commit({"a": "1\n"})
    assert run_gate(bare, sha).returncode == 2
    trusted = tmp_path / "trusted.conf"
    trusted.write_text("step ok :: . :: true\n")
    assert run_gate(bare, sha, "--config", str(trusted)).returncode == 2


def test_steps_are_argv_not_shell(repo: Repo) -> None:
    repo.reconf("step inject :: . :: echo hi; touch pwned\nstep pipe :: . :: false | cat\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 1
    assert "FAIL pipe" in done.stdout  # `false | cat` is the argv of false, not a pipeline that ends in cat
    assert "PASS inject" in done.stdout
    assert not any(repo.path.parent.rglob("pwned"))


@pytest.mark.parametrize("line", [
    "step empty :: . :: ",
    "step escape :: ../outside :: true",
    "step absolute :: /tmp :: true",
    "step bad name :: . :: true",
    "step :: . :: true",
    "nonsense line",
])
def test_a_bad_policy_is_a_usage_error_and_the_line_is_not_echoed(repo: Repo, line: str) -> None:
    repo.reconf(line + "\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 2
    assert (line.strip() not in done.stdout and line.strip() not in done.stderr) or line.strip() == ""


def test_steps_do_not_inherit_the_callers_environment(repo: Repo) -> None:
    repo.reconf("step clean :: . :: bash -c 'test -z \"$SECRET_FROM_CALLER\" && test \"$HOME\" != \"$REAL_HOME\"'\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, env={"SECRET_FROM_CALLER": "s3cret", "REAL_HOME": os.environ.get("HOME", "")})
    assert done.returncode == 0, done.stdout


def test_gate_pass_env_lists_what_a_step_may_see(repo: Repo) -> None:
    repo.reconf("step seen :: . :: bash -c 'test \"$ALLOWED_VAR\" = yes'\n")
    sha = repo.commit({"a": "1\n"})
    assert run_gate(repo, sha, env={"ALLOWED_VAR": "yes"}).returncode == 1
    assert run_gate(repo, sha, env={"ALLOWED_VAR": "yes", "GATE_PASS_ENV": "ALLOWED_VAR"}).returncode == 0


def test_env_words_before_the_command_are_environment(repo: Repo) -> None:
    repo.reconf("step e :: . :: FOO=bar bash -c 'test \"$FOO\" = bar'\n")
    sha = repo.commit({"a": "1\n"})
    assert run_gate(repo, sha).returncode == 0


@pytest.mark.parametrize("inline", [True, False], ids=["policy", "pass-env"])
def test_pytest_step_imports_candidate_sources_from_any_directory(repo: Repo, tmp_path: Path, inline: bool) -> None:
    virtualenv = tmp_path / "venv"
    venv.create(virtualenv, symlinks=True)
    python = virtualenv / "bin" / "python"
    site = Path(subprocess.check_output(
        [python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
    ).strip())
    # Share the existing pytest dependencies and install a local stand-in for the stale build.
    write(site, {
        "agent_board/__init__.py": "BUILD = 'installed'\n",
        "pytest.pth": f"{Path(pytest.__file__).resolve().parents[1]}\n",
    })
    absolute = tmp_path / "absolute sources"
    write(absolute, {"absolute_module.py": "VALUE = 'absolute'\n"})
    pythonpath = f"src:more sources:{absolute}:"
    assignment = f"PYTHONPATH={shlex.quote(pythonpath)} " if inline else ""
    repo.reconf(f"step pytest :: checks :: {assignment}PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ${{GATE_PY}} -m pytest -q\n")
    sha = repo.commit({
        "src/agent_board/__init__.py": "BUILD = 'candidate'\n",
        "more sources/extra_module.py": "VALUE = 'relative'\n",
        "root_module.py": "VALUE = 'root'\n",
        "checks/test_build.py": textwrap.dedent('''\
            import subprocess
            import sys

            import agent_board

            def test_build(tmp_path):
                assert agent_board.BUILD == "candidate"
                command = (
                    "import agent_board, extra_module, absolute_module, root_module; "
                    "print(agent_board.BUILD, extra_module.VALUE, absolute_module.VALUE, root_module.VALUE)"
                )
                output = subprocess.check_output([sys.executable, "-c", command], cwd=tmp_path, text=True)
                assert output.strip() == "candidate relative absolute root"
        '''),
    })
    env = {"GATE_PY": str(python), "GATE_PASS_ENV": "PYTHONPATH", "PYTHONPATH": "unused" if inline else pythonpath}
    done = run_gate(repo, sha, env=env)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_step_directory_symlink_cannot_leave_the_checkout(repo: Repo, tmp_path: Path) -> None:
    repo.reconf("step out :: link :: true\n")
    (tmp_path / "outside").mkdir()
    link = repo.path / "link"
    link.symlink_to(tmp_path / "outside")
    git(repo.path, "add", "-A")
    git(repo.path, "commit", "-q", "-m", "link")
    sha = git(repo.path, "rev-parse", "HEAD")
    done = run_gate(repo, sha)
    assert done.returncode == 1 and "escapes" in done.stdout


# ---- rules

BAD = {
    "style-linebreak": ("web-v2/src/ui/Bad.tsx", "const A = () => <div style=\n{colors}/>;"),
    "jsx-one-line": ("web-v2/src/ui/Bad.tsx", "const A = () => <div style={colors}/>;"),
    "css-upper": ("web-v2/src/ui/bad.css", ".card { BORDER-LEFT: 4px solid red; }"),
    "fixture-multiline": ("web-v2/src/ui/Bad.tsx", "import(\n'./fixture-workspace'\n)"),
    "fixture-extension": ("web-v2/src/ui/Bad.tsx", "import './fixture-workspace.ts'"),
    "dotenv-loader": ("src/read.py", "from dotenv import load_dotenv"),
    "history-optional": ("web-v2/src/ui/Nav.ts", "window.history?.replaceState(null, '', '/x');"),
    "inner-html": ("web-v2/src/ui/Bad.tsx", "export const A = () => <div dangerouslySetInnerHTML={{__html: x}} />;\n"),
    "tsx-style": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div style={{color: "red"}} />;\n'),
    "tsx-style-spaced": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div style = {{color: "red"}} />;\n'),
    "stripe-class": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div className="border-l-4" />;\n'),
    "stripe-arbitrary": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div className="border-l-[3px]" />;\n'),
    "stripe-color-class": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div className="border-l border-l-red-500" />;\n'),
    "stripe-accent-class": ("web-v2/src/ui/Bad.tsx", 'export const A = () => <div className="border-l border-l-[var(--accent)]" />;\n'),
    "stripe-css": ("web-v2/src/ui/bad.css", ".card { border-left: 3px solid red; }\n"),
    "stripe-wide-neutral": ("web-v2/src/ui/bad.css", ".card { border-left: 2px solid var(--hair); }\n"),
    "stripe-one-pixel-accent": ("web-v2/src/ui/bad.css", ".card { border-left: 1px solid var(--accent); }\n"),
    "stripe-case-sensitive-token": ("web-v2/src/ui/bad.css", ".card { border-left: 1px solid var(--Hair); }\n"),
    "push-state": ("web-v2/src/ui/Nav.ts", "export const go = () => history.pushState({}, '', '/x');\n"),
    "replace-state": ("web-v2/src/ui/Nav.ts", "export const go = () => history.replaceState({}, '', '/x');\n"),
    "bracket-state": ("web-v2/src/ui/Nav.ts", "export const go = () => history['replaceState']({}, '', '/x');\n"),
    "fixture-import": ("web-v2/src/ui/Page.tsx", "import { fx } from '../fixture-workspace';\n"),
    "fixture-in-prefixed-file": ("web-v2/src/ui/fixture-workspace-helper.ts", "import { fx } from './fixture-workspace';\n"),
    "fixture-dynamic": ("web-v2/src/ui/Page.tsx", "const m = await import('../fixture-workspace');\n"),
    "env-read": ("src/agent_board/leak.py", "text = open('.env').read()\n"),
    "env-variant": ("src/agent_board/leak.py", "text = open('.env.local').read()\n"),
}

OK = {
    "inner-help": ("web-v2/src/ui/Ok.tsx", 'const help = "Avoid dangerouslySetInnerHTML";'),
    "style-help": ("web-v2/src/ui/Ok.tsx", 'export const help = "use style={value}";'),
    "css-reset": ("web-v2/src/ui/ok.css", ".card { border-left: none; }"),
    "css-zero": ("web-v2/src/ui/ok.css", ".card { border-left: 0; }"),
    "css-hairline": ("web-v2/src/ui/ok.css", ".card { border-left: 1px solid var(--hair); }"),
    "class-hairline": ("web-v2/src/ui/Ok.tsx", 'export const A = () => <div className="border-l border-l-[var(--hair)]" />;'),
    "local-state": ("web-v2/src/ui/ok.ts", "const local = { pushState: 0 };"),
    "fixture-neighbor": ("web-v2/src/ui/ok.ts", "import './fixture-workspace-icons';"),
    "env-help": ("src/help.py", 'help_text = "Set up without dotenv"'),
    "path-policy": ("src/agent_board/path_policy.py", 'blocked_part = ".env"\n'),
    "comment-inner-html": ("web-v2/src/ui/Ok.tsx", "// never use dangerouslySetInnerHTML here\nexport const A = () => <div>{/* dangerouslySetInnerHTML */}</div>;\n"),
    "data-style": ("web-v2/src/ui/Ok.tsx", 'export const A = () => <div data-style="x" />;\n'),
    "style-variable": ("web-v2/src/ui/Ok.tsx", "const style = { a: 1 };\nexport const A = () => <div>{style.a}</div>;\n"),
    "comment-stripe": ("web-v2/src/ui/ok.css", "/* we avoid border-left stripes */\n.card { border: 1px solid; }\n"),
    "comment-state": ("web-v2/src/ui/Ok.ts", "// the router owns history.pushState\nexport const x = 1;\n"),
    "router-state": ("web-v2/src/app/router.tsx", "export const go = () => history.pushState({}, '', '/x');\n"),
    "test-state": ("web-v2/src/ui/Page.test.tsx", "window.history.replaceState(null, '', '/');\n"),
    "fixture-label": ("web-v2/src/ui/Ok.tsx", 'export const label = "fixture-workspace";\n'),
    "fixture-test-import": ("web-v2/src/ui/Page.test.tsx", "import { fx } from '../fixture-workspace';\n"),
    "comment-dotenv": ("src/agent_board/ok.py", "# dotenv tooling is not used here\nx = 1\n"),
    "url-in-string": ("web-v2/src/ui/Ok.ts", "export const u = 'http://example.test/a'; // fine\n"),
    "border-top": ("web-v2/src/ui/Ok.tsx", 'export const A = () => <div className="border-t-2" />;\n'),
}


@pytest.fixture
def real_repo(repo: Repo) -> Repo:
    rules = "".join(line + "\n" for line in REAL_CONF.read_text().splitlines() if line.startswith(("grep ", "allow ")))
    repo.reconf(rules)
    return repo


@pytest.mark.parametrize("name", sorted(BAD))
def test_each_rule_grep_catches_a_violation(real_repo: Repo, name: str) -> None:
    path, text = BAD[name]
    sha = real_repo.commit({path: text})
    done = run_gate(real_repo, sha)
    assert done.returncode == 1, done.stdout
    assert "FAIL grep:" in done.stdout and path in done.stdout


@pytest.mark.parametrize("name", sorted(OK))
def test_rule_greps_tolerate_harmless_source(real_repo: Repo, name: str) -> None:
    path, text = OK[name]
    sha = real_repo.commit({path: text})
    done = run_gate(real_repo, sha)
    assert done.returncode == 0, done.stdout


def test_grep_never_prints_dotenv_content(repo: Repo) -> None:
    repo.reconf("grep secret :: dangerou[s]= :: ::\n")
    sha = repo.commit({".env": f"dangerous={SENTINEL}\n", "web/.env.local": f"dangerous={SENTINEL}\n"})
    done = run_gate(repo, sha)
    assert done.returncode == 0, done.stdout
    assert SENTINEL not in done.stdout + done.stderr


def test_a_dotenv_config_path_is_refused(repo: Repo, tmp_path: Path) -> None:
    secret = tmp_path / ".env.gate"
    secret.write_text(f"{SENTINEL}\n")
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--config", str(secret))
    assert done.returncode == 2 and SENTINEL not in done.stdout + done.stderr


def test_gate_script_never_names_a_dotenv_read() -> None:
    text = GATE.read_text()
    assert "cat .env" not in text and "source .env" not in text and ". .env" not in text


# ---- ownership

def test_ownership_fails_when_the_diff_touches_a_file_outside_the_owned_set(repo: Repo) -> None:
    sha = repo.commit({"src/mine.py": "1\n", "src/not_mine.py": "2\n"})
    done = run_gate(repo, sha, "--owned", "src/mine.py")
    assert done.returncode == 1
    assert "ownership" in done.stdout and "src/not_mine.py" in done.stdout


def test_ownership_accepts_files_dirs_globs_and_allowances(repo: Repo) -> None:
    sha = repo.commit({
        "src/one.py": "1\n", "pkg/deep/two.py": "2\n", "tests/test_gate_x.py": "3\n",
        "docs/build/round-3/T95-report.md": "r\n",
    })
    done = run_gate(repo, sha, "--owned", "src/one.py", "--owned", "pkg/", "--owned", "tests/test_gate_*.py")
    assert done.returncode == 1  # {task} is empty without --task, so the report is not allowed
    assert "docs/build/round-3/T95-report.md" in done.stdout


def _fake_board(tmp_path: Path, owned: list[str], *, down: bool = False) -> Path:
    log = tmp_path / "board.log"
    script = tmp_path / "board"
    reply = json.dumps({"task_id": "T7", "owned_files": owned})
    body = "exit 7\n" if down else f"case \"$*\" in *' handoff '*) printf '%s\\n' '{reply}';; esac\n"
    script.write_text("#!/usr/bin/env bash\n" f"printf '%s\\n' \"$*\" >> {log}\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _handoff_gate(repo: Repo, sha: str, response: bytes, task: str = "T7") -> subprocess.CompletedProcess[str]:
    directory = repo.path.parent
    (directory / "reply").write_bytes(response)
    board = directory / "board"
    board.write_text('#!/bin/sh\ncat "$(dirname "$0")/reply"\n')
    board.chmod(0o755)
    return run_gate(repo, sha, "--rules-only", "--task", task, env={"BOARD_BIN": str(board)})


def _reply(owned: object, task: str = "T7") -> bytes:
    return json.dumps({"task_id": task, "owned_files": owned}).encode()


@pytest.mark.parametrize("response", [
    b'{"owned_files":["a"]}',
    _reply(["a"], task="T8"),
    b'{"task_id":7,"owned_files":["a"]}',
    b'{"task_id":"T7"}',
    b'["T7", ["a"]]',
    _reply(None),
    _reply("a"),
    _reply({"a": True}),
    _reply(["a", 3]),
    _reply(["a", False]),
    _reply(["a", None]),
    _reply(["a", ["b"]]),
    _reply(["a", ""]),
    _reply(["a", "/b"]),
    _reply(["a", "b/../c"]),
    _reply(["a", "b\0c"]),
    _reply(["a", "\ud800"]),
    b'{"task_id":"T7","owned_files":["a\x00"]}',
    b'{"task_id":"T7","owned_files":["a"],"extra":"\xff"}',
    b'{"task_id":"T8","task_id":"T7","owned_files":["a"]}',
    b'{"task_id":"T7","owned_files":[],"owned_files":["a"]}',
    b'{"task_id":"T7","owned_files":["a"],"extra":NaN}',
    b'{"task_id":"T7","owned_files":["a"]} trailing',
    pytest.param(_reply(["a"] * 51), id="too-many"),
    pytest.param(_reply(["a", "ø" * 513]), id="long-path"),
    pytest.param(_reply(["a", "b/" * 64 + "c"]), id="deep-path"),
    pytest.param(_reply(["a"] + [f"{i:02d}" + "b" * 1022 for i in range(16)]), id="large-list"),
])
def test_invalid_handoff_refuses_entire_ownership_list(repo: Repo, response: bytes) -> None:
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, response)
    assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert "changed outside" not in done.stdout


@pytest.mark.parametrize("task", ["", "7", "T0", "T01", "T*", "T9223372036854775808"])
def test_invalid_task_id_cannot_select_ownership(repo: Repo, task: str) -> None:
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, _reply(["a"], task), task)
    assert done.returncode == 2


@pytest.mark.parametrize(("declared", "changed", "passes"), [
    ("a\nb", "a\nb", True), ("a\nb", "a", False), ("a\nb", "b", False),
    (" a\t'\\\n", " a\t'\\\n", True),
    ("src/[ab]*?", "src/[ab]*?", True), ("src/[ab]*?", "src/abc", False),
    ("pkg/", "pkg/sub/f", True), ("pkg", "pkg/sub/f", True), ("pkg", "pkg2/f", False),
])
def test_handoff_ownership_matches_literal_paths(repo: Repo, declared: str, changed: str, passes: bool) -> None:
    sha = repo.commit({changed: "content"})
    done = _handoff_gate(repo, sha, _reply([declared]))
    assert done.returncode == (0 if passes else 1), done.stdout


def test_handoff_ownership_requires_both_rename_paths(repo: Repo) -> None:
    source, target = "README.md", "moved\nfile"
    git(repo.path, "mv", source, target)
    sha = repo.commit({})
    for files in ([target], [source]):
        done = _handoff_gate(repo, sha, _reply(files))
        assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert _handoff_gate(repo, sha, _reply([source, target])).returncode == 0


def test_handoff_with_the_largest_task_id_is_valid(repo: Repo) -> None:
    task = "T9223372036854775807"
    sha = repo.commit({"a": "content"})
    assert _handoff_gate(repo, sha, _reply(["a"], task), task).returncode == 0


def test_valid_handoff_output_requires_board_success(repo: Repo, tmp_path: Path) -> None:
    fake = _fake_board(tmp_path, ["a"])
    with fake.open("a") as file:
        file.write("exit 1\n")
    sha = repo.commit({"a": "content"})
    done = run_gate(repo, sha, "--rules-only", "--task", "T7", env={"BOARD_BIN": str(fake)})
    assert done.returncode == 1 and "FAIL ownership" in done.stdout


def test_explicit_owned_globs_still_match(repo: Repo) -> None:
    sha = repo.commit({"tests/example.py": "content"})
    assert run_gate(repo, sha, "--rules-only", "--owned", "tests/*.py").returncode == 0


def test_owned_files_come_from_the_board_handoff_when_a_task_is_named(repo: Repo, tmp_path: Path) -> None:
    fake = _fake_board(tmp_path, ["src/mine.py", "docs/build/r/"])
    sha = repo.commit({"src/mine.py": "1\n", "src/other.py": "2\n", "docs/build/r/T7-report.md": "r\n"})
    done = run_gate(repo, sha, "--task", "T7", "--as", "me@h", env={"BOARD_BIN": str(fake)})
    assert done.returncode == 1 and "src/other.py" in done.stdout
    assert "T7-report" not in done.stdout.split("changed outside")[-1]
    calls = (tmp_path / "board.log").read_text()
    assert "--json handoff T7" in calls and "--as me@h" in calls


def test_owned_override_is_refused_when_a_task_is_named(repo: Repo, tmp_path: Path) -> None:
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--task", "T7", "--owned", "a", env={"BOARD_BIN": str(_fake_board(tmp_path, ["a"]))})
    assert done.returncode == 2


def test_board_unreachable_for_ownership_fails_closed(repo: Repo, tmp_path: Path) -> None:
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--task", "T7", env={"BOARD_BIN": str(_fake_board(tmp_path, ["a"], down=True))})
    assert done.returncode == 1 and "FAIL ownership" in done.stdout


def test_an_empty_owned_list_fails_closed(repo: Repo, tmp_path: Path) -> None:
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--task", "T7", env={"BOARD_BIN": str(_fake_board(tmp_path, []))})
    assert done.returncode == 1 and "no owned files" in done.stdout


def _grant_reply(owned: list[str], grants: object, task: str = "T7") -> bytes:
    return json.dumps({"task_id": task, "owned_files": owned, "grants": grants}).encode()


def test_a_grant_path_is_accepted_when_the_owned_list_does_not_name_it(repo: Repo) -> None:
    sha = repo.commit({"src/extra.py": "1\n"})
    done = _handoff_gate(repo, sha, _grant_reply(["src/mine.py"], ["src/extra.py"]))
    assert done.returncode == 0, done.stdout


def test_grant_paths_are_literal(repo: Repo) -> None:
    exact = "src/[ab]*?"
    reply = _grant_reply(["src/mine.py"], [exact])
    assert _handoff_gate(repo, repo.commit({exact: "content"}), reply).returncode == 0
    refused = _handoff_gate(repo, repo.commit({"src/abc": "content"}), reply)
    assert refused.returncode == 1 and "FAIL ownership" in refused.stdout


def test_invalid_grants_refuse_the_whole_ownership_check(repo: Repo) -> None:
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, _grant_reply(["a"], "/etc/passwd"))
    assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert "changed outside" not in done.stdout


def test_fifty_one_grant_paths_are_refused(repo: Repo) -> None:
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, _grant_reply(["a"], [f"g/{i}.py" for i in range(51)]))
    assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert "changed outside" not in done.stdout


def test_owned_files_plus_grants_over_fifty_unique_paths_are_refused(repo: Repo) -> None:
    sha = repo.commit({"a": "content"})
    reply = _grant_reply([f"o/{i}.py" for i in range(40)], [f"g/{i}.py" for i in range(20)])
    done = _handoff_gate(repo, sha, reply)
    assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert "changed outside" not in done.stdout


def _long_path(index: int) -> str:
    # About 1 KiB per path; the gate checks only the reply, so no such file is created.
    return f"g{index}/" + "/".join(["x" * 250] * 3 + ["y" * 240])


def test_grants_repeated_in_the_owned_list_count_once_toward_the_byte_cap(repo: Repo) -> None:
    paths = [_long_path(i) for i in range(9)]
    assert 8 * 1024 < sum(len(path.encode()) for path in paths) < 16 * 1024 < 2 * sum(len(path.encode()) for path in paths)
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, _grant_reply(["a", *paths], paths))
    assert done.returncode == 0, done.stdout


def test_unique_paths_over_the_byte_cap_are_still_refused(repo: Repo) -> None:
    paths = [_long_path(i) for i in range(17)]
    assert sum(len(path.encode()) for path in paths) > 16 * 1024
    sha = repo.commit({"a": "content"})
    done = _handoff_gate(repo, sha, _grant_reply(["a", *paths[:9]], paths[9:]))
    assert done.returncode == 1 and "FAIL ownership" in done.stdout
    assert "changed outside" not in done.stdout


def test_a_rename_out_of_an_unowned_file_counts_as_touching_the_source(repo: Repo) -> None:
    repo.checkout("main")
    repo.commit({"secret/unowned.py": "line one\nline two\nline three\nline four\n"})
    repo.checkout("feature")
    git(repo.path, "merge", "-q", "--no-edit", "main")
    (repo.path / "mine").mkdir(exist_ok=True)
    git(repo.path, "mv", "secret/unowned.py", "mine/moved.py")
    git(repo.path, "commit", "-q", "-m", "move")
    sha = git(repo.path, "rev-parse", "HEAD")
    done = run_gate(repo, sha, "--owned", "mine/")
    assert done.returncode == 1 and "secret/unowned.py" in done.stdout


def test_paths_with_spaces_and_newlines_are_checked_exactly(repo: Repo) -> None:
    sha = repo.commit({"mine/ok file.txt": "1\n", "other/weird\nname.txt": "2\n"})
    done = run_gate(repo, sha, "--owned", "mine/")
    assert done.returncode == 1 and "other/weird" in done.stdout


def test_a_failed_diff_enumeration_is_an_error_not_an_empty_diff(repo: Repo, tmp_path: Path) -> None:
    # a shim git that fails the name-only diff
    real = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "git"
    shim.write_text(f'#!/usr/bin/env bash\nfor a in "$@"; do [[ "$a" == --name-only ]] && exit 9; done\nexec {real} "$@"\n')
    shim.chmod(0o755)
    sha = repo.commit({"src/not_mine.py": "2\n"})
    done = run_gate(repo, sha, "--owned", "src/mine.py", env={"PATH": f"{shim_dir}:{os.environ['PATH']}"})
    assert done.returncode == 1 and "FAIL ownership" in done.stdout


def test_task_allowances_cover_the_tasks_own_report_only(repo: Repo, tmp_path: Path) -> None:
    fake = _fake_board(tmp_path, ["src/mine.py"])
    sha = repo.commit({"src/mine.py": "1\n", "docs/build/round-3/T7-report.md": "r\n"})
    assert run_gate(repo, sha, "--task", "T7", env={"BOARD_BIN": str(fake)}).returncode == 0
    other = repo.commit({"docs/build/round-3/T8-report.md": "r\n"})
    assert run_gate(repo, other, "--task", "T7", env={"BOARD_BIN": str(fake)}).returncode == 1


def test_post_option_posts_the_summary_with_the_sha(repo: Repo, tmp_path: Path) -> None:
    fake = _fake_board(tmp_path, ["a"])
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--task", "T7", "--post", "--as", "me@h", env={"BOARD_BIN": str(fake)})
    assert done.returncode == 0, done.stdout
    posted = [line for line in (tmp_path / "board.log").read_text().splitlines() if " post " in line]
    assert len(posted) == 1
    assert "--as me@h" in posted[0] and "T7" in posted[0] and sha in posted[0] and "PASS" in posted[0]


def test_a_failed_post_makes_the_gate_fail(repo: Repo, tmp_path: Path) -> None:
    fake = tmp_path / "board"
    fake.write_text("#!/usr/bin/env bash\ncase \"$*\" in *handoff*) echo '{\"task_id\":\"T7\",\"owned_files\": [\"a\"]}';; *) exit 4;; esac\n")
    fake.chmod(0o755)
    sha = repo.commit({"a": "1\n"})
    done = run_gate(repo, sha, "--task", "T7", "--post", env={"BOARD_BIN": str(fake)})
    assert done.returncode == 1 and "not delivered" in done.stdout


def test_rules_only_skips_every_step_but_still_runs_the_greps(real_repo: Repo) -> None:
    conf = (real_repo.path / ".board" / "gate.conf").read_text() + "step boom :: . :: false\n"
    real_repo.reconf(conf)
    clean = real_repo.commit({"x": "1\n"})
    assert run_gate(real_repo, clean).returncode == 1
    assert run_gate(real_repo, clean, "--rules-only").returncode == 0
    path, text = BAD["inner-html"]
    bad = real_repo.commit({path: text})
    assert run_gate(real_repo, bad, "--rules-only").returncode == 1


def test_term_during_a_step_cleans_up_promptly(repo: Repo, tmp_path: Path) -> None:
    import signal
    import time

    repo.reconf("step slow :: . :: sleep 30\n")
    sha = repo.commit({"a": "1\n"})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    proc = subprocess.Popen(["bash", str(GATE), sha], cwd=repo.path, env={**os.environ, "TMPDIR": str(scratch)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any(scratch.iterdir()):
        time.sleep(0.05)
    time.sleep(1.0)
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)
    assert list(scratch.iterdir()) == [] and repo.worktrees() == 1


def test_usage_error_for_a_missing_sha(repo: Repo) -> None:
    done = subprocess.run(["bash", str(GATE)], cwd=repo.path, capture_output=True, text=True)
    assert done.returncode == 2
    assert run_gate(repo, "0" * 40).returncode == 2


@pytest.mark.parametrize("policy", ["# setup", "grep name :: :: *.py ::", "grep name :: bad", "allow = "])
def test_incomplete_policy_fails(repo: Repo, policy: str) -> None:
    repo.reconf(policy + "\n")
    assert run_gate(repo, repo.commit({"a":"a"})).returncode != 0


def test_protected_directory_includes_descendants(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "protect = docs/private/\n")
    done = run_gate(repo, repo.commit({"docs/private/notes.md":"notes"}))
    assert done.returncode == 1 and "lead review required" in done.stdout


def test_rules_only_identifies_both_commits_and_scope(repo: Repo) -> None:
    repo.reconf(STEP_CONF + "grep note :: forbidden :: *.txt ::\n")
    sha = repo.commit({"a.txt":"ordinary"})
    base = git(repo.path, "rev-parse", "main")
    done = run_gate(repo, sha, "--rules-only")
    assert done.returncode == 0 and sha in done.stdout and f"base={base}" in done.stdout and "mode=rules-only" in done.stdout


def test_rules_scan_before_generated_output(repo: Repo) -> None:
    repo.reconf("step generate :: . :: cp template.txt result.txt\ngrep note :: missing :: result.txt ::\n")
    done = run_gate(repo, repo.commit({"template.txt":"generated", "result.txt":"missing"}))
    assert done.returncode == 1 and "FAIL grep:note" in done.stdout


def ci_rules(repo: Repo, base: str, head: str) -> subprocess.CompletedProcess[str]:
    job = (ROOT / ".github/workflows/ci.yml").read_text().split("  gate-rules:\n")[1]
    # Stop at the next job, or the script would run the lines of the jobs after it.
    job = re.split(r"\n(?=  \S)", job)[0]
    command = textwrap.dedent(job.split("        run: |\n")[1])
    env = {**os.environ, "BASE_SHA": base, "CANDIDATE_SHA": head, "TMPDIR": str(repo.path.parent)}
    return subprocess.run(["bash","-eu","-c", command], cwd=repo.path, capture_output=True, text=True, env=env, timeout=30)


def test_ci_rules_check_the_pr_head_using_event_base(repo: Repo) -> None:
    repo.checkout("main")
    base = repo.commit({"skills/agent-board/scripts/gate.sh": GATE.read_text(),
                        ".board/gate.conf": "step slow :: . :: false\ngrep note :: missing :: result.txt ::\n"})
    repo.branch("pull")
    ok = repo.commit({"result.txt":"ok"})
    bad = repo.commit({"result.txt":"missing"})
    assert ci_rules(repo, base, ok).returncode == 0
    done = ci_rules(repo, base, bad)
    assert done.returncode == 1 and "FAIL grep:note" in done.stdout and bad in done.stdout


def test_ci_rules_bootstrap_notice_requires_present_event_commits(repo: Repo) -> None:
    base = git(repo.path, "rev-parse", "main")
    sha = repo.commit({"a": "ok"})
    done = ci_rules(repo, base, sha)
    assert done.returncode == 0 and "::notice::" in done.stdout
    assert ci_rules(repo, "f" * 40, sha).returncode != 0
    assert ci_rules(repo, base, "0" * 40).returncode != 0


def test_ci_bootstrap_exemption_ends_after_installation(repo: Repo) -> None:
    repo.checkout("main")
    script = "skills/agent-board/scripts/gate.sh"
    repo.commit({script: "# installed\n"})
    git(repo.path, "rm", script)
    base = repo.commit({})
    repo.branch("pull")
    head = repo.commit({"a": "ok"})
    done = ci_rules(repo, base, head)
    assert done.returncode != 0 and "::notice::" not in done.stdout
