"""`board status`: the answer first, then the facts, then each problem with its next step."""

from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from agent_board import BUILD_HEADER, cli, cli_lifecycle, cli_status, release, server_status
from agent_board.client import Client, InvalidResponse
from agent_board.paths import Paths
from agent_board.pickup_runtime import PickupRuntime
from agent_board.store import Store
from conftest import BUILDER, OBSERVER, OWNER, REVIEWER
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_health import _assignments, _second_project

HOUR = 3_600
NOW = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def this_computer(tmp_path, monkeypatch):
    """A computer without any app, so that no test looks at the person's own setup."""
    home = tmp_path / "person"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(release, "which", lambda command: None)
    monkeypatch.setattr(release, "_SYSTEM_APPS", tmp_path / "no-apps")
    return home


@pytest.fixture
def status(monkeypatch, capsys):
    def run(*args, terminal=True):
        monkeypatch.setattr(cli_lifecycle, "owner_terminal", lambda: terminal)
        monkeypatch.setattr(sys, "argv", ["board", *args, "status"])
        code = cli.main()
        shown = capsys.readouterr()
        return code, shown.out, shown.err

    return run


@pytest.fixture
def running(http_board):  # noqa: F811
    Paths().save_owner_token(http_board.tokens[OWNER])
    return http_board


def _selector(board, agent):
    return board.tokens[agent].partition(".")[0]


class _Direct:
    """The store behind the running server, for facts that no request can make."""

    def __init__(self, store):
        self.store = store


def _hidden_project(board, agent=BUILDER, name="#hidden"):
    with closing(Store(board.database, clock=board.clock)) as store:
        _second_project(_Direct(store), name, agents=(agent,))
        _assignments(_Direct(store), name, agent, 1)


def test_a_stopped_board_is_the_one_problem(status):
    code, out, _ = status()
    assert (code, out) == (1, "1 problem.\n1. The board is not running.\n   Start it: board up\n")
    code, out, _ = status("--json", terminal=False)
    assert code == 1 and json.loads(out) == {"running": False, "apps": []}


def test_all_is_well(status, running):
    code, out, err = status()
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[0] == "All is well."
    assert lines[1].startswith("Board             running")
    assert lines[2:] == [
        f"Projects          {CHANNEL}", "Waiting work      no agent with open work is out of reach",
        "Needs you         nothing",
    ]


def test_a_new_board_names_the_first_step(status, running):
    with sqlite3.connect(running.database) as db:
        db.execute("DELETE FROM team_members")
    db.close()
    code, out, _ = status()
    assert code == 0 and "Waiting work      no agents yet\n" in out and "No project yet" not in out
    code, lines = _render(projects=[], agents=0)
    assert (code, lines) == (0, [
        "All is well.", "Board             running, version 0.4.0", "No project yet. In its folder run: board init",
    ])


def test_each_problem_comes_with_its_next_step_and_without_the_title(status, running):
    task = running.create()["task_id"]
    running.clock.advance(HOUR)
    code, out, _ = status()
    assert code == 1
    assert out.startswith("1 problem.\n")
    assert f"1. {BUILDER} has not picked up {task} since " in out and f"({CHANNEL}).\n" in out
    assert "\n   Open its Codex chat and paste: Check the board.\n" in out
    code, out, _ = status("--json")
    report = json.loads(out)
    assert code == 1 and "Clear old tool results" not in out
    assert (report["running"], report["scope"], report["problems"]) == (True, "all", {"count": 1, "capped": False})
    assert report["unreachable"]["items"][0]["subject"] == {"kind": "task", "id": task}


def test_the_command_and_the_page_say_why_codex_cannot_be_woken(status, running, monkeypatch):
    monkeypatch.setattr(PickupRuntime, "codex_reason", property(lambda self: "codex_no_answer"))
    running.create()
    with sqlite3.connect(running.database) as db:
        db.executemany(
            """INSERT INTO wake_targets(agent,method,thread_uuid,state,session_handle,set_at,generation,generation_floor)
               SELECT ?,'codex_queue','a-synthetic-thread','approved',handle,1,0,1 FROM sessions WHERE name=?""",
            [(BUILDER, BUILDER)],
        )
    db.close()
    rows = running.ok("GET", "/api/v1/presence", headers=running.owner_headers())["items"]
    before = next(row for row in rows if row["name"] == BUILDER)
    words = "Codex wake is off. Codex did not answer in time. The board checks again by itself."
    # The row says already that Codex wake is off.
    assert before["fix"] == {"say": words.removeprefix("Codex wake is off. "), "text": None, "kind": None, "then": None}
    assert before["wake"]["unavailable_reason"] == "codex_unavailable"
    running.clock.advance(HOUR)
    assert f"\n   Open its Codex chat and paste: Check the board.\n   {words}\n" in status()[1]
    rows = running.ok("GET", "/api/v1/presence", headers=running.owner_headers())["items"]
    assert next(row for row in rows if row["name"] == BUILDER)["fix"]["then"] == words


def test_the_page_and_the_command_give_the_same_numbers(status, running):
    running.create()
    task, claim = running.start()
    running.question(task, claim)
    running.clock.advance(HOUR)
    lane = running.ok("GET", "/api/v1/lane", headers=running.owner_headers())["needs_you"]
    report = json.loads(status("--json")[1])
    assert report["needs_you"] == {"count": lane["count"], "capped": lane["capped"]}
    assert report["problems"] == lane["problems"]
    titled = [{**item, "subject": {key: value for key, value in item["subject"].items() if key != "title"}}
              for item in lane["unreachable"]["items"]]
    assert report["unreachable"] == {"count": lane["unreachable"]["count"], "items": titled}
    assert report["for_you"] == [{"board": CHANNEL, "merges": 0, "decisions": 1, "wake_requests": 0}]


def test_an_agent_sees_its_own_projects_and_never_hears_of_another(status, running):
    _hidden_project(running)
    running.clock.advance(HOUR)
    code, out, _ = status("--as", _selector(running, OBSERVER), terminal=False)
    assert code == 0 and "#hidden" not in out and BUILDER not in out
    code, out, _ = status("--json", "--as", _selector(running, OBSERVER), terminal=False)
    report = json.loads(out)
    assert (report["scope"], [project["id"] for project in report["projects"]]) == ("own", [CHANNEL])
    assert "#hidden" not in out
    assert "#hidden" in status()[1]


def test_an_agent_cannot_use_the_route_of_the_owner_nor_the_owner_the_one_of_an_agent(running):
    assert running.call("GET", "/owner/status", as_agent=OBSERVER).status == 401
    owner = {"Authorization": f"Owner {running.tokens[OWNER]}"}
    assert running.call("GET", "/status", headers=owner, unix=True).status == 401
    assert running.call("GET", "/owner/status", headers={"Authorization": "Owner wrong"}, unix=True).status == 401
    assert running.call("GET", "/status?board=x", as_agent=OBSERVER).status == 400
    assert running.call("GET", "/owner/status?board=x", headers=owner, unix=True).status == 400
    # The port of the page answers neither. It sends a visitor to the sign-in page.
    for path in ("/status", "/owner/status"):
        reply = running.call("GET", path, headers=owner)
        assert (reply.status, reply.data) == (303, {}), path


def test_asking_changes_nothing_but_the_agents_own_sign_of_life(running):
    running.create()

    def stored():
        with closing(Store(running.database, clock=running.clock)) as store:
            return [store._db.execute(f"SELECT count(*), max(id) FROM {table}").fetchone()[:] for table in ("events", "pickups", "claims")]

    before = stored()
    running.ok("GET", "/owner/status", headers={"Authorization": f"Owner {running.tokens[OWNER]}"}, unix=True)
    running.ok("GET", "/status", as_agent=BUILDER)
    assert stored() == before


def test_an_agent_that_asks_is_back(status, running):
    running.create()
    running.clock.advance(HOUR)
    assert status()[0] == 1
    assert status("--as", _selector(running, BUILDER), terminal=False)[0] == 0
    assert status()[0] == 0


def test_a_long_answer_keeps_the_projects_that_need_something(status, running, monkeypatch):
    for number in range(12):
        _hidden_project(running, name=f"#p{number:02}")
    monkeypatch.setattr(server_status, "PROJECT_LIMIT", 12)
    running.clock.advance(HOUR)
    report = json.loads(status("--json")[1])
    assert [project["id"] for project in report["projects"]] == [f"#p{number:02}" for number in range(12)]
    assert report["projects_more"] == 1
    assert (report["problems"]["count"], report["unreachable"]["count"], len(report["unreachable"]["items"])) == (12, 12, 10)
    assert "\nand 2 more\n" in status()[1] + "\n"


@pytest.mark.parametrize("build", ["same", "another"])
def test_a_refusal_is_told_as_it_is(status, running, monkeypatch, build):
    if build == "another":
        monkeypatch.setattr(cli_status, "build_id", lambda: "0" * 16)
    Paths().save_owner_token("wrong")
    code, out, err = status()
    assert (code, out) == (3, "") and "older" not in err and err


def test_without_a_terminal_or_a_selector_only_this_computer_is_shown(status, running):
    running.create()
    running.clock.advance(HOUR)
    code, out, _ = status(terminal=False)
    assert code == 3
    assert out.splitlines() == ["Board             running", "For the projects, run it in your own terminal, or with --as."]


def test_the_command_cannot_say_right_after_a_restart(status, running, monkeypatch):
    running.create()
    running.clock.advance(HOUR)
    monkeypatch.setattr(server_status, "snapshot_activity", _just_started(running))
    code, out, _ = status()
    assert code == 3
    assert out.startswith("The board cannot say yet. Try again in a minute.\n")
    assert f"Cannot say now    {CHANNEL}\n" in out and "All is well" not in out and "Needs you" not in out


def _just_started(board):
    from dataclasses import replace

    from agent_board.server_presence import snapshot_activity

    return lambda service: replace(snapshot_activity(service), started_at=board.clock.now())


def test_a_board_that_does_not_answer_is_neither_well_nor_stopped(status, monkeypatch):
    def silent(paths):
        raise InvalidResponse()

    monkeypatch.setattr(release, "probe_server_build", silent)
    code, out, _ = status()
    assert code == 3 and "cannot say" in out and "does not answer" in out


def test_another_build_is_a_fact_and_not_a_problem(status, running, monkeypatch):
    monkeypatch.setattr(cli_status, "build_id", lambda: "0" * 16)
    code, out, _ = status()
    assert code == 0 and "It is another build than this command. Restart it: board down && board up" in out


def test_a_board_without_this_question_says_how_to_get_it(status, running, monkeypatch):
    monkeypatch.setattr(cli_status, "build_id", lambda: "0" * 16)
    request = Client.request

    def older(self, method, path, /, **fields):
        return request(self, method, "/slots/who" if path == "/owner/status" else path, **fields, unknown="x")

    monkeypatch.setattr(Client, "request", older)
    code, out, _ = status()
    assert code == 3 and out.startswith("The board cannot say: it is older than this command.\n")
    assert "board down && board up" in out


def test_the_apps_on_this_computer_are_shown_without_changing_them(status, this_computer):
    for folder in (".claude/skills", ".codex/skills", ".config/opencode/skills"):
        (this_computer / folder).mkdir(parents=True)
    source = release.packaged_skill()
    for folder in (".claude", ".config/opencode"):
        (this_computer / folder / "skills" / "agent-board").symlink_to(source)
    (this_computer / ".claude.json").write_text(json.dumps({"mcpServers": {"agent-board": {"command": "board", "args": ["mcp"]}}}))
    before = _files(this_computer)
    apps = json.loads(status("--json")[1])["apps"]
    assert apps == [
        {"app": "Claude", "skill": True, "tools": True}, {"app": "Codex", "skill": False, "tools": False},
        {"app": "OpenCode", "skill": True, "tools": None},
    ]
    assert _files(this_computer) == before


def test_a_setup_file_that_cannot_be_read_is_not_called_missing(status, this_computer):
    (this_computer / ".claude/skills").mkdir(parents=True)
    (this_computer / ".claude/skills/agent-board").symlink_to(release.packaged_skill())
    (this_computer / ".claude.json").write_text("{ broken")
    assert json.loads(status("--json")[1])["apps"] == [{"app": "Claude", "skill": True, "tools": None}]


def _files(root: Path):
    return {path: path.read_bytes() if path.is_file() else None for path in sorted(root.rglob("*")) if not path.is_symlink()}


def test_apps_that_stand_the_same_share_a_line():
    apps = [{"app": "Claude", "skill": True, "tools": True}, {"app": "Codex", "skill": True, "tools": True},
            {"app": "Grok Build", "skill": True, "tools": False}, {"app": "OpenCode", "skill": True, "tools": None}]
    assert cli_status._facts("0.4.0", False, apps) == [
        "Board             running, version 0.4.0",
        "Apps              Claude, Codex: set up. Grok Build: board tools missing. OpenCode: skill set up",
    ]


FIX = {"say": "Open its Codex chat and paste:", "text": "Check the board.", "kind": "paste", "then": None}


def _item(**over):
    return {
        "agent": "claude-juno", "app": "Claude", "board": "lantern", "state": "not_reachable", "work": "review",
        "subject": {"kind": "task", "id": "T28"}, "since": "2026-12-29T12:05:00Z", "picked_up_at": None, "last_seen_at": None,
        "helper_of": None, "more": 0, "fix": FIX, **over,
    }


def _report(**over):
    return {
        "version": "0.4.0", "scope": "all", "problems": {"count": 0, "capped": False}, "needs_you": {"count": 0, "capped": False},
        "projects": [{"id": "harbor", "needs_you": {"count": 0, "capped": False}}], "projects_more": 0, "agents": 5,
        "unreachable": {"count": 0, "items": []}, "wakes": {"count": 0, "over": 0, "items": []}, "for_you": [], "for_you_more": 0, **over,
    }


def _render(**over):
    return cli_status.render(_report(**over), outdated=False, apps=[], now=NOW)


@pytest.fixture
def utc(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(("over", "line"), [
    ({}, "claude-juno has not picked up the review of T28 since 12:05 (lantern)."),
    ({"work": "assignment", "since": "2026-12-27T09:01:00Z"}, "claude-juno has not picked up T28 since 27 Dec, 09:01 (lantern)."),
    ({"picked_up_at": "2026-12-29T14:04:00Z"}, "claude-juno picked up the review of T28 today at 14:04, no result yet (lantern)."),
    ({"work": "claim", "picked_up_at": "2025-12-28T14:04:00Z"}, "claude-juno took T28 on 28 Dec 2025 at 14:04, no result yet (lantern)."),
    ({"work": "question", "picked_up_at": "2026-12-29T14:04:00Z"},
     "claude-juno picked up the question in T28 today at 14:04, no answer yet (lantern)."),
    ({"state": "no_answer"}, "claude-juno was sent the review of T28 today at 12:05, no answer yet (lantern)."),
    ({"work": "fix", "more": 1}, "claude-juno has not picked up the findings on T28 since 12:05 and 1 more piece of work (lantern)."),
])
def test_the_line_claims_only_what_is_stored(utc, over, line):
    code, lines = _render(problems={"count": 1, "capped": False}, unreachable={"count": 1, "items": [_item(**over)]})
    assert code == 1 and f"1. {line}" in lines


def test_wakes_that_ran_out_are_problems_and_those_that_end_soon_are_not(utc):
    wake = {"agent": "codex-fern", "app": "Codex", "board": "lantern", "ends_at": "2026-12-29T11:10:00Z", "over": True, "fix": FIX}
    soon = {**wake, "agent": "codex-otto", "ends_at": "2026-12-30T09:00:00Z", "over": False}
    code, lines = _render(
        problems={"count": 1, "capped": False}, needs_you={"count": 2, "capped": False}, wakes={"count": 2, "over": 1, "items": [wake, soon]},
    )
    assert (code, lines[0]) == (1, "1 problem.")
    assert "1. codex-fern: its wake ran out today at 11:10 (lantern)." in lines
    assert not any("codex-otto" in line for line in lines if line[0:1].isdigit())
    assert "Soon: the wake of codex-otto runs out on 30 Dec at 09:00 (lantern)." in lines


def test_a_long_list_says_how_much_is_missing(utc):
    items = [_item(agent=f"agent-{number}") for number in range(10)]
    _, lines = _render(
        problems={"count": 12, "capped": True}, unreachable={"count": 12, "items": items},
        projects=[{"id": f"p{n:02}", "needs_you": {"count": 0, "capped": n == 3}} for n in range(12)], projects_more=5,
    )
    assert lines[0] == "At least 12 problems."
    assert "and 2 more" in lines
    assert any(line.endswith("p09 and 7 more") for line in lines)
    assert "Cannot say now    p03" in lines


def test_what_waits_for_the_owner_is_no_problem(utc):
    waiting = [{"board": "lantern", "merges": 1, "decisions": 2, "wake_requests": 0}]
    code, lines = _render(needs_you={"count": 3, "capped": False}, for_you=waiting)
    assert (code, lines[0], lines[-1]) == (0, "All is well.", "Also for you: 1 task to merge, 2 questions to decide (lantern).")
    assert not any(line.startswith("Needs you") for line in lines)
    _, lines = _render(scope="own", needs_you={"count": 3, "capped": False}, for_you=waiting)
    assert lines[-1] == "Also for the owner: 1 task to merge, 2 questions to decide (lantern)."


def test_a_name_can_never_steer_the_terminal(utc):
    _, lines = _render(
        problems={"count": 1, "capped": False}, unreachable={"count": 1, "items": [_item(board="lan\x1b[2Jtern\nAll is well.")]},
    )
    assert not any("\x1b" in line or "\n" in line for line in lines)


@pytest.mark.parametrize("broken", [{"problems": 3}, {"unreachable": {"count": 1, "items": [{}]}}, {"projects": None}, {"version": 4}])
def test_an_answer_that_cannot_be_read_is_refused_and_never_well(broken):
    with pytest.raises(InvalidResponse):
        _render(**broken)
