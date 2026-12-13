"""`task claim` picks its action by the visible task state (spec 3.2), over a real CLI and server.

Also covers `join NAME --resume` without a handle (3.9) and the post reply's unmatched mentions,
because both close the same recovery loop: reclaim rebinds the window, and recovery reads it back.
"""

from contextlib import closing
import errno
from pathlib import Path
import shutil
import sys
import uuid

import pytest

from agent_board import store_repo
from agent_board.store import Store
from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER, add_worktree, init_committed_git
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_cli import cli  # noqa: F401

_FRESH_FIX = "Fix: board task claim T --new-worktree --cause e-N."


def bind_branch(board):
    """Bind the channel's working branch so generated checkouts have a start point."""
    repo = store_repo.Repository.inspect(board.repo)
    with closing(Store(board.database, clock=board.clock)) as store:
        store._db.execute("UPDATE channels SET branch=? WHERE channel=?", (repo.branch, CHANNEL))


def task_for(board, builder=BUILDER):
    body = board.task_body()
    body["builder"] = builder
    return board.ok("POST", "/tasks", as_agent=COORDINATOR, body=body)


def state(cli, task):
    return cli.data(COORDINATOR, "handoff", task)["state"]


def refused(result, start, status=3):
    assert result.returncode == status, (result.stdout, result.stderr)
    assert result.stderr.startswith(start), result.stderr
    return result.stderr


def go_stale(board):
    board.clock.advance(601)


# --- ready ----------------------------------------------------------------------------------


def test_ready_with_worktree_is_claimed_and_named(cli, http_board):
    task = http_board.create()["task_id"]
    line = cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    assert line.startswith(f"claimed {task} claim_id=c-")
    data = cli.data(BUILDER, "task", "claim", task)
    assert data["action"] == "checked"


def test_ready_with_new_worktree_is_claimed(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    claim = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    assert claim["action"] == "claimed" and claim["worktree"].endswith(f"{task}-{BUILDER}")
    # A replay with the same cause finds its own checkout and names the same claim.
    again = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    assert again["id"] == claim["id"]


def test_ready_without_checkout_flag_refuses_checkout_required(cli, http_board):
    task = http_board.create()["task_id"]
    text = refused(cli.call(BUILDER, "task", "claim", task), "invalid_input: A fresh claim needs a checkout.")
    assert _FRESH_FIX in text
    assert state(cli, task) == "ready"


# --- live claims ------------------------------------------------------------------------------


def test_own_live_claim_inside_worktree_is_checked_and_renewed(cli, http_board):
    task = http_board.create()["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    http_board.clock.advance(100)
    line = cli.ok(BUILDER, "task", "claim", task)
    assert line.startswith(f"checked {task} claim_id={first['id']}")
    checked = cli.data(BUILDER, "task", "claim", task, cwd=cli.worktree)
    assert checked["action"] == "checked" and checked["lease_until"] > first["lease_until"]


def test_own_live_claim_outside_worktree_refuses_worktree_mismatch(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    refused(cli.call(BUILDER, "task", "claim", task, cwd=http_board.replacement), "worktree_mismatch")


def test_own_paused_claim_is_checked_with_the_lease_paused(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    cli.ok(BUILDER, "review", "request", task, "--commit", http_board.make_commit("Change under review"))
    assert state(cli, task) == "in_review"
    line = cli.ok(BUILDER, "task", "claim", task)
    assert line.startswith(f"checked {task}") and line.endswith("lease_until=paused")
    assert cli.data(BUILDER, "task", "claim", task, cwd=http_board.replacement)["lease_until"] is None


def _generated_checkouts(board, task):
    return sorted((board.repo / ".board" / "worktrees").glob(f"{task}-*"))


def test_own_live_claim_with_a_checkout_flag_is_checked_without_a_new_checkout(cli, http_board):
    bind_branch(http_board)
    task = http_board.create()["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    again = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    assert (again["action"], again["id"]) == ("checked", first["id"])
    note = cli.data(BUILDER, "post", task, "next step")["id"]
    for flag in ("--new-worktree", "--worktree=."):
        fresh = cli.data(BUILDER, "task", "claim", task, flag, "--cause", note)
        assert (fresh["action"], fresh["id"]) == ("checked", first["id"])
    assert _generated_checkouts(http_board, task) == []


def test_own_live_claim_with_the_same_cause_in_another_mode_refuses_and_creates_nothing(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".", "--cause", created["id"])
    refused(cli.call(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"]), "cause_reused")
    assert _generated_checkouts(http_board, task) == []


def test_named_replay_requires_the_exact_resolved_path(cli, http_board, tmp_path):
    created = http_board.create()
    request = ("task", "claim", created["task_id"], "--cause", created["id"])
    first = cli.ok(BUILDER, *request, "--worktree", ".")
    alias = tmp_path / "alias"
    alias.symlink_to(cli.worktree, target_is_directory=True)
    outside = http_board.replacement
    sub = cli.worktree / "sub"
    sub.mkdir()
    retries = [cli.call(BUILDER, *request, *flags, cwd=outside) for flags in ((), ("--worktree", str(sub)))]
    assert [result.returncode for result in retries] == [3, 3], [result.stdout for result in retries]
    for result in retries:
        refused(result, ("worktree_mismatch", "cause_reused"))
    assert cli.ok(BUILDER, *request, "--worktree", str(alias), cwd=outside) == first


def test_generated_claim_checks_the_named_claim_that_won_between_handoffs(cli, http_board, monkeypatch, capsys):
    from agent_board import cli as cli_module

    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    reads = []
    request = cli_module._Session.task_request

    def inject_winner(session, method, task, action, **fields):
        if action == "handoff" and reads == ["ready"]:
            cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
        result = request(session, method, task, action, **fields)
        if action == "handoff":
            reads.append(result["state"])
        return result

    monkeypatch.setattr(cli_module._Session, "task_request", inject_winner)
    monkeypatch.chdir(cli.worktree)
    selector = cli.tokens[BUILDER].partition(".")[0]
    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, "task", "claim", task, "--new-worktree",
                                     "--cause", created["id"]])
    code = cli_module.main()
    out, err = capsys.readouterr()
    assert reads == ["ready", "building"]
    assert _generated_checkouts(http_board, task) == []
    assert store_repo.git(http_board.repo, "branch", "--list", f"board/{task}-*") == ""
    assert code == 0 and out.startswith(f"checked {task} "), (out, err)


def test_reclaim_of_generated_checkout_cannot_replay_as_fresh_acquisition(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    root = Path(first["worktree"])
    cause = cli.data(BUILDER, "post", task, "progress", cwd=root)["id"]
    go_stale(http_board)
    reclaim = cli.data(BUILDER, "task", "claim", task, "--cause", cause, cwd=root)
    selector = f"{BUILDER}@{reclaim['session']['handle']}"
    result = cli.call(None, "--as", selector, "task", "claim", task, "--new-worktree", "--cause", cause)
    refused(result, ("worktree_mismatch", "cause_reused"))
    assert _generated_checkouts(http_board, task) == [root]


def test_exact_replay_prints_receipt_when_local_claim_cannot_be_saved(cli, http_board, monkeypatch, capsys):
    from agent_board import cli as cli_module
    from agent_board.paths import Paths

    created = http_board.create()
    task = created["task_id"]
    request = ("task", "claim", task, "--worktree", ".", "--cause", created["id"])
    first = cli.ok(BUILDER, *request)
    http_board.clock.advance(100)
    cli.ok(BUILDER, "task", "claim", task)
    saved = Paths().claims / BUILDER / f"{task}.json"
    saved.unlink()

    def disk_full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Paths, "save_claim", disk_full)
    monkeypatch.chdir(cli.worktree)
    selector = cli.tokens[BUILDER].partition(".")[0]
    monkeypatch.setattr(sys, "argv", ["board", "--as", selector, *request])
    code = cli_module.main()
    out, err = capsys.readouterr()
    assert (code, out.strip(), err) == (0, first, "")
    assert not saved.exists()


def test_own_live_claim_from_a_subdirectory_with_a_new_cause_is_checked(cli, http_board):
    task = http_board.create()["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    note = cli.data(BUILDER, "post", task, "next step")["id"]
    (cli.worktree / "sub").mkdir()
    again = cli.data(BUILDER, "task", "claim", task, "--worktree", ".", "--cause", note, cwd=cli.worktree / "sub")
    assert (again["action"], again["id"]) == ("checked", first["id"])


def test_exact_generated_replay_from_outside_prints_the_claim_and_creates_nothing(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    again = cli.data(BUILDER, "task", "claim", task, "--new-worktree", "--cause", created["id"])
    assert again == first
    assert _generated_checkouts(http_board, task) == [Path(first["worktree"])]


def test_own_live_claim_with_another_worktree_refuses_worktree_mismatch(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    refused(cli.call(BUILDER, "task", "claim", task, "--worktree", str(http_board.replacement)), "worktree_mismatch")


def test_lost_claim_file_is_saved_again_by_a_check_from_the_worktree(cli, http_board):
    from agent_board.paths import Paths

    task = http_board.create()["task_id"]
    first = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    saved = Paths().claims / BUILDER / f"{task}.json"
    saved.unlink()
    assert cli.data(BUILDER, "task", "claim", task)["id"] == first["id"]
    assert saved.is_file()


def test_someone_elses_live_claim_with_new_worktree_creates_no_checkout(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    refused(cli.call(REPLACEMENT, "task", "claim", task, "--new-worktree", "--cause", created["id"]),
            "already_claimed")
    assert _generated_checkouts(http_board, task) == []


def test_unclaimable_task_with_a_checkout_flag_refuses_and_creates_no_checkout(cli, http_board):
    bind_branch(http_board)
    created = http_board.create()
    task = created["task_id"]
    cli.ok(COORDINATOR, "decision", "ask", task, "Choose?", "--rec", "A", "--option", "A", "--option", "B",
           "--cause", created["id"])
    assert state(cli, task) == "blocked_owner"
    for flags in (("--worktree", "."), ("--new-worktree", "--cause", created["id"])):
        refused(cli.call(BUILDER, "task", "claim", task, *flags), "invalid_transition")
    assert _generated_checkouts(http_board, task) == []


def test_someone_elses_live_claim_refuses_already_claimed(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    refused(cli.call(REPLACEMENT, "task", "claim", task), "already_claimed")
    refused(cli.call(REPLACEMENT, "task", "claim", task, "--worktree", str(http_board.replacement)),
            "already_claimed")


# --- stale claims -----------------------------------------------------------------------------


def test_own_stale_claim_from_the_old_checkout_is_reclaimed(cli, http_board):
    task = http_board.create()["task_id"]
    old = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    lines = cli.ok(BUILDER, "task", "claim", task).splitlines()
    assert lines[0].startswith(f"reclaimed {task} claim_id=c-") and old["id"] not in lines[0]
    assert lines[1].startswith(f"board --as {BUILDER}@")
    selector = lines[1].removeprefix("board --as ")
    assert cli.data(None, "--as", selector, "task", "claim", task)["action"] == "checked"
    refused(cli.call(BUILDER, "task", "claim", task), "session_replaced")


def test_reclaim_from_a_subdirectory_of_the_old_checkout(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    (cli.worktree / "sub").mkdir()
    go_stale(http_board)
    result = cli.data(BUILDER, "task", "claim", task, cwd=cli.worktree / "sub")
    assert result["action"] == "reclaimed" and result["claim"]["worktree"] == str(cli.worktree.resolve())


def test_own_stale_claim_from_another_checkout_refuses_reclaim_same_checkout(cli, http_board):
    task = http_board.create()["task_id"]
    old = cli.data(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    for extra in ((), ("--worktree", str(http_board.replacement))):
        text = refused(cli.call(BUILDER, "task", "claim", task, *extra, cwd=http_board.replacement),
                       "not_allowed: Recover from the checkout you used.")
        assert "board task assign T --builder YOU --restart --cause e-N" in text
    # The caller's own working directory decides, whatever --worktree names.
    for cwd, named in ((http_board.replacement, cli.worktree), (cli.worktree, http_board.replacement)):
        refused(cli.call(BUILDER, "task", "claim", task, "--worktree", str(named), cwd=cwd),
                "not_allowed: Recover from the checkout you used.")
    text = refused(cli.call(BUILDER, "task", "claim", task, "--new-worktree", "--cause", "e-1"),
                   "not_allowed: Recover from the checkout you used.")
    handoff = cli.data(COORDINATOR, "handoff", task)
    assert (handoff["state"], handoff["claim_id"]) == ("stale", old["id"])


def test_own_stale_claim_at_the_limit_refuses_with_the_reset_fix(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    selector = None
    for _ in range(3):
        go_stale(http_board)
        args = ("--as", selector) if selector else ()
        result = cli.data(None if selector else BUILDER, *args, "task", "claim", task)
        assert result["action"] == "reclaimed"
        selector = f"{BUILDER}@{result['session']['handle']}"
    go_stale(http_board)
    text = refused(cli.call(None, "--as", selector, "task", "claim", task),
                   "not_allowed: This review cycle used its recoveries.")
    assert "board task assign T --builder YOU --cause e-N" in text


def test_own_stale_claim_while_holding_another_live_claim_refuses_holds_claim(cli, http_board):
    stale = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", stale, "--worktree", ".")
    go_stale(http_board)
    other = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", other, "--worktree", str(http_board.replacement))
    refused(cli.call(BUILDER, "task", "claim", stale), "not_allowed: You hold another live claim.")
    assert state(cli, stale) == "stale"


def test_someone_elses_stale_claim_refuses_stale_other(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    for extra in ((), ("--worktree", str(http_board.replacement))):
        text = refused(cli.call(REPLACEMENT, "task", "claim", task, *extra),
                       "not_allowed: Another builder's claim on this task is stale.")
        assert "board task assign T --builder YOU --cause e-N" in text
    assert state(cli, task) == "stale"


def test_reclaim_needs_an_explicit_selector(cli, http_board, monkeypatch, capsys):
    import sys

    from agent_board import cli as cli_module

    task = http_board.create()["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    monkeypatch.delenv("BOARD_AS", raising=False)
    monkeypatch.setattr(sys, "argv", ["board", "task", "claim", task])
    implicit = http_board.tokens[BUILDER].partition(".")[0]
    monkeypatch.setattr(cli_module.cli_identity, "resolve_acting", lambda *a, **k: implicit)
    monkeypatch.chdir(cli.worktree)
    assert cli_module.main() == 3
    assert "board --as NAME@HANDLE task claim T" in capsys.readouterr().err
    assert state(cli, task) == "stale"


# --- after a handover -------------------------------------------------------------------------


def _handed_over(cli, board):
    """Stale BUILDER claim with a commit, then the lead hands the task to REPLACEMENT."""
    created = board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    init_committed_git(cli.worktree)
    head = store_repo.head(cli.worktree)
    go_stale(board)
    moved = cli.data(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT, "--cause", created["id"])
    assert moved["action"] == "handed over"
    return task, moved, head


def test_after_handover_the_retired_checkout_refuses_other_worktree(cli, http_board):
    task, _, _ = _handed_over(cli, http_board)
    text = refused(cli.call(REPLACEMENT, "task", "claim", task, "--worktree", str(cli.worktree)),
                   "not_allowed: That checkout overlaps the retired checkout of this task.")
    assert "board task claim T --new-worktree --cause e-N" in text
    assert state(cli, task) == "ready"


def test_after_handover_a_checkout_without_the_old_head_refuses_claim_changed(cli, http_board):
    task, _, _ = _handed_over(cli, http_board)
    fresh = add_worktree(http_board.repo, http_board.replacement.parent / "without-head")
    text = refused(cli.call(REPLACEMENT, "task", "claim", task, "--worktree", str(fresh)), "claim_changed")
    assert _FRESH_FIX.removesuffix(".") in text
    assert state(cli, task) == "ready"


def test_after_handover_new_worktree_starts_at_the_old_head(cli, http_board):
    bind_branch(http_board)
    task, moved, head = _handed_over(cli, http_board)
    claim = cli.data(REPLACEMENT, "task", "claim", task, "--new-worktree", "--cause", moved["id"])
    assert claim["action"] == "claimed" and store_repo.head(claim["worktree"]) == head


# --- closed -----------------------------------------------------------------------------------


def test_closed_task_refuses_invalid_transition(cli, http_board):
    task = http_board.create()["task_id"]
    cli.ok(COORDINATOR, "task", "cancel", task, "--reason", "not needed")
    for extra in ((), ("--worktree", ".")):
        refused(cli.call(BUILDER, "task", "claim", task, *extra), "invalid_transition")


# --- join NAME --resume without a handle (3.9) and window rebinding ----------------------------


def _codex():
    return {"CODEX_THREAD_ID": str(uuid.uuid4())}


_BOARD = "alpha"  # Window bindings need a board name without the legacy "#" prefix.


def _lead(cli, board):
    """Join a lead for the bindable board, take the lead slot and create its team."""
    lead = cli.ok(None, "join", "--kind", "claude", "--role", "lead", "--channel", _BOARD,
                  cwd=board.repo).removeprefix("board --as ")
    cli.ok(None, "--as", lead, "lead", "take", _BOARD)
    cli.ok(None, "--as", lead, "team", "create", _BOARD, "core")
    return lead


def _join(cli, board, env):
    _lead(cli, board)
    line = cli.ok(None, "join", "--kind", "codex", "--role", "builder", "--team", "core",
                  "--channel", _BOARD, cwd=board.repo, extra=env)
    return line.removeprefix("board --as ")


def _name(selector):
    return selector.partition("@")[0]


def test_resume_without_handle_finds_the_window_binding(cli, http_board):
    env = _codex()
    selector = _join(cli, http_board, env)
    http_board.clock.advance(200)
    line = cli.ok(None, "join", _name(selector), "--resume", cwd=http_board.repo, extra=env)
    resumed = line.removeprefix("board --as ")
    assert line.startswith("board --as ") and _name(resumed) == _name(selector) and resumed != selector
    assert cli.data(None, "--as", resumed, "whoami", extra=env)["name"] == _name(selector)
    refused(cli.call(None, "--as", selector, "whoami", extra=env), "session_replaced")
    # The binding moved with the session, so a second recovery finds the new selector.
    http_board.clock.advance(200)
    again = cli.ok(None, "join", _name(selector), "--resume", cwd=http_board.repo, extra=env)
    assert again.removeprefix("board --as ") not in (selector, resumed)


def test_resume_without_handle_refuses_an_identity_active_elsewhere(cli, http_board):
    env = _codex()
    selector = _join(cli, http_board, env)
    http_board.clock.advance(200)
    cli.call(None, "--as", selector, "wait", "--timeout", "0", extra=env)
    text = refused(cli.call(None, "join", _name(selector), "--resume", cwd=http_board.repo, extra=env),
                   "identity_conflict: This identity is active elsewhere.", status=2)
    assert "Ask the person who launched you for your selector." in text
    assert cli.data(None, "--as", selector, "whoami", extra=env)["name"] == _name(selector)


@pytest.mark.parametrize("host", [{"CURSOR_AGENT": "1"}, {}])
def test_resume_without_handle_on_a_host_without_a_window_key_refuses(cli, http_board, host):
    env = _codex()
    selector = _join(cli, http_board, env)
    http_board.clock.advance(200)
    text = refused(cli.call(None, "join", _name(selector), "--resume", cwd=http_board.repo, extra=host), "no_window")
    assert "Ask the person who launched you for your selector." in text and "board join" not in text
    assert cli.data(None, "--as", selector, "whoami", extra=env)["name"] == _name(selector)


def test_resume_without_handle_refuses_a_name_this_window_never_bound(cli, http_board):
    _join(cli, http_board, _codex())
    other = _codex()
    text = refused(cli.call(None, "join", BUILDER, "--resume", cwd=http_board.repo, extra=other), "no_window")
    assert "Ask the person who launched you for your selector." in text


def test_resume_with_handle_rebinds_the_window(cli, http_board):
    env = _codex()
    selector = _join(cli, http_board, env)
    handle = selector.partition("@")[2]
    line = cli.ok(None, "join", _name(selector), "--resume", handle, "--kind", "codex",
                  cwd=http_board.repo, extra=env)
    resumed = line.removeprefix("board --as ")
    http_board.clock.advance(200)
    again = cli.ok(None, "join", _name(selector), "--resume", cwd=http_board.repo, extra=env)
    assert again.removeprefix("board --as ") != resumed


def test_reclaim_rebinds_the_window_so_recovery_finds_the_new_selector(cli, http_board):
    env = _codex()
    lead = _lead(cli, http_board)
    selector = cli.ok(None, "join", "--kind", "codex", "--role", "builder", "--team", "core", "--channel", _BOARD,
                      cwd=http_board.repo, extra=env).removeprefix("board --as ")
    name = _name(selector)
    brief = http_board.replacement.parent / "brief.md"
    brief.write_text("# Recover\n")
    task = cli.data(None, "--as", lead, "task", "create", _BOARD, "--brief", str(brief), "--builder", name,
                    "--team", "core")["task_id"]
    cli.ok(None, "--as", selector, "task", "claim", task, "--worktree", ".", extra=env)
    go_stale(http_board)
    reclaimed = cli.data(None, "--as", selector, "task", "claim", task, extra=env)
    new = f"{name}@{reclaimed['session']['handle']}"
    assert reclaimed["action"] == "reclaimed" and "warning" not in reclaimed
    http_board.clock.advance(200)
    recovered = cli.ok(None, "join", name, "--resume", cwd=cli.worktree, extra=env).removeprefix("board --as ")
    assert recovered not in (selector, new)
    refused(cli.call(None, "--as", new, "whoami", extra=env), "session_replaced")
    assert cli.data(None, "--as", recovered, "task", "claim", task, extra=env)["action"] == "checked"


# --- post replies ------------------------------------------------------------------------------


def test_post_prints_unmatched_mentions(cli, http_board):
    task = http_board.create()["task_id"]
    out = cli.ok(BUILDER, "post", task, f"ping @{REVIEWER} and @nobody-here and @pytest.fixture")
    assert "not delivered: @nobody-here" in out.splitlines()
    assert f"not delivered: @{REVIEWER}" not in out
    clean = cli.ok(BUILDER, "post", task, f"ping @{OBSERVER}")
    assert "not delivered" not in clean


# --- races over the real CLI -------------------------------------------------------------------


def _together(*calls):
    """Start each CLI call on its own thread at once and return the finished processes in order."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(len(calls))

    def run(call):
        barrier.wait()
        return call()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


_LATE_ASSIGN = ("claim_changed", "invalid_transition: The builder holds a live claim.")


@pytest.mark.parametrize("builder", [REPLACEMENT, BUILDER])
def test_assign_that_reads_after_the_reclaim_refuses_builder_active(cli, http_board, builder):
    # The late-read order of the races below, pinned: the lead sees the holder's live claim.
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    assert cli.data(BUILDER, "task", "claim", task)["action"] == "reclaimed"
    refused(cli.call(COORDINATOR, "task", "assign", task, "--builder", builder, "--cause", created["id"]),
            _LATE_ASSIGN[1])
    assert cli.data(COORDINATOR, "handoff", task)["builder"] == BUILDER


def test_race_two_builders_claim_one_ready_task(cli, http_board):
    task = task_for(http_board, builder=None)["task_id"]  # Unassigned: either team builder may claim it.
    results = _together(
        lambda: cli.call(BUILDER, "task", "claim", task, "--worktree", "."),
        lambda: cli.call(REPLACEMENT, "task", "claim", task, "--worktree", str(http_board.replacement)),
    )
    winners = [(name, result) for name, result in zip((BUILDER, REPLACEMENT), results, strict=True) if result.returncode == 0]
    assert len(winners) == 1 and winners[0][1].stdout.startswith("claimed ")
    [loser] = [result for result in results if result.returncode != 0]
    assert loser.returncode == 3 and loser.stderr.startswith("already_claimed"), loser.stderr
    assert cli.data(COORDINATOR, "handoff", task)["builder"] == winners[0][0]


def test_race_handover_against_the_holders_reclaim_leaves_one_live_claim(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    init_committed_git(cli.worktree)
    go_stale(http_board)
    reclaim, handover = _together(
        lambda: cli.call(BUILDER, "task", "claim", task),
        lambda: cli.call(COORDINATOR, "task", "assign", task, "--builder", REPLACEMENT, "--cause", created["id"]),
    )
    winners = [result for result in (reclaim, handover) if result.returncode == 0]
    assert len(winners) == 1, (reclaim.stderr, handover.stderr)
    handoff = cli.data(COORDINATOR, "handoff", task)
    if reclaim.returncode == 0:
        # The lead lost at the server (claim_changed) or read the handoff after the reclaim.
        assert handover.stderr.startswith(_LATE_ASSIGN), handover.stderr
        assert (handoff["state"], handoff["builder"]) == ("building", BUILDER)
    else:
        # The holder either lost at the server (claim_changed) or read the handoff after the
        # handover and saw a ready task with no claim of its own (checkout_required).
        assert reclaim.stderr.startswith(("claim_changed", "not_allowed", "invalid_input: A fresh claim")), reclaim.stderr
        assert (handoff["state"], handoff["builder"], handoff["claim_id"]) == ("ready", REPLACEMENT, None)


def test_race_recovery_reset_against_the_holders_reclaim_keeps_the_holder(cli, http_board):
    created = http_board.create()
    task = created["task_id"]
    cli.ok(BUILDER, "task", "claim", task, "--worktree", ".")
    go_stale(http_board)
    reclaim, reset = _together(
        lambda: cli.call(BUILDER, "task", "claim", task),
        lambda: cli.call(COORDINATOR, "task", "assign", task, "--builder", BUILDER, "--cause", created["id"]),
    )
    assert reclaim.returncode == 0, reclaim.stderr
    assert reset.returncode == 0 or reset.stderr.startswith(_LATE_ASSIGN), reset.stderr
    handoff = cli.data(COORDINATOR, "handoff", task)
    assert (handoff["state"], handoff["builder"]) == ("building", BUILDER)


# --- reclaim receipt handling, with a fake board ------------------------------------------------

_OLD_HANDLE = "a" * 12
_NEW_HANDLE = "b" * 12


class _FakePaths:
    def __init__(self, root):
        self.socket = root / "board.sock"
        self.saved = []

    def prepare_sessions(self):
        pass

    def save_session(self, session):
        self.saved.append(session)


class _FakeSession:
    def __init__(self, paths, receipt):
        self.paths = paths
        self.receipt = receipt

    def identity(self):
        return {"name": BUILDER, "handle": _OLD_HANDLE}

    def task_request(self, method, task, action, **fields):
        assert (method, action) == ("POST", "reclaim")
        return self.receipt


def _receipt(root, *, handle=_NEW_HANDLE, secret="c" * 64):
    return {
        "session": {"name": BUILDER, "handle": handle, "secret": secret},
        "claim": {"id": "c-2", "task_id": "T1", "agent": BUILDER, "worktree": root, "lease_until": 700},
    }


def _reclaim_in(tmp_path, monkeypatch, receipt):
    from argparse import Namespace

    from agent_board import cli as cli_module, cli_claim

    root = str(tmp_path.resolve())
    monkeypatch.chdir(tmp_path)
    paths = _FakePaths(tmp_path)
    session = _FakeSession(paths, receipt(root))
    args = Namespace(task="T1", worktree=None, new_worktree=False, cause=None, explicit_selector=True)
    handoff = {"task_id": "T1", "state": "stale", "builder": BUILDER, "claim_id": "c-1", "worktree": root}
    return cli_claim._reclaim(args, session, cli_module._Output(False), handoff), paths


@pytest.mark.parametrize("receipt", [
    {"handle": _OLD_HANDLE},
    {"secret": "not-a-secret"},
    {"secret": "C" * 64},
])
def test_reclaim_refuses_a_bad_receipt_before_saving_anything(tmp_path, monkeypatch, receipt):
    from agent_board.client import InvalidResponse

    with pytest.raises(InvalidResponse):
        _reclaim_in(tmp_path, monkeypatch, lambda root: _receipt(root, **receipt))


@pytest.mark.parametrize("failure", ["unreachable", "os"])
def test_reclaim_prints_and_rebinds_the_new_selector_when_the_claim_file_fails(
        tmp_path, monkeypatch, capsys, failure):
    from agent_board import cli as cli_module, cli_claim
    from agent_board.client import Unreachable

    def fail(self, claim):
        raise Unreachable() if failure == "unreachable" else PermissionError("read-only")

    moved = []
    monkeypatch.setattr(cli_module._Session, "save", fail)
    monkeypatch.setattr(cli_claim.cli_identity, "rebind_window",
                        lambda env, paths, old, new: moved.append((old, f"{new.name}@{new.handle}")))
    status, paths = _reclaim_in(tmp_path, monkeypatch, _receipt)
    out, err = capsys.readouterr()
    new = f"{BUILDER}@{_NEW_HANDLE}"
    assert [f"{s.name}@{s.handle}" for s in paths.saved] == [new]
    assert out.splitlines() == ["reclaimed T1 claim_id=c-2 lease_until=700", f"board --as {new}"]
    assert moved == [(f"{BUILDER}@{_OLD_HANDLE}", new)]
    assert status == 3
    assert "The claim is yours, but its local file was not saved." in err
    assert f"board --as {new} task claim T1" in err and "c" * 64 not in out + err


# --- exact named replay matches the recorded root by file identity -----------------------------


class _ReplaySession:
    def __init__(self, root):
        self.event = {
            "id": "e-2", "author": BUILDER, "cause": "e-1", "type": "claim", "task_id": "T1",
            "data": {"worktree": root, "claim_id": "c-1", "agent": BUILDER, "generated": False, "lease_until": 700},
        }

    def task_request(self, method, task, action, **fields):
        assert (method, action) == ("GET", "thread")
        return {"events": [self.event]}


@pytest.mark.parametrize("named", ["case_variant", "descendant"])
def test_named_replay_matches_the_same_directory_whatever_its_spelling(tmp_path, monkeypatch, named):
    import os
    from argparse import Namespace

    from agent_board import cli_claim
    from agent_board.errors import CauseReused

    root = tmp_path.resolve() / "Checkout"
    (root / "sub").mkdir(parents=True)
    variant = root.parent / "checkout"
    if not variant.exists():
        # A case-sensitive filesystem: stand in for one that folds case when it compares files.
        real = os.path.samefile
        monkeypatch.setattr(cli_claim.os.path, "samefile", lambda a, b: (
            str(Path(a).absolute()).casefold() == str(Path(b).absolute()).casefold() or real(a, b)))
    monkeypatch.chdir(root)  # Inside the held checkout, so only the path decides.
    path = variant if named == "case_variant" else root / "sub"
    args = Namespace(task="T1", cause="e-1", worktree=str(path), new_worktree=False)
    handoff = {"task_id": "T1", "state": "building", "builder": BUILDER, "claim_id": "c-1", "worktree": str(root)}
    session = _ReplaySession(str(root))
    if named == "case_variant":
        replay = cli_claim._replayed(args, session, handoff, BUILDER)
        assert replay == {"id": "c-1", "task_id": "T1", "agent": BUILDER, "worktree": str(root), "lease_until": 700}
    else:
        with pytest.raises(CauseReused):
            cli_claim._replayed(args, session, handoff, BUILDER)
