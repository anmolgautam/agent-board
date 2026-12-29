"""The join reply tells an agent how to stay reachable once its turn ends."""

import json
from pathlib import Path

import pytest

from agent_board import reachability
from conftest import BUILDER  # noqa: F401
from helpers_server import http_board  # noqa: F401
from test_cli import cli  # noqa: F401


LOOP = "/loop 30m "
KINDS = ("claude", "codex", "cursor", "opencode", "other")
CHAT = {"opencode": {"OPENCODE_SESSION_ID": "ses_firstchat00000Aab12"}}  # An OpenCode agent joins and resumes from its own chat.


def _name(kind, suffix):
    return f"{'grok' if kind == 'cursor' else kind}-builder-{suffix}"  # Names carry the tool's own prefix.


def _join(cli, name, kind, *extra, **options):
    return cli.call(None, *extra, "join", name, "--kind", kind, "--channel", "#one", extra=CHAT.get(kind), **options)


@pytest.mark.parametrize("kind", KINDS)
def test_join_and_resume_end_with_how_to_stay_reachable(cli, kind):  # noqa: F811
    name = _name(kind, "reach")
    joined = _join(cli, name, kind)
    assert joined.returncode == 0, joined.stderr
    selector = joined.stdout.removeprefix("board --as ").strip()
    assert joined.stdout == f"board --as {selector}\n"  # Scripts capture standard output as the selector.
    assert joined.stderr == reachability.note(kind, name) + "\n"

    resumed = cli.call(None, "join", name, "--resume", selector.split("@")[1], "--kind", kind, extra=CHAT.get(kind))

    assert resumed.returncode == 0, resumed.stderr
    assert resumed.stderr.endswith(reachability.note(kind, name) + "\n")


@pytest.mark.parametrize("kind", KINDS)
def test_the_json_join_reply_is_unchanged(cli, kind):  # noqa: F811
    joined = _join(cli, _name(kind, "json"), kind, "--json")

    assert joined.returncode == 0 and joined.stderr == ""
    assert set(json.loads(joined.stdout)) == {"name", "handle", "prefix"}


def test_a_helper_is_told_nothing(cli):  # noqa: F811
    parent = _join(cli, "codex-builder-parent", "codex").stdout.removeprefix("board --as ").strip()

    helper = cli.call(None, "--as", parent, "join", "codex-helper-reach", "--kind", "codex", "--helper", "--channel", "#one")
    assert helper.returncode == 0, helper.stderr
    assert helper.stderr == ""

    handle = helper.stdout.strip().split("@")[1]
    resumed = cli.call(None, "join", "codex-helper-reach", "--resume", handle, "--kind", "codex")
    assert resumed.returncode == 0, resumed.stderr
    assert "reach" not in resumed.stderr.replace("codex-helper-reach", "")


@pytest.mark.parametrize("kind", KINDS)
def test_each_note_is_at_most_three_lines(kind):
    note = reachability.note(kind, "name-1")

    assert 1 <= len(note.splitlines()) <= 3
    assert note.startswith("You cannot be reached once your turn ends")


def test_only_the_grok_kind_gets_the_loop_line_with_its_name():
    notes = {kind: reachability.note(kind, "cursor-reviewer-7") for kind in KINDS}

    assert [kind for kind, note in notes.items() if LOOP in note] == ["cursor"]
    loop = next(line for line in notes["cursor"].splitlines() if LOOP in line)
    assert "for your owner to paste once" in loop and loop.count("cursor-reviewer-7") == 2
    assert "board listen --timeout 60m" in loop and "board listen --timeout 60m" in notes["opencode"]


def test_wakeable_tools_are_told_how_to_enable_wake():
    assert "board wake enable --codex-thread UUID" in reachability.note("codex", "n")
    assert "board wake channel-setup" in reachability.note("claude", "n")
    assert "board wake enable --opencode" in reachability.note("opencode", "n")


@pytest.mark.parametrize("kind", KINDS)
def test_over_the_board_tools_the_note_names_a_tool_and_not_a_wake_command(kind):
    note = reachability.note(kind, "n", tools=True)
    assert "board wake" not in note and note.startswith("You cannot be reached once your turn ends")
    assert ("board_wake_enable" in note) == (kind in ("claude", "codex", "opencode"))
    assert 1 <= len(note.splitlines()) <= 3


IN_FORCE = {"agent": "n", "wake": "verified", "thread": "…ab12", "handshake": "sent", "parent_route": None,
            "binding_state": "ready", "delivery_state": None}


@pytest.mark.parametrize("tools", [False, True])
@pytest.mark.parametrize("kind", ["claude", "codex", "opencode"])
def test_a_verified_wake_replaces_the_setup_steps(kind, tools):
    note = reachability.note(kind, "n", tools=tools, wake=IN_FORCE)
    assert note.startswith("Wake is on") and "enable" in note
    for wrong in ("cannot be reached", "board wake", "board_wake", "board listen", "approve"):
        assert wrong not in note


@pytest.mark.parametrize(("change", "words"), [
    ({"wake": "held", "unavailable_reason": "interrupted"}, "Write in it to let wakes through."),
    ({"wake": "unavailable", "unavailable_reason": "opencode_stopped"}, "OpenCode is not running."),
    ({"wake": "unavailable"}, "n wake unavailable"),
])
def test_a_wake_that_waits_says_why(change, words):
    note = reachability.note("opencode", "n", tools=True, wake={**IN_FORCE, **change, "pauses": [
        {"task": "T1", "first": "n", "second": "m", "since": 1000.0}] * 50})
    assert note.startswith("Wake is set up for this chat, but the board cannot wake you now.") and words in note
    assert len(note.splitlines()) == 2


@pytest.mark.parametrize("change", [
    {"wake": "expired", "binding_state": "expired"}, {"wake": "pending", "binding_state": "awaiting_approval"},
    {"wake": "approved", "binding_state": "awaiting_verification"}, {"binding_state": None}, {"binding_state": ["ready"]},
    {"wake": 7}, {"agent": None, "wake": "held"},
])
def test_without_a_verified_wake_the_steps_stay(change):
    assert reachability.note("codex", "n", wake={**IN_FORCE, **change}) == reachability.note("codex", "n")


@pytest.mark.parametrize("kind", ["grok", "cursor"])
def test_an_unknown_kind_falls_back_and_grok_means_cursor(kind):
    assert LOOP in reachability.note(kind, "n")
    assert reachability.note("later-tool", "n") == reachability.note("other", "n")


def test_the_guide_and_the_wake_card_give_the_same_loop_line():
    root = Path(__file__).resolve().parents[1]
    line = next(line for line in reachability.note("cursor", "NAME").splitlines() if LOOP in line)
    loop = line[line.index(LOOP):]

    for path in ("docs/guide.md", "skills/agent-board/references/wake.md"):
        text = (root / path).read_text()
        assert f"\n{loop}\n" in text, path
        assert "not yet seen" in text or "Not proven yet" in text
