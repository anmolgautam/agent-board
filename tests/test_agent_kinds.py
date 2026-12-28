from contextlib import closing
from dataclasses import asdict
import json
import sqlite3

import pytest

from agent_board import api, cli_parser, cli_presence, store_migrate, store_schema
from agent_board.errors import InvalidInput, MigrationFailed, SchemaNew
from agent_board.store import Store
from agent_board.store_identity import Session
from agent_board.store_repo import Repository
from agent_board.window import detect_window
from helpers_server import http_board
from test_docs_migrate import seed_v7, _assert_history
from waits import MUST_HAPPEN


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_repository", lambda *args: Repository("repo", "common", "branch"))
    with closing(Store(tmp_path / "board.sqlite")) as db:
        yield db


@pytest.mark.parametrize(
    "kind,tool,stored,label",
    [
        ("other", "Gemini CLI", "other", "Gemini CLI"),
        ("other", None, "other", "Other agent"),
        ("grok", None, "cursor", "Grok Build"),
        ("cursor", None, "cursor", "Grok Build"),
    ],
)
def test_api_join_persists_kind_and_displays_tool(store, kind, tool, stored, label):
    values = {"kind": kind}
    if tool is not None:
        values["tool"] = tool
    session = Session(**api.join(store, values, None))
    agent = store.authenticate(session)
    assert (agent.kind, agent.tool_name) == (stored, tool)
    page = json.loads(json.dumps(asdict(store.who(agent.name, "general"))))
    page["server_started_at"] = 0
    safe = cli_presence.project_who(page)
    assert label in cli_presence.render_who(safe, clean=str)
    resumed = store.resume(session, stored)
    assert store.authenticate(resumed).tool_name == tool


@pytest.mark.parametrize("tool", ["", "a" * 41, "x\ny", "é", "x/y", "x_y", "a\0b", 1])
def test_invalid_tool(store, tool):
    with pytest.raises(InvalidInput):
        store.join("new", "other", tool=tool)
    if isinstance(tool, str):
        with pytest.raises(sqlite3.IntegrityError):
            store._db.execute("INSERT INTO agents(name,kind,channels,tool_name) VALUES('bad','other','[]',?)", (tool,))


@pytest.mark.parametrize("tool", [" ", "A", "x 1.-" * 8])
def test_tool_bounds(store, tool):
    assert store.authenticate(store.join(None, "other", tool=tool)).tool_name == tool
    with pytest.raises(InvalidInput):
        store.join(None, "codex", tool=tool)


@pytest.mark.parametrize("command", ["up", "join"])
def test_cli_accepts_other_and_grok(command):
    parser = cli_parser.parser()
    assert parser.parse_args([command, "--kind", "other", "--tool", "Gemini CLI"]).tool == "Gemini CLI"
    assert parser.parse_args([command, "--kind", "grok"]).kind == "grok"
    assert detect_window({"CURSOR_AGENT": "1"}, "grok").kind == "cursor"


def _seed(db):
    seed_v7(db)
    with db:
        for sql in store_schema.V8_INDEXES:
            db.execute(sql)
        db.execute("INSERT INTO agents(name,kind,channels,owner_hash) VALUES('owner','owner','[]','test')")
        db.execute("INSERT INTO agents(rowid,name,kind,channels,joined_by) VALUES(99,'helper','cursor','[]','alice')")
        db.execute("INSERT INTO sessions(name,handle,secret_hash) VALUES('helper','h','fake')")
        db.execute("PRAGMA user_version=8")


def test_upgrade_populated_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 9)
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(":memory:")) as src, closing(sqlite3.connect(path)) as db:
        _seed(src)
        src.backup(db)
        store_migrate.initialize(db, path, 100)
        assert db.execute("PRAGMA user_version").fetchone() == (9,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        _assert_history(src, db)
        assert db.execute("SELECT rowid FROM agents WHERE name='helper'").fetchone() == (99,)
        (backup,) = tmp_path.glob("copy.sqlite.v8-backup-*")
        with closing(sqlite3.connect(backup)) as saved:
            _assert_history(src, saved)
        with closing(Store(path)) as reopened:
            assert reopened._agent("helper").kind == "cursor"
            reopened.join("new", "other", tool="A")
        monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 8)
        with pytest.raises(SchemaNew):
            store_migrate.initialize(db, path, 101)


def test_interrupted_upgrade_rolls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(store_migrate, "SCHEMA_VERSION", 9)
    path = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(path)) as db:
        _seed(db)
        before = list(db.iterdump())
        db.set_authorizer(lambda a, n, v, *_: sqlite3.SQLITE_DENY if (a, n, v) == (sqlite3.SQLITE_PRAGMA, "user_version", "9") else sqlite3.SQLITE_OK)
        with pytest.raises(MigrationFailed):
            store_migrate.initialize(db, path, 100)
        db.set_authorizer(None)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone() == (8,)
        store_migrate.initialize(db, path, 101)


def test_presence_api_includes_tool(store):
    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import read_presence

    store.join("test", "other", tool="Gemini CLI")
    (row,) = read_presence(store._db, AllBoards(), board="general", before=None, limit=1, now=0)
    assert (row.kind, row.tool_name) == ("other", "Gemini CLI")


def test_whoami_label():
    from agent_board.cli import _identity_line

    row = dict(name="old", handle="h", kind="cursor", channels=[], joined_by=None, saved_claims={})
    assert "Grok Build" in _identity_line(row)


@pytest.mark.parametrize(
    "name", ["cursor-c7", "glm52-board", "x", "codex-1", "builder", "claude-builder", "codex-builder-x", "codex-builder-xy1", "codex-builder-2", "bad_name"]
)
def test_vague_names_suggest_kind_role_focus(store, name):
    with pytest.raises(InvalidInput) as err:
        api.join(store, dict(name=name, kind="codex", role="planner", focus="api"), None)
    assert err.value.details == dict(reason="vague_name", suggestion="codex-planner-api")


def test_new_names_and_twins(store):
    join = lambda **kw: api.join(store, dict(kind="grok", **kw), None)["name"]  # noqa: E731
    assert join() == "grok-builder"
    assert join(name="Grok-Builder-Ui") == "grok-builder-ui"
    assert join(role="builder", focus="ui") == "grok-builder-ui-2"
    assert join(name="grok-builder-ui") == "grok-builder-ui-3"
    for flags in (dict(role="helper"), dict(focus="docs")):
        with pytest.raises(InvalidInput):
            join(name="grok-builder-ui", **flags)
    for tool, prefix in [("Gemini CLI", "gemini"), ("-.", "other"), ("123.4", "123")]:
        assert api.join(store, dict(kind="other", tool=tool), None)["name"] == prefix + "-builder"


def test_long_names_refused_without_truncation(store):
    fields = dict(kind="other", tool="a" * 24)
    assert api.join(store, fields, None)["name"] == "a" * 24 + "-builder"
    for args in (fields, {**fields, "focus": "ui"}, {**fields, "tool": "a" * 27}):
        with pytest.raises(InvalidInput) as err:
            api.join(store, args, None)
        assert err.value.details["reason"] == "vague_name"
        assert len(err.value.details["suggestion"]) <= 32


def test_legacy_resume_and_helper(store):
    from agent_board.errors import NameTaken

    old = store.join("cursor-c7", "cursor", repository=Repository("repo", "common", "branch"))
    with pytest.raises(NameTaken):
        api.join(store, dict(kind="grok", name="cursor-c7"), None)
    values = dict(name=old.name, resume=old.handle, kind="grok", cwd="/")
    proof = Session(**api.join(store, values, old))
    assert proof.name == old.name
    with pytest.raises(InvalidInput):
        api.join(store, dict(kind="codex", name="bad", helper=True), proof)
    assert api.join(store, dict(kind="codex", helper=True), proof)["name"] == "codex-helper"


def test_real_cli_kind_and_refusal(http_board):
    from test_join_cli import invoke, join

    cwd = http_board.repo
    selector = join("join", "--kind", "other", "--tool", "Gemini CLI", "--role", "planner", "--focus", "docs", cwd=cwd)
    assert selector.startswith("gemini-planner-docs@")
    assert "Gemini CLI" in invoke("whoami", identity=selector, cwd=cwd).stdout
    assert "Gemini CLI" in invoke("who", "--channel", "general", identity=selector, cwd=cwd).stdout
    bad = invoke("join", "glm52-board", "--kind", "codex", "--role", "planner", "--focus", "api", cwd=cwd)
    assert bad.returncode != 0 and "vague_name" in bad.stderr and "codex-planner-api" in bad.stderr
    fields = {"name": "wrong", "kind": "grok", "repo": str(cwd), "git_dir": str(cwd / ".git")}
    reply = http_board.call("POST", "/join", unix=True, body=fields)
    assert (reply.status, reply.data) == (400, {"error": "invalid_input", "reason": "vague_name", "suggestion": "grok-builder"})


@pytest.mark.parametrize(
    "kind,extra,name,label",
    [
        ("other", ["--tool", "Gemini CLI"], "gemini-lead", "Gemini CLI"),
        ("grok", [], "grok-lead", "Grok Build"),
        ("other", ["--role", "designer", "--focus", "ui"], "other-designer-ui", "Other agent"),
    ],
)
def test_real_legacy_up_kind(http_board, kind, extra, name, label):
    from test_join_cli import invoke

    cwd = http_board.repo
    reply = invoke("--json", "up", "--kind", kind, *extra, "--branch", "working", cwd=cwd)
    assert reply.returncode == 0, reply.stderr
    result = json.loads(reply.stdout)
    assert result["name"] == name
    assert label in invoke("whoami", identity=name + "@" + result["handle"], cwd=cwd).stdout


def _twin_process(path, barrier, results):
    api._repository = lambda *args: Repository("repo", "common", "branch")
    with closing(Store(path)) as db:
        barrier.wait(timeout=30)
        results.put(api.join(db, {"kind": "codex", "focus": "ui"}, None)["name"])


def test_concurrent_twins(tmp_path):
    import multiprocessing
    from time import monotonic

    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(8), ctx.Queue(maxsize=8)
    path = tmp_path / "race.sqlite"
    Store(path).close()
    procs = []
    try:
        for _ in range(8):
            proc = ctx.Process(target=_twin_process, args=(path, barrier, results))
            proc.start()
            procs.append(proc)
        deadline = monotonic() + 45
        for proc in procs:
            proc.join(max(0, deadline - monotonic()))
            assert proc.exitcode == 0
        base = "codex-builder-ui"
        assert {results.get(timeout=MUST_HAPPEN) for _ in procs} == {base, *(f"{base}-{n}" for n in range(2, 9))}
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=2)
        results.close()


@pytest.mark.parametrize("role", ["lead", "coordinator", "builder", "reviewer", "designer", "planner", "security", "helper"])
def test_each_role_and_case_normalized_focus(store, role):
    values = {"kind": "codex", "role": role, "focus": "Ui"}
    assert api.join(store, values, None)["name"] == f"codex-{role}-ui"


def test_focus_limit(store):
    for n in [2, 20]:
        value = "a" * n
        assert api.join(store, {"kind": "grok", "role": "lead", "focus": value}, None)["name"] == f"grok-lead-{value}"
    for value in ["a", "a" * 21, "éé", "ab2", "-ui"]:
        with pytest.raises(InvalidInput):
            api.join(store, {"kind": "grok", "role": "lead", "focus": value}, None)


@pytest.mark.parametrize("tool", ["Claude Code", "Codex", "Cursor", "Grok Build", "OpenCode", "Owner", "OwnerApp", "x" * 28, "x" * 40])
def test_reserved_and_oversized_slug_hints_are_reachable(store, tool):
    fields = dict(kind="other", tool=tool)
    with pytest.raises(InvalidInput) as err:
        api.join(store, dict(name="wrong", **fields), None)
    assert err.value.details["suggestion"] == "other-builder"
    assert api.join(store, dict(name=err.value.details["suggestion"], **fields), None)["name"] == "other-builder"
    assert api.join(store, dict(kind="codex"), None)["name"] == "codex-builder"


def test_longest_slug_has_reachable_hint(store):
    fields = dict(kind="other", tool="a" * 27)
    with pytest.raises(InvalidInput) as err:
        api.join(store, fields, None)
    assert api.join(store, dict(name=err.value.details["suggestion"], **fields), None)["name"] == "a" * 27 + "-lead"


@pytest.mark.parametrize("kind,tool,label", [("cursor", None, "Grok Build"), ("other", "Gemini CLI", "Gemini CLI"), ("other", None, "Other agent")])
def test_legacy_render(store, kind, tool, label):
    from agent_board.web_presence import _row

    store.join("member", kind, tool=tool)
    (row,) = store.who("member", "general").agents
    assert f"<span>{label}</span>" in _row(row, 0, "general")


@pytest.mark.parametrize(
    "first,second,different",
    [
        ("Gemini CLI", "Aider", True),
        ("Gemini CLI", ".GEMINI-pro", False),
        ("Grok", "Codex", True),
        ("x" * 40, "y" * 40, True),
        (None, "...", False),
        (None, "Aider", True),
    ],
)
def test_model_independence_in_tasks_and_docs(store, first, second, different):
    from agent_board import store_docs
    from agent_board.errors import NotAllowed

    store.join("chief", "claude")
    store.coordinator_take("chief", "general")
    store.join("worker", "other", tool=first)
    store.join("judge", "other", tool=second)
    available = store.create_task("chief", "general", "available", team="other", reviewer="judge")
    assert bool(store.task_next("worker", channel="general")) == different
    task = store.create_task("chief", "general", "bound", team="other", builder="worker").task_id
    doc = store_docs.create(store, "worker", "general", "Guide", "Body", "First").data["doc_id"]
    operations = [
        lambda: store.task_assign("chief", available.task_id, builder="worker"),
        lambda: store.task_assign("chief", task, reviewer="judge"),
        lambda: store_docs.request_review(store, "worker", doc, 1, "judge"),
    ]
    for operation in operations:
        if different:
            operation()
        else:
            with pytest.raises(NotAllowed):
                operation()


def test_public_join_uses_named_store_method(store, monkeypatch):
    def sentinel(*args, **kwargs):
        raise LookupError("named")

    monkeypatch.setattr(store, "join_named", sentinel, raising=False)
    with pytest.raises(LookupError, match="named"):
        api.join(store, {"kind": "codex"}, None)


def test_spawn_card_names():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "skills/agent-board"
    for file in ["SKILL.md", "references/helper.md"]:
        assert "join --helper --role ROLE" in (root / file).read_text()
    assert "--role coordinator" in (root / "references/team-coordinator.md").read_text()
