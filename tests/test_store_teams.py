"""A3 role transitions, team bindings and ownership conflicts on SQLite."""

from contextlib import closing
import multiprocessing

import pytest

from agent_board.clock import FakeClock
from agent_board.errors import BoardError
from agent_board.store import Store
from helpers_server import http_board
from waits import MUST_HAPPEN


def denied(code, operation, *args, **kwargs):
    with pytest.raises(BoardError) as caught:
        operation(*args, **kwargs)
    assert caught.value.code == code
    return caught.value


@pytest.fixture
def team_board(tmp_path):
    with closing(Store(tmp_path / "teams.db", clock=FakeClock(100))) as s:
        for name, kind in [("chief", "claude"), ("alice", "codex"), ("bob", "codex"), ("review", "claude")]:
            s.join(name, kind)
        s.coordinator_take("chief", "general")
        yield s


def test_join_named_default_helper_and_reserved_names(team_board):
    s = team_board
    s.team_create("chief", "general", "mixed")
    parent = s.join("parent", "opencode", team="mixed", opencode_chat="ses_firstchat00000Aab12")
    s.join("child", "cursor", parent=parent)
    assert [
        tuple(row)
        for row in s._db.execute("SELECT agent,team FROM team_members WHERE team='mixed' ORDER BY agent")
    ] == [("child", "mixed"), ("parent", "mixed")]
    assert tuple(
        s._db.execute("SELECT coordinator,generation FROM teams WHERE name='mixed'").fetchone()
    ) == ("parent", 1)
    denied("no_team", s.join, "typo", "cursor", team="absent")
    for name in ("lead", "leads", "team"):
        denied("not_allowed", s.join, name, "codex")
    denied("not_allowed", s.team_create, "alice", "general", "another")


def test_membership_is_authoritative_for_rooms(team_board):
    s = team_board
    r = s.sidebar_rooms(["general"])["general"]
    s._db.execute("DELETE FROM team_members WHERE agent='bob'")
    denied("not_allowed", s.read_thread, "bob", r)
    denied("not_allowed", s.post, "bob", r, "post")
    denied("not_allowed", s.ask, "alice", r, "@bob", "ask")
    assert "bob" not in s.post("alice", r, "@bob").recipients


def test_handover_routes_and_cas_even_when_holder_returns(team_board):
    s = team_board
    r = s.sidebar_rooms(["general"])["general"]
    lead = s.ask("bob", r, "@lead", "lead").id
    team = s.ask("bob", r, "@team:codex", "team").id
    agent = s.ask("bob", r, "@alice", "agent").id
    denied("lead_taken", s.lead_take, "review", "general")
    denied("invalid_input", s.lead_take, "review", "general", replace=True)
    s.lead_take("review", "general", replace=True, expect="chief:1")
    ids = {e.id for e in s.inbox("review")}
    assert lead in ids and not ids.intersection({team, agent})
    s.lead_take("chief", "general", replace=True, expect="review:2")
    err = denied("role_changed", s.lead_take, "review", "general", replace=True, expect="chief:1")
    assert err.details == {"holder": "chief", "generation": 3}
    s.team_take("bob", "general", "codex", replace=True, expect="alice:1")
    assert team in {e.id for e in s.inbox("bob")}
    denied("not_in_team", s.team_take, "chief", "general", "codex", replace=True, expect="bob:2")


def test_binding_discovery_priority_and_routing(team_board, tmp_path):
    s = team_board
    denied("not_in_team", s.create_task, "chief", "general", "x", team="codex", builder="review")
    denied("lead_cannot_build", s.create_task, "chief", "general", "x", team="claude", builder="chief")
    denied("not_allowed", s.create_task, "alice", "general", "x", team="claude")
    for i in range(22):
        event = s.create_task("alice", "general", str(i))
        assert set(event.recipients) == {"chief", "bob"}
    task = s.create_task(
        "chief",
        "general",
        "assigned",
        team="codex",
        builder="bob",
        reviewer="review",
        group="group",
        brief_path="brief.md",
    ).task_id
    assert s.task_next("bob")[0].id == task
    assert s.task_next("chief") == [] and s.task_next("review") == []
    assert len(s.task_next("alice")) == 20
    denied("not_in_team", s.claim, "review", task, worktree=tmp_path)
    claim = s.claim("bob", ready_channel="general", worktree=tmp_path / "old")
    assert claim.task_id == task
    denied("holds_claim", s.lead_take, "bob", "general", replace=True, expect="chief:1")
    s._clock.advance(601)
    denied("claim_changed", s.takeover, "alice", task, tmp_path / "new", from_claim="c-999")
    next_claim = s.takeover("alice", task, tmp_path / "new", from_claim=claim.id)
    assert next_claim.agent == "alice" and s.handoff("chief", task).builder == "alice"


def test_reassign_unrouted_stale_and_ready(team_board, tmp_path):
    s = team_board
    task = s.create_task("chief", "general", "task", team="codex", builder="bob").task_id
    s.task_assign("chief", task, team="claude")
    assert s.handoff("chief", task).builder is None
    s.task_assign("chief", task, team="codex", builder="alice")
    claim = s.claim("alice", task, worktree=tmp_path / "old")
    s._db.execute("UPDATE tasks SET team=NULL")
    assert [t.id for t in s.unrouted_tasks("chief", "general")] == [task]
    denied("not_allowed", s.unrouted_tasks, "bob", "general")
    s._clock.advance(601)
    denied("claim_changed", s.task_assign, "chief", task, team="codex", claim_id="c-999")
    s.task_assign("chief", task, team="codex", claim_id=claim.id)
    assert s.takeover("bob", task, tmp_path / "new", from_claim=claim.id).id != claim.id


@pytest.mark.parametrize("a,b", [
    ("./src", "src/a.py"), ("src/a.py", "./src"), ("src/a.py", "src//a.py"),
    ("Src/Straße.py", "src/STRASSE.py"), ("Src", "src/A.py"), ("SRC/a.py", "src"),
])
def test_file_overlap_in_both_directions(team_board, a, b):
    s = team_board
    s.create_task("alice", "general", "one", owned_files=[a])
    denied("files_overlap", s.create_task, "chief", "general", "two", team="claude", owned_files=[b])
    s.create_task("alice", "general", "three", owned_files=["src2/a.py"])
    for path in ("../src", "/src", "folder/../src"):
        denied("invalid_input", s.create_task, "alice", "general", "bad", owned_files=[path])


def test_reviewer_only_legacy_overlap_and_team_notifications(team_board):
    s = team_board
    first = s.create_task("alice", "general", "one", builder="bob", owned_files=["dir"]).task_id
    s.create_task("alice", "general", "two")
    s._db.execute("UPDATE tasks SET owned_files=? WHERE id != ?", ('["./dir/x"]', int(first[1:])))
    s.task_assign("alice", first, reviewer="chief")
    denied("files_overlap", s.task_assign, "alice", first, builder="alice")
    s._db.execute("UPDATE tasks SET owned_files='[]'")
    moved = s.task_assign("chief", first, team="claude")
    assert "review" in moved.recipients and s.handoff("chief", first).builder is None


def _race_worker(path, gate, results, args):
    with closing(Store(path, clock=FakeClock(100))) as s:
        op, actor, *rest = args
        gate.wait(timeout=MUST_HAPPEN)
        try:
            if op == "lead":
                s.lead_take(actor, "general")
            elif op == "team":
                s.team_take(actor, "general", "codex")
            elif op == "takeover":
                s.takeover(actor, rest[0], path.parent / actor, from_claim=rest[1])
            elif op == "aba":
                s.lead_take(actor, "general", replace=True, expect="a:1")
            else:
                s.claim(actor, rest[0], worktree=path.parent / actor)
        except BoardError as error:
            results.put(error.code)
        else:
            results.put("ok")


def race(path, args):
    ctx = multiprocessing.get_context("spawn")
    gate = ctx.Barrier(len(args))
    results = ctx.Queue()
    workers = [ctx.Process(target=_race_worker, args=(path, gate, results, arg)) for arg in args]
    try:
        for p in workers:
            p.start()
        for p in workers:
            p.join(20)
            assert p.exitcode == 0
        return sorted(results.get(timeout=MUST_HAPPEN) for _ in workers)
    finally:
        for p in workers:
            if p.is_alive():
                p.terminate()
                p.join(2)
        results.close()


@pytest.mark.parametrize("slot", ["lead", "team"])
def test_parallel_takes_have_one_winner(tmp_path, slot):
    path = tmp_path / "race.db"
    names = ["a", "b", "c", "d"]
    with closing(Store(path)) as s:
        for name in names:
            s.join(name, "codex")
        s._db.execute("UPDATE teams SET coordinator=NULL,generation=0")
        assert race(path, [(slot, n) for n in names]) == sorted(["ok"] + [slot + "_taken"] * 3)


def test_stale_compare_and_swap_rejected_across_processes(tmp_path):
    path = tmp_path / "race.db"
    with closing(Store(path)) as s:
        for name in ("a", "b", "c"):
            s.join(name, "codex")
        s.lead_take("a", "general")
        s.lead_take("b", "general", replace=True, expect="a:1")
        s.lead_take("a", "general", replace=True, expect="b:2")
        assert race(path, [("aba", "b"), ("aba", "c")]) == ["role_changed", "role_changed"]


def test_parallel_claims_of_legacy_overlapping_paths_have_one_winner(team_board, tmp_path):
    s = team_board
    first = s.create_task("alice", "general", "one", owned_files=["src"]).task_id
    second = s.create_task("alice", "general", "two").task_id
    s._db.execute("UPDATE tasks SET owned_files=? WHERE id=?", ('["./src/a.py"]', int(second[1:])))
    assert race(tmp_path / "teams.db", [("claim", "alice", first), ("claim", "bob", second)]) == [
        "files_overlap",
        "ok",
    ]


def test_new_role_and_team_commands_end_to_end(http_board, tmp_path):
    from test_j2_cli import command
    from test_join_cli import join, invoke

    chief = join("join", "grok-lead", "--kind", "cursor", cwd=http_board.repo)
    assert command(chief, tmp_path, "lead", "take", "general")["generation"] == 1
    command(chief, tmp_path, "team", "create", "general", "mixed")
    worker = join("join", "opencode-builder", "--kind", "opencode", "--team", "mixed", cwd=http_board.repo, chat="ses_firstchat00000Aab12")
    assert command(worker, tmp_path, "team", "take", "general", "mixed")["already_held"]
    brief = tmp_path / "brief.md"
    brief.write_text("Build")
    event = command(
        chief,
        tmp_path,
        "task",
        "create",
        "general",
        "--brief",
        str(brief),
        "--group",
        "g",
        "--team",
        "mixed",
    )
    assert event["data"]["brief_path"] == str(brief)
    assert command(worker, tmp_path, "task", "next")["tasks"][0]["team"] == "mixed"
    assert command(chief, tmp_path, "tasks", "--unrouted", "--channel", "general")["tasks"] == []
    command(worker, tmp_path, "coordinator", "take", "general", "--replace", "--expect", "grok-lead:1")
    failure = invoke(
        "lead", "take", "general", "--replace", "--expect", "grok-lead:1", cwd=tmp_path, identity=chief
    )
    assert "role_changed" in failure.stderr and "opencode-builder:2" in failure.stderr
    assert "you already hold this role" not in failure.stderr.lower()
    retry = invoke("lead", "take", "general", "--replace", "--expect", "grok-lead:1", cwd=tmp_path, identity=worker)
    assert retry.returncode == 3 and "role_changed" in retry.stderr and "opencode-builder:2" in retry.stderr
    assert "you already hold this role" in retry.stderr.lower()


def test_early_v4_membership_backfill_runs_once(tmp_path, monkeypatch):
    from test_store_migrate import seed_v4

    path = tmp_path / "early.db"
    with seed_v4(path, monkeypatch) as s:
        parent = s.join("parent", "claude")
        s.join("child", "cursor", parent=parent)
        s.lead_take("parent", "general")
        task = s.create_task("parent", "general", "Existing task", builder="child")
        # Reconstruct the A2 layout: no teams were written on a fresh join.
        s._db.execute("DROP INDEX IF EXISTS team_members_by_team")
        s._db.execute("UPDATE tasks SET team=NULL")
        s._db.execute("DELETE FROM team_members")
        s._db.execute("DELETE FROM teams")
    with closing(Store(path)) as s:
        assert s.handoff("parent", task.task_id).team == "claude"
        assert s.team_take("parent", "general", "claude").already_held
        assert s.task_next("child")[0].id == task.task_id
        s._db.execute("DELETE FROM team_members WHERE agent='child'")
    with closing(Store(path)) as s:
        denied("not_allowed", s.read_thread, "child", s.sidebar_rooms(["general"])["general"])


@pytest.mark.parametrize("replace_first", [True, False])
def test_new_team_coordinator_receives_current_stale_event(team_board, tmp_path, replace_first):
    s = team_board
    task = s.create_task("chief", "general", "Assigned", team="codex", builder="alice")
    claim = s.claim("alice", task.task_id, worktree=tmp_path)
    if replace_first:
        s.team_take("bob", "general", "codex", replace=True, expect="alice:1")
    s._clock.advance(601)
    s.expire_due()
    if not replace_first:
        s.team_take("bob", "general", "codex", replace=True, expect="alice:1")
    assert [e.data["claim_id"] for e in s.inbox("bob") if e.type == "state.stale"] == [claim.id]


def test_new_lead_receives_pass_only_while_current(team_board, tmp_path):
    s = team_board
    task = s.create_task("alice", "general", "Review", builder="bob", reviewer="chief")
    claim = s.claim("bob", task.task_id, worktree=tmp_path)
    request = s.review_request("bob", task.task_id, claim.id, "d" * 40)
    passed = s.verdict("chief", task.task_id, "d" * 40, "pass", "ok", cause=request.id)
    s.lead_take("review", "general", replace=True, expect="chief:1")
    assert passed.id in {e.id for e in s.inbox("review")}
    s.mark_done("review", task.task_id, merged="d" * 40, cause=passed.id)
    s.join("next", "opencode", opencode_chat="ses_firstchat00000Aab12")
    s.lead_take("next", "general", replace=True, expect="review:2")
    assert passed.id not in {e.id for e in s.inbox("next")}


def test_takeover_competitors_must_name_current_claim(team_board, tmp_path):
    s = team_board
    s.join("charlie", "codex")
    task = s.create_task("alice", "general", "Build", builder="bob")
    old = s.claim("bob", task.task_id, worktree=tmp_path / "old")
    s._clock.advance(601)
    s.expire_due()
    attempts = [("takeover", actor, task.task_id, old.id) for actor in ("alice", "charlie")]
    assert race(tmp_path / "teams.db", attempts) == ["claim_changed", "ok"]


def test_replacement_before_pass_delivers_verdict_to_new_lead(team_board, tmp_path):
    s = team_board
    task = s.create_task("alice", "general", "Review", builder="bob", reviewer="chief")
    claim = s.claim("bob", task.task_id, worktree=tmp_path)
    request = s.review_request("bob", task.task_id, claim.id, "d" * 40)
    s.lead_take("review", "general", replace=True, expect="chief:1")
    passed = s.verdict("chief", task.task_id, "d" * 40, "pass", "ok", cause=request.id)
    assert passed.id in {e.id for e in s.inbox("review")}


def test_other_kind_can_join_same_team_and_bind_only_to_different_reviewer(team_board, tmp_path):
    s = team_board
    s.join("codex-review", "opencode", team="codex", opencode_chat="ses_firstchat00000Aab12")
    s.join("also-review", "opencode", team="codex", opencode_chat="ses_otherchat00000Bcd34")
    task = s.create_task("alice", "general", "Review", reviewer="codex-review")
    assert s.task_next("also-review") == []
    denied("not_allowed", s.claim, "also-review", task.task_id, worktree=tmp_path)
    denied("not_allowed", s.task_assign, "alice", task.task_id, builder="also-review")
    s.task_assign("alice", task.task_id, builder="bob")
    claim = s.claim("bob", task.task_id, worktree=tmp_path / "old")
    s._clock.advance(601)
    denied("not_allowed", s.takeover, "also-review", task.task_id, tmp_path / "new", from_claim=claim.id)


def test_unrouted_pages_and_group_boundaries(team_board):
    s = team_board
    for group, code in [
        ("é" * 33, "too_large"),
        ("group\n", "invalid_input"),
        ("two\nlines", "invalid_input"),
    ]:
        denied(code, s.create_task, "alice", "general", "Task", group=group)
    ids = [s.create_task("alice", "general", "Legacy", group="é" * 32).task_id for _ in range(52)]
    s._db.execute("UPDATE tasks SET team=NULL")
    first = s.unrouted_tasks("chief", "general")
    assert [t.id for t in first] == ids[:1:-1]
    assert [t.id for t in s.unrouted_tasks("chief", "general", before=first[-1].id)] == ids[1::-1]
    assert s.task_next("alice") == []


def _ordered_operation(database, method, args, kwargs, start, complete, results):
    with closing(Store(database, clock=FakeClock(100))) as store:
        if start is not None:
            assert start.wait(MUST_HAPPEN), "first transaction did not finish"
        try:
            getattr(store, method)(*args, **kwargs)
            results.put((method, "ok"))
        except BoardError as error:
            results.put((method, error.code))
        finally:
            complete.set()


@pytest.mark.parametrize("replace_first", [True, False])
@pytest.mark.parametrize("operation", ["create_task", "task_assign", "answer", "mark_done"])
def test_role_change_and_writes_in_both_orders(team_board, tmp_path, replace_first, operation):
    s = team_board
    original = s.create_task("alice", "general", "Build", builder="bob", reviewer="review")
    task = original.task_id
    if operation == "mark_done":
        claim = s.claim("bob", task, worktree=tmp_path)
        request = s.review_request("bob", task, claim.id, "a" * 40)
        passed = s.verdict("review", task, "a" * 40, "pass", "OK", cause=request.id)
        action = (operation, ("chief", task), {"merged": "a" * 40, "cause": passed.id})
    elif operation == "answer":
        question = s.ask("bob", task, "@lead", "Proceed?")
        action = (operation, ("chief", question.data["question_id"], "Yes"), {})
    elif operation == "task_assign":
        action = (operation, ("chief", task), {"reviewer": "chief"})
    else:
        action = (operation, ("chief", "general", "Another task"), {"team": "codex"})
    take = ("lead_take", ("review", "general"), {"replace": True, "expect": "chief:1"})
    ctx = multiprocessing.get_context("spawn")
    ready, finished, results = ctx.Event(), ctx.Event(), ctx.Queue()
    first, second = (take, action) if replace_first else (action, take)
    path = tmp_path / "teams.db"
    workers = [
        ctx.Process(target=_ordered_operation, args=(path, *first, None, ready, results)),
        ctx.Process(target=_ordered_operation, args=(path, *second, ready, finished, results)),
    ]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(15)
            assert worker.exitcode == 0
        assert dict(results.get(timeout=MUST_HAPPEN) for _ in workers) == {
            "lead_take": "ok",
            operation: "not_allowed" if replace_first else "ok",
        }
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(2)
        results.close()


def test_repository_root_ownership_overlaps_any_relative_path(team_board):
    s = team_board
    s.create_task("alice", "general", "Own root", owned_files=["./"])
    denied("files_overlap", s.create_task, "alice", "general", "Own leaf", owned_files=["lib/main.py"])


def test_paused_unclaimed_task_keeps_its_file_reservation(team_board, tmp_path):
    s = team_board
    original = s.create_task("alice", "general", "Await scope", owned_files=["pkg"])
    s.decision_ask("chief", original.task_id, "Scope?", "One", ["One", "Two"], cause=original.id)
    ready = s.create_task("alice", "general", "Legacy task")
    s._db.execute("UPDATE tasks SET owned_files=? WHERE id=?", ('["./pkg/code"]', int(ready.task_id[1:])))
    denied("files_overlap", s.claim, "bob", ready.task_id, worktree=tmp_path)


def test_ready_selection_skips_reserved_files_before_applying_limit(team_board, tmp_path):
    s = team_board
    held = s.create_task("alice", "general", "In progress", builder="alice", owned_files=["pkg"])
    s.claim("alice", held.task_id, worktree=tmp_path / "held")
    for i in range(21):
        blocked = s.create_task("alice", "general", f"Legacy {i}", builder="bob")
        s._db.execute("UPDATE tasks SET owned_files=? WHERE id=?", ('["./pkg/x"]', int(blocked.task_id[1:])))
    free = s.create_task("alice", "general", "Free")
    assigned = s.create_task("alice", "general", "Assigned", builder="bob")
    assert [t.id for t in s.task_next("bob")] == [assigned.task_id, free.task_id]
    assert s.claim("bob", ready_channel="general", worktree=tmp_path / "first").task_id == assigned.task_id
    assert s.claim("bob", ready_channel="general", worktree=tmp_path / "second").task_id == free.task_id
    denied("not_found", s.claim, "bob", ready_channel="general", worktree=tmp_path / "none")
