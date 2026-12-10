"""The channel lead can place a builder or reviewer on the task team in one assignment."""

from contextlib import closing
import json

import pytest

from agent_board.cli import _Output
from agent_board.client import Client
from agent_board.clock import FakeClock
from agent_board.errors import BoardError, NotInTeam
from agent_board import store_roles
from agent_board.store import Store


def denied(code, operation, *args, **kwargs):
    with pytest.raises(BoardError) as caught:
        operation(*args, **kwargs)
    assert caught.value.code == code
    return caught.value


def membership(store, agent):
    row = store._db.execute("SELECT team FROM team_members WHERE channel='general' AND agent=?", (agent,)).fetchone()
    return None if row is None else row[0]


def coordinator(store, team):
    return store._db.execute("SELECT coordinator FROM teams WHERE channel='general' AND name=?", (team,)).fetchone()[0]


@pytest.fixture
def teams(tmp_path):
    with closing(Store(tmp_path / "teams.db", clock=FakeClock(100))) as store:
        store.join("cleo", "claude")
        store.join("ada", "claude", team="claude")
        store.join("nia", "cursor")
        store.join("bob", "codex")
        store.join("pix", "cursor", team="cursor")
        store.join("rio", "cursor", team="claude")
        store.lead_take("ada", "general")
        yield store


def test_claim_refusal_names_the_team_and_the_fix(teams, tmp_path):
    task = teams.create_task("ada", "general", "cross", team="claude").task_id
    checkout = tmp_path / "nia"
    checkout.mkdir()
    refused = denied("not_in_team", teams.claim, "nia", task, worktree=checkout)
    command = f"board task assign {task} --builder nia"
    assert str(refused) == f"Task {task} is on team claude. Fix: {command}"
    assert refused.details == {"task": task, "team": "claude", "agent": "nia", "role": "builder"}
    assert membership(teams, "nia") == "cursor"
    assert coordinator(teams, "cursor") == "nia"


def test_ada_may_assign_nia_across_teams_and_bob_is_refused(teams, tmp_path):
    task = teams.create_task("ada", "general", "cross", team="claude").task_id
    denied("not_allowed", teams.task_assign, "bob", task, builder="nia")
    assert membership(teams, "nia") == "cursor"
    assert coordinator(teams, "cursor") == "nia"
    event = teams.task_assign("ada", task, builder="nia")
    assert event.author == "ada"
    assert membership(teams, "nia") == "claude"
    assert coordinator(teams, "cursor") is None
    recorded = [item for item in teams.read_thread("ada", task) if item.type == "team.member"]
    assert len(recorded) == 1
    assert recorded[0].author == "ada"
    assert recorded[0].data == {
        "agent": "nia", "action": "moved", "from_team": "cursor", "team": "claude",
        "role": "builder", "released": "cursor",
    }
    assert "nia" in recorded[0].recipients
    checkout = tmp_path / "nia"
    checkout.mkdir()
    assert teams.claim("nia", task, worktree=checkout).agent == "nia"


def test_team_coordinator_cannot_pull_a_builder(teams):
    task = teams.create_task("ada", "general", "cross", team="claude").task_id
    refused = denied("not_in_team", teams.task_assign, "cleo", task, builder="nia")
    assert str(refused) == f"Task {task} is on team claude. Fix: board task assign {task} --builder nia"
    assert membership(teams, "nia") == "cursor"
    assert coordinator(teams, "cursor") == "nia"


def test_coordinator_keeps_a_cross_team_reviewer_and_the_lead_moves_one(teams):
    task = teams.create_task("ada", "general", "cross", team="claude").task_id
    teams.task_assign("cleo", task, reviewer="pix")
    assert membership(teams, "pix") == "cursor"
    assert [item for item in teams.read_thread("ada", task) if item.type == "team.member"] == []
    teams.task_assign("ada", task, reviewer="pix")
    assert membership(teams, "pix") == "claude"
    assert coordinator(teams, "cursor") == "nia"
    recorded = [item for item in teams.read_thread("ada", task) if item.type == "team.member"]
    assert recorded[-1].author == "ada"
    assert recorded[-1].data == {
        "agent": "pix", "action": "moved", "from_team": "cursor", "team": "claude", "role": "reviewer",
    }


def test_lead_adds_a_builder_who_has_no_membership(teams, tmp_path):
    teams._db.execute("DELETE FROM team_members WHERE agent='pix'")
    teams._db.execute("UPDATE agents SET channels=? WHERE name='pix'", (json.dumps(["other"]),))
    task = teams.create_task("ada", "general", "cross", team="claude").task_id
    teams.task_assign("ada", task, builder="pix")
    assert membership(teams, "pix") == "claude"
    channels = json.loads(teams._db.execute("SELECT channels FROM agents WHERE name='pix'").fetchone()[0])
    assert "general" in channels
    recorded = [item for item in teams.read_thread("ada", task) if item.type == "team.member"]
    assert recorded[0].data == {"agent": "pix", "action": "added", "team": "claude", "role": "builder"}
    checkout = tmp_path / "pix"
    checkout.mkdir()
    assert teams.claim("pix", task, worktree=checkout).agent == "pix"


def test_failed_assignment_does_not_keep_a_membership_change(teams):
    clash = teams.create_task("ada", "general", "kinds", team="claude", reviewer="rio").task_id
    denied("not_allowed", teams.task_assign, "ada", clash, builder="pix")
    assert membership(teams, "pix") == "cursor"
    cursor = teams.create_task("ada", "general", "lead", team="cursor").task_id
    denied("lead_cannot_build", teams.task_assign, "ada", cursor, builder="ada")
    assert membership(teams, "ada") == "claude"
    assert coordinator(teams, "claude") == "cleo"


def test_cli_and_client_repeat_the_fix_command(tmp_path, capsys):
    details = {"task": "T1", "team": "claude", "agent": "nia", "role": "builder"}
    _Output(False).error(NotInTeam("ignored", **details))
    assert capsys.readouterr().err.strip() == "not_in_team: Task T1 is on team claude. Fix: board task assign T1 --builder nia"
    client = Client(path=tmp_path / "missing.sock")
    restored = client._domain_error({"error": "not_in_team", **details})
    assert str(restored) == "Task T1 is on team claude. Fix: board task assign T1 --builder nia"
    assert restored.details == details
    assert client._domain_error({"error": "not_in_team", "team": "Claude", "task": "T1", "agent": "nia", "role": "builder"}).details == {}


@pytest.mark.parametrize("role", ["builder", "reviewer"])
def test_lead_cannot_move_an_agent_away_from_an_open_build_on_its_team(teams, role):
    source = teams.create_task("ada", "general", "source", team="cursor", builder="nia").task_id
    target = teams.create_task("ada", "general", "target", team="claude").task_id
    refused = denied("not_allowed", teams.task_assign, "ada", target, **{role: "nia"})
    assert refused.details["why"] == "builds_elsewhere"
    assert membership(teams, "nia") == "cursor"
    assert coordinator(teams, "cursor") == "nia"
    assert teams.handoff("ada", source).builder == "nia"
    assert [item for item in teams.read_thread("ada", target) if item.type == "team.member"] == []


def test_a_task_moving_with_its_builder_does_not_block_the_move(teams):
    task = teams.create_task("ada", "general", "both", team="cursor", builder="nia").task_id
    teams.task_assign("ada", task, team="claude", builder="nia")
    assert membership(teams, "nia") == "claude"
    assert teams.handoff("ada", task).builder == "nia"


def test_stale_refusal_points_to_a_move_and_round_trips(teams, tmp_path):
    task = teams.create_task("ada", "general", "stale", team="claude").task_id
    teams._db.execute("UPDATE tasks SET state='stale' WHERE id=?", (int(task[1:]),))
    row = teams._db.execute("SELECT * FROM tasks WHERE id=?", (int(task[1:]),)).fetchone()
    refused = store_roles.membership_refusal(teams._db, row, "nia", "builder")
    command = f"board task assign {task} --team cursor --builder nia --cause <event>"
    assert str(refused) == f"Task {task} is on team claude. Fix: {command}"
    assert refused.details == {
        "task": task, "team": "claude", "agent": "nia", "role": "builder", "recovery": "move", "to_team": "cursor",
    }
    restored = Client(path=tmp_path / "missing.sock")._domain_error({"error": "not_in_team", **refused.details})
    assert str(restored) == str(refused) and restored.details == refused.details


def test_lead_assigns_a_channel_member_as_reviewer_on_an_unrouted_task(teams):
    task = teams.create_task("ada", "general", "legacy", team="claude").task_id
    teams._db.execute("UPDATE tasks SET team=NULL WHERE id=?", (int(task[1:]),))
    teams.task_assign("ada", task, reviewer="pix")
    assert teams.handoff("ada", task).reviewer == "pix"
    assert membership(teams, "pix") == "cursor"


@pytest.mark.parametrize("role", [["builder"], {"builder": 1}, 3])
def test_malformed_refusal_role_keeps_the_generic_error(tmp_path, role):
    client = Client(path=tmp_path / "missing.sock")
    restored = client._domain_error({"error": "not_in_team", "task": "T1", "agent": "nia", "role": role})
    assert isinstance(restored, NotInTeam) and restored.details == {}
