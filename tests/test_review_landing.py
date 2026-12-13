"""Exact landing evidence stays scoped to the recorded close and linked repository."""

from dataclasses import replace
from pathlib import Path
import subprocess

from agent_board import store_repo
from agent_board.errors import NotGitRoot
from agent_board.web_api.review_landing import LandingEvidence, prove_landing
from conftest import init_committed_git


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, timeout=10).strip()


def _commit(repo: Path, title: str, parent: str) -> str:
    return _git(
        repo, "-c", "user.name=Board Test", "-c", "user.email=test@example.invalid",
        "commit-tree", _git(repo, "rev-parse", "HEAD^{tree}"), "-p", parent, "-m", title,
    )


def _history(tmp_path: Path) -> tuple[Path, LandingEvidence, str]:
    repo = tmp_path / "repo"
    init_committed_git(repo)
    base = _git(repo, "rev-parse", "HEAD")
    reviewed = _commit(repo, "reviewed", base)
    landed = _commit(repo, "integrated", reviewed)
    reapplied = _commit(repo, "reapplied", base)
    _git(repo, "update-ref", "refs/heads/dev", landed)
    evidence = LandingEvidence(
        git_dir=store_repo.Repository.inspect(repo).git_dir,
        branch="dev",
        verified_close=False,
        reviewed_commit=reviewed,
        merged_commit=landed,
    )
    return repo, evidence, reapplied


def test_linked_recorded_close_proves_exact_ancestry_and_fast_forward(tmp_path: Path) -> None:
    _, evidence, _ = _history(tmp_path)
    assert prove_landing(evidence) == "exact"
    assert prove_landing(replace(evidence, merged_commit=evidence.reviewed_commit)) == "exact"


def test_same_content_and_unintegrated_objects_do_not_prove_landing(tmp_path: Path) -> None:
    repo, evidence, reapplied = _history(tmp_path)
    _git(repo, "update-ref", "refs/heads/dev", reapplied)
    assert prove_landing(replace(evidence, merged_commit=reapplied)) == "unknown"
    assert prove_landing(evidence) == "unknown"


def test_verified_close_stays_historical_when_integration_ref_moves(tmp_path: Path) -> None:
    repo, evidence, reapplied = _history(tmp_path)
    _git(repo, "update-ref", "refs/heads/dev", reapplied)
    assert prove_landing(replace(evidence, verified_close=True)) == "exact"


def test_legacy_short_and_unlinked_ids_do_not_touch_git(monkeypatch) -> None:
    def unexpected(*args, **kwargs):
        raise AssertionError("ineligible evidence must not inspect Git")

    monkeypatch.setattr(store_repo, "git", unexpected)
    full = "a" * 40
    assert prove_landing(LandingEvidence(None, "dev", False, full, full)) == "unknown"
    assert prove_landing(LandingEvidence("/repo", "dev", True, full[:8], full)) == "unknown"
    assert prove_landing(LandingEvidence("/repo", "dev", True, None, full)) == "unknown"


def test_missing_commit_or_git_deadline_keeps_proof_unknown(tmp_path: Path, monkeypatch) -> None:
    _, evidence, _ = _history(tmp_path)
    assert prove_landing(replace(evidence, reviewed_commit="a" * 40)) == "unknown"

    def unavailable(*args, **kwargs):
        raise NotGitRoot()

    monkeypatch.setattr(store_repo, "git", unavailable)
    assert prove_landing(evidence) == "unknown"
