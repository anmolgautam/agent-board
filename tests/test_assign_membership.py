"""Naming a reviewer moves nobody. Naming a builder says whom it moved, and asks before it empties a seat."""

import pytest

from agent_board.api import dispatch
from agent_board.cli_claim import assign_line
from agent_board.cli_errors import fix_line
from test_cross_team_assign import coordinator, denied, membership, teams  # noqa: F401 -- fixture


def _route(store, actor, task, **values):
    reply = dispatch(store, store._agent(actor), "POST", f"/tasks/{task}/assign", values)
    return reply, assign_line({**reply, "action": "assigned"})


@pytest.fixture
def task(teams):  # noqa: F811
    return teams.create_task("ada", "general", "cross", team="claude").task_id


def _moves(store, task):
    return [event for event in store.read_thread("ada", task) if event.type == "team.member"]


@pytest.mark.parametrize("name", ["nia", "pix", "bob"])
def test_the_lead_names_a_reviewer_who_stays_where_it_is(teams, task, name):  # noqa: F811
    team = membership(teams, name)
    reply, line = _route(teams, "ada", task, reviewer=name)
    assert reply["data"]["reviewer"] == name and "membership" not in reply and "\n" not in line
    assert membership(teams, name) == team
    assert coordinator(teams, "cursor") == "nia" and coordinator(teams, "codex") == "bob"
    assert _moves(teams, task) == []


def test_a_reviewer_who_builds_elsewhere_can_still_review(teams, task):  # noqa: F811
    source = teams.create_task("ada", "general", "source", team="cursor", builder="pix").task_id
    _route(teams, "ada", task, reviewer="pix")
    assert membership(teams, "pix") == "cursor" and teams.handoff("ada", source).builder == "pix"


def test_a_builder_who_moves_is_named_in_the_reply(teams, task):  # noqa: F811
    cause = teams.post("ada", task, "bring in another tool").id
    reply, line = _route(teams, "ada", task, builder="pix", cause=cause)
    assert reply["membership"] == [{"agent": "pix", "action": "moved", "from_team": "cursor", "team": "claude", "role": "builder"}]
    assert line.splitlines()[1:] == ["pix moved from team cursor to team claude"]
    assert _route(teams, "ada", task, builder="pix", cause=cause) == (reply, line), "a repeat gives the same reply"
    assert membership(teams, "pix") == "claude"


def test_a_coordinator_is_not_taken_out_of_its_seat_by_accident(teams, task):  # noqa: F811
    refused = denied("not_allowed", _route, teams, "ada", task, builder="nia")
    assert refused.details["why"] == "holds_coordinator_seat"
    text = fix_line(refused, None)
    assert "coordinates its team" in text and "--release-coordinator" in text
    assert membership(teams, "nia") == "cursor" and coordinator(teams, "cursor") == "nia"
    assert teams.handoff("ada", task).builder is None and _moves(teams, task) == []


def test_the_lead_can_take_a_coordinator_out_of_its_seat_on_purpose(teams, task):  # noqa: F811
    reply, line = _route(teams, "ada", task, builder="nia", release_coordinator=True)
    assert reply["membership"][0]["released"] == "cursor"
    assert line.splitlines()[1:] == ["nia moved from team cursor to team claude, and left the coordinator seat of team cursor empty"]
    assert membership(teams, "nia") == "claude" and coordinator(teams, "cursor") is None


def test_an_assignment_without_a_move_says_nothing_about_teams(teams, task):  # noqa: F811
    reply, line = _route(teams, "ada", task, builder="rio")
    assert "membership" not in reply and "\n" not in line


def test_a_later_move_is_not_reported_for_an_earlier_assignment(teams, task):  # noqa: F811
    cause = teams.post("ada", task, "first").id
    reply, _ = _route(teams, "ada", task, builder="rio", cause=cause)
    _route(teams, "ada", task, builder="pix")
    assert _route(teams, "ada", task, builder="rio", cause=cause)[0] == reply
