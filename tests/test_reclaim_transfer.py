"""Claim transfer through the real CLI and Unix routes using disposable linked Git checkouts."""

import json
from pathlib import Path

import pytest

from agent_board import store_repo
from agent_board.store import LEASE_SECONDS
from conftest import BUILDER, COORDINATOR, REPLACEMENT
from helpers_server import http_board  # noqa: F401
from test_join_cli import invoke
from test_store_repo import git


def _commit(checkout, message):
    git(
        checkout, "-c", "user.name=Transfer Test", "-c", "user.email=transfer@example.invalid",
        "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", message,
    )
    return git(checkout, "rev-parse", "HEAD")


@pytest.fixture
def transfer(http_board):
    task, claim = http_board.start()
    source = Path(http_board.claim_body(task)["worktree"])
    target = http_board.replacement
    original = _commit(source, "Original builder progress")
    (source / "uncommitted.txt").write_text("Original builder's uncommitted notes\n")
    http_board.clock.advance(LEASE_SECONDS + 1)
    thread = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=COORDINATOR)
    assert thread["events"][-1]["type"] == "state.stale"
    return http_board, task, claim, thread["events"][-1]["id"], source, original, target


def _source_snapshot(source):
    return (
        git(source, "rev-parse", "--verify", "HEAD^{commit}"),
        git(source, "status", "--porcelain"),
        (source / "uncommitted.txt").read_bytes(),
    )


def _post(board, task, claim, cause, target, base, **extra):
    return board.call(
        "POST", f"/tasks/{task}/takeover", as_agent=REPLACEMENT,
        body={"worktree": str(target), "from_claim": claim, "cause": cause, "base": base, **extra},
    )


def _takeover_cli(board, task, claim, cause, target, base):
    selector = board.tokens[REPLACEMENT].split(".", 1)[0]
    return invoke(
        "--json", "takeover", task, "--worktree", str(target), "--from", claim, "--cause", cause,
        "--base", base, cwd=board.repo, identity=selector,
    )


@pytest.mark.parametrize("entry", ["cli", "unix"])
def test_takeover_accepts_a_descendant_checkout_and_preserves_the_source(transfer, entry):
    board, task, claim, cause, source, original, target = transfer
    before = _source_snapshot(source)
    git(target, "checkout", "-q", "--detach", original)
    (target / "integrated.txt").write_text("New base includes the stale builder's commit.\n")
    git(target, "add", "integrated.txt")
    proposed = _commit(target, "New base")
    assert proposed != original
    git(target, "merge-base", "--is-ancestor", original, proposed)

    if entry == "cli":
        reply = _takeover_cli(board, task, claim, cause, target, original)
        assert reply.returncode == 0, reply.stderr
        acquired = json.loads(reply.stdout)
    else:
        reply = _post(board, task, claim, cause, target, original, target_head=proposed)
        assert reply.status == 200, reply.data
        acquired = reply.data
        replay = _post(board, task, claim, cause, target, original, target_head=proposed)
        assert (replay.status, replay.data) == (200, acquired)
        changed = _post(board, task, claim, cause, target, original, target_head=original)
        assert changed.data.get("error") == "cause_reused"

    assert acquired["id"] != claim
    assert acquired["agent"] == REPLACEMENT
    assert acquired["worktree"] == str(target)
    assert git(target, "rev-parse", "HEAD") == proposed
    assert _source_snapshot(source) == before
    thread = board.ok("GET", f"/tasks/{task}/thread", as_agent=COORDINATOR)
    event, = [event for event in thread["events"] if event["type"] == "takeover"]
    assert event["data"]["base"] == original
    assert event["data"]["target_head"] == proposed


@pytest.mark.parametrize("history", ["divergent", "rewritten", "missing-source", "missing-target"])
@pytest.mark.parametrize("entry", ["cli", "unix"])
def test_takeover_refuses_if_ancestry_cannot_be_verified(transfer, history, entry):
    board, task, claim, cause, source, original, target = transfer
    before = _source_snapshot(source)
    if history == "divergent":
        (target / "different.txt").write_text("Independent change\n")
        git(target, "add", "different.txt")
    elif history.startswith("missing"):
        git(target, "checkout", "-q", "--detach", original)
    proposed = _commit(target, "Conflicting or unreadable target history")
    if history == "rewritten":
        assert proposed != original
        assert git(source, "rev-parse", "HEAD^{tree}") == git(target, "rev-parse", "HEAD^{tree}")

    def acquire():
        if entry == "cli":
            return _takeover_cli(board, task, claim, cause, target, original)
        return _post(board, task, claim, cause, target, original, target_head=proposed)

    if history.startswith("missing"):
        common = Path(git(board.repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        commit = original if history == "missing-source" else proposed
        git_object = common / "objects" / commit[:2] / commit[2:]
        payload = git_object.read_bytes()
        # Remove one loose commit only in the disposable repository to model a missing Git object.
        git_object.unlink()
        try:
            reply = acquire()
        finally:
            git_object.write_bytes(payload)
    else:
        reply = acquire()

    if entry == "cli":
        assert reply.returncode == 3, reply.stderr
        if not history.startswith("missing"):
            assert "Fix:" in reply.stderr
    else:
        assert reply.status in {400, 409}, reply.data
    handoff = board.ok("GET", f"/tasks/{task}/handoff", as_agent=COORDINATOR)
    assert (handoff["state"], handoff["claim_id"], handoff["worktree"]) == ("stale", claim, str(source))
    thread = board.ok("GET", f"/tasks/{task}/thread", as_agent=COORDINATOR)
    assert not any(event["type"] == "takeover" for event in thread["events"])
    assert _source_snapshot(source) == before


@pytest.mark.parametrize("descendant", [False, True], ids=["equal", "newer"])
def test_legacy_takeover_without_target_head_still_requires_equal_heads(transfer, descendant):
    board, task, claim, cause, source, original, target = transfer
    before = _source_snapshot(source)
    git(target, "checkout", "-q", "--detach", original)
    if descendant:
        _commit(target, "A descendant needs the new explicit field")
    reply = _post(board, task, claim, cause, target, original)
    assert reply.status == (409 if descendant else 200), reply.data
    handoff = board.ok("GET", f"/tasks/{task}/handoff", as_agent=COORDINATOR)
    assert handoff["claim_id"] == (claim if descendant else reply.data["id"])
    assert _source_snapshot(source) == before


@pytest.mark.parametrize("target_head", ["a" * 39, "a" * 41, "g" * 40])
def test_takeover_rejects_a_non_sha1_target_head(transfer, target_head):
    board, task, claim, cause, source, original, target = transfer
    before = _source_snapshot(source)
    git(target, "checkout", "-q", "--detach", original)
    reply = _post(board, task, claim, cause, target, original, target_head=target_head)
    assert (reply.status, reply.data.get("error")) == (400, "invalid_input")
    handoff = board.ok("GET", f"/tasks/{task}/handoff", as_agent=COORDINATOR)
    assert (handoff["state"], handoff["claim_id"]) == ("stale", claim)
    assert _source_snapshot(source) == before


@pytest.mark.parametrize("moving", ["source", "target"])
def test_takeover_refuses_a_head_moving_between_preflight_and_acquisition(transfer, moving, monkeypatch):
    board, task, claim, cause, source, original, target = transfer
    before = _source_snapshot(source)
    git(target, "checkout", "-q", "--detach", original)
    proposed = _commit(target, "Initially observed target")
    moved = _commit(target, "A newer descendant during acquisition")
    git(target, "checkout", "-q", "--detach", proposed)
    checkout, changed_head = (source, proposed) if moving == "source" else (target, moved)
    moved_during_acquisition = []
    validate = store_repo.validate_acquisition

    def move_head_before_acquisition(*args, **kwargs):
        if kwargs.get("source") is not None:
            # Keep an unbroken ancestry chain while changing exactly one observed HEAD.
            git(checkout, "checkout", "-q", "--detach", changed_head)
            moved_during_acquisition.append(git(checkout, "rev-parse", "HEAD"))
        return validate(*args, **kwargs)

    monkeypatch.setattr(store_repo, "validate_acquisition", move_head_before_acquisition)
    reply = _post(board, task, claim, cause, target, original, target_head=proposed)

    assert moved_during_acquisition == [changed_head]
    assert (reply.status, reply.data.get("error")) == (409, "claim_changed")
    handoff = board.ok("GET", f"/tasks/{task}/handoff", as_agent=COORDINATOR)
    assert (handoff["state"], handoff["claim_id"]) == ("stale", claim)
    current_source = _source_snapshot(source)
    assert current_source == ((changed_head, *before[1:]) if moving == "source" else before)


def test_ancestry_uses_recorded_parents_with_legacy_metadata_present(transfer):
    from agent_board.errors import ClaimChanged

    _, _, _, _, source, original, target = transfer
    unrelated = _commit(target, "Independent history")
    descendant = _commit(source, "Child of original")
    common = Path(git(source, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    # A legacy shallow history entry omits a real parent. Use the commit objects.
    (common / "info" / "grafts").write_text(descendant + "\n")
    store_repo.check_transfer_ancestry(source, original, descendant)
    with pytest.raises(ClaimChanged):
        store_repo.check_transfer_ancestry(target, original, unrelated)
