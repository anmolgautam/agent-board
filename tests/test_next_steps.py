"""The sentences that tell a person what to do next. Each names a step that can be taken, and none claims too much."""

from dataclasses import replace
from itertools import product

import pytest

from agent_board import cli_opencode, next_steps
from agent_board.cli_pickup import wake_text
from agent_board.errors import NotAllowed
from agent_board.health_read import WakeView
from agent_board.next_steps import Case, Chat, Fix, Lead
from agent_board.store_wake_limit import LimitHold
from conftest import BUILDER, COORDINATOR, OBSERVER
from test_health import BOARD, DAY, HOUR, desk  # noqa: F401

FERN = Chat("codex-fern", "Codex")
IRIS = Chat("claude-iris", "Claude")
CASE = Case(
    chat=FERN, project="lantern", work="review", subject="T28", wakeable=True, waits_for_approval=False, chat_gone=False,
    silent_for_a_day=False, parent=None, lead=Lead(IRIS),
)


def test_an_app_that_the_board_can_start_only_has_to_look(desk):  # noqa: F811
    assert next_steps.reach(CASE) == Fix("Open its Codex chat and paste:", "Check the board.", "paste")


def test_an_app_without_wake_also_has_to_keep_listening():
    case = replace(CASE, chat=Chat("grok-pike", "Grok Build"), wakeable=False)
    assert next_steps.reach(case) == Fix("Open its Grok Build chat and paste:", "Check the board and keep listening.", "paste")


def test_an_app_whose_name_is_not_known_is_not_called_other_agent():
    case = replace(CASE, chat=Chat("pike", next_steps.app_label("other", None)), wakeable=False, silent_for_a_day=True)
    fix = next_steps.reach(case)
    assert fix.say == "Open its chat and paste:"
    assert fix.then.startswith("If that chat is still there, open it again.")


def test_an_open_wake_request_comes_first():
    assert next_steps.reach(replace(CASE, waits_for_approval=True)) == Fix(
        "Approve its wake request. Run this in your own terminal:", "board wake approve codex-fern", "run",
        "After that the board starts it for the work that waits.",
    )


@pytest.mark.parametrize(("work", "text"), [
    ("review", "has not finished the review of T28."), ("doc_review", "has not finished the review of T28."),
    ("assignment", "has not finished T28."), ("fix", "has not finished T28."), ("claim", "has not finished T28."),
    ("answer", "has not finished T28."), ("question", "has not answered the question in T28."),
])
def test_a_helper_is_reached_through_the_agent_that_runs_it(work, text):
    fix = next_steps.reach(replace(CASE, work=work, parent=IRIS))
    assert fix.say == "claude-iris runs this helper. Open the Claude chat of claude-iris and paste:"
    assert fix.text == f"Check the board. Your helper codex-fern {text}"


def test_after_a_day_there_is_a_second_way_that_promises_no_list_of_chats():
    fix = next_steps.reach(replace(CASE, silent_for_a_day=True))
    assert fix.then == (
        "If that chat is still in Codex, open it again. If it is gone, tell claude-iris: Give the review of T28 to another agent."
    )


@pytest.mark.parametrize("over", [{"chat": IRIS}, {"parent": IRIS}, {"lead": Lead(None)}])
def test_nobody_is_sent_to_a_lead_who_is_missing_or_is_the_one_we_look_for(over):
    then = next_steps.reach(replace(CASE, silent_for_a_day=True, **over)).then
    assert then.endswith("open it again.") and "tell" not in then


GONE = replace(CASE, chat=Chat("sage", "OpenCode"), chat_gone=True)


def test_work_of_a_chat_that_is_gone_goes_to_the_lead():
    assert next_steps.reach(GONE) == Fix(
        "Its chat no longer exists. Paste to claude-iris, who leads this project:", "Give the review of T28 to another agent.", "paste",
    )


def test_a_lead_who_is_silent_too_gets_both_steps():
    assert next_steps.reach(replace(GONE, lead=Lead(IRIS, reached=False))) == Fix(
        "Its chat no longer exists. claude-iris leads this project and cannot be reached either. "
        "Open the Claude chat of claude-iris and paste:",
        "Check the board, then give the review of T28 to another agent.", "paste",
    )


def test_a_project_that_nobody_leads_gets_a_new_lead():
    fix = next_steps.reach(replace(GONE, lead=Lead(None)))
    assert fix.say == "Its chat no longer exists. Nobody leads this project. Open a new chat in its folder and paste:"
    assert fix.text == "Use the agent-board skill, join channel lantern and take its lead. Then check the board."


def test_a_lead_whose_chat_is_gone_can_be_replaced_where_the_board_allows_it():
    sage = Lead(GONE.chat, reached=False, chat_gone=True)
    fix = next_steps.reach(replace(GONE, lead=sage))
    assert fix.say == "The chat of sage no longer exists. Open a new chat in this project's folder and paste:"
    assert "I approve that you replace sage as its lead" in fix.text


def test_no_takeover_is_printed_where_the_board_refuses_it():
    fix = next_steps.reach(replace(GONE, lead=Lead(GONE.chat, chat_gone=True, replaceable=False)))
    assert (fix.text, fix.kind, fix.then) == (None, None, None)
    assert "cannot get another lead in this version" in fix.say and "replace" not in fix.say


def test_the_board_decides_by_its_control_project_and_not_by_the_order(desk):  # noqa: F811
    """The lead of the control project cannot be replaced while it has a window. The guide is then the only way."""
    task, _ = desk.board.start()
    desk.store.ask(BUILDER, task, "lead", "Which folder?")
    desk.as_kind(COORDINATOR, "opencode")
    desk.wake(COORDINATOR, "opencode_session", "stale", generation=0)
    desk.later(HOUR)
    desk.write("DELETE FROM board_control")
    assert "I approve that you replace" in desk.item(COORDINATOR).fix.text
    desk.write("INSERT INTO board_control(singleton,channel) VALUES (1,?)", BOARD)
    assert desk.item(COORDINATOR).fix.text is None
    generation = desk.store._db.execute("SELECT generation FROM channels WHERE channel=?", (BOARD,)).fetchone()[0]
    expect = f"{COORDINATOR}:{generation}"
    with pytest.raises(NotAllowed, match="control channel lead"):
        desk.store.lead_take(OBSERVER, BOARD, replace=True, expect=expect)
    desk.write("UPDATE sessions SET ended_at=? WHERE name=?", desk.clock.now(), COORDINATOR)
    assert desk.store.lead_take(OBSERVER, BOARD, replace=True, expect=expect).holder == OBSERVER


def test_the_answer_is_built_from_what_the_board_stored(desk):  # noqa: F811
    task = desk.board.create()
    desk.later(DAY)
    assert desk.item(BUILDER).fix == Fix(
        "Open its Codex chat and paste:", "Check the board.", "paste",
        f"If that chat is still in Codex, open it again. If it is gone, tell {COORDINATOR}: Give {task} to another agent.",
    )
    desk.helper(BUILDER, OBSERVER)
    assert desk.item(BUILDER).fix.say.startswith(f"{OBSERVER} runs this helper.")
    desk.helper(BUILDER, None)
    desk.wake(BUILDER, state="pending", generation=0)
    assert desk.item(BUILDER).fix.kind == "run"


@pytest.mark.parametrize(("kind", "wake", "text"), [
    ("codex", WakeView("verified"), None),
    ("codex", WakeView("verified", limit=LimitHold("day", 9.0, 1, 1)), "Check the board."),
    ("codex", WakeView("pending"), "board wake approve codex-fern"),
    ("codex", WakeView("approved"), "Check the board."),
    ("codex", WakeView("expired"), "Turn wake on again."),
    ("codex", WakeView("off"), "Turn wake on."),
    ("opencode", WakeView("stale"), "Turn wake on."),
    ("opencode", WakeView("unavailable", "wake_on_hold"), "Check the board."),
    ("claude", WakeView("expired"), "Run board wake channel-setup with your own selector and show me what it prints."),
    ("claude", WakeView("off"), "Run board wake channel-setup with your own selector and show me what it prints."),
    ("claude", WakeView("unavailable", "terminal_channel_required"), "Check the board and keep listening."),
    ("claude", WakeView("unavailable", "channel_disconnected"), None),
    ("codex", WakeView("unavailable", "codex_unavailable"), None),
    ("other", WakeView("unavailable", "unsupported_tool"), "Check the board and keep listening."),
    ("codex", WakeView("unavailable", "other_project"), "Check the board and keep listening."),
])
def test_each_state_of_a_wake_has_its_own_next_step(kind, wake, text):
    fix = next_steps.reachable_again(FERN, kind, wake)
    assert (fix.text if fix else None) == text
    assert (fix is None) == wake.works


# Why the board cannot start the chat now.

RESTART = "then run board down and board up."
CODEX_OFF = {
    "codex_not_set_up": ("Codex wake is not set up on this computer.", "The guide says how, under Wake a Codex window."),
    "codex_not_allowed": ("The program named in codex-path is missing, or other users of this computer can change it, its folder or codex-path.",
                          f"Repair that, {RESTART}"),
    "codex_too_old": ("Codex is too old for wake: it needs Codex CLI 0.171.0 or later.", f"Update Codex, {RESTART}"),
    "codex_no_version": ("The Codex program did not say its version.", f"Repair or reinstall it, {RESTART}"),
    "codex_no_answer": ("Codex did not answer in time.", "The board checks again by itself."),
}


START = "and then to run board down and board up."
ASKS = {
    "codex_not_set_up": "Ask your owner to set it up; the guide says how, under Wake a Codex window.",
    "codex_not_allowed": f"Ask your owner to repair that, {START}",
    "codex_too_old": f"Ask your owner to update Codex, {START}",
    "codex_no_version": f"Ask your owner to repair or reinstall it, {START}",
    "codex_no_answer": "The board checks again by itself.",
}


def _alone(cause):
    """The words for the owner where nothing beside them says that this is about waking Codex."""
    words = " ".join(CODEX_OFF[cause])
    return words if words.startswith("Codex wake is ") else f"Codex wake is off. {words}"


SAGE = Chat("sage", "OpenCode")
ARCHIVED = "That chat is archived. Restore it to wake it."
REVERT = "Finish or undo the revert in OpenCode."


@pytest.mark.parametrize("cause", CODEX_OFF)
def test_the_owner_reads_what_is_wrong_with_codex_and_what_to_do(cause):
    off, words = WakeView("unavailable", "codex_unavailable", cause=cause), _alone(cause)
    assert next_steps.reach_parent(FERN, cause).then == next_steps.ending_wake(FERN, cause).then == words
    # The row on the Agents page says already that Codex wake is off.
    assert next_steps.reachable_again(FERN, "codex", off) == Fix(" ".join(CODEX_OFF[cause]))
    assert next_steps.reach(replace(CASE, cause=cause)) == Fix("Open its Codex chat and paste:", "Check the board.", "paste", words)
    assert "owner" not in words


def _shown(cause):
    reply = {"agent": "sage", "wake": "unavailable", "thread": None, "handshake": None, "parent_route": None}
    return wake_text("show", {**reply, "unavailable_reason": cause})


@pytest.mark.parametrize("cause", CODEX_OFF)
def test_an_agent_reads_the_same_and_asks_its_owner(cause):
    """Only the owner can change the program or restart the board. Nobody has to do anything when the board checks again."""
    assert _shown(cause).endswith(f" | {CODEX_OFF[cause][0]} {ASKS[cause]}")


def test_the_reason_comes_before_the_second_way():
    fix = next_steps.reach(replace(CASE, cause="codex_no_answer", silent_for_a_day=True))
    assert fix.then.startswith(f"{_alone('codex_no_answer')} If that chat is still in Codex, open it again. If it is gone, tell ")


def test_a_reason_that_this_version_does_not_know_changes_no_step():
    assert next_steps.reach(replace(CASE, cause="codex_newer")) == next_steps.reach(CASE)
    general = Fix("The guide names the settings under Wake a Codex window.")
    for cause in (None, "codex_newer"):
        assert next_steps.reachable_again(FERN, "codex", WakeView("unavailable", "codex_unavailable", cause=cause)) == general


@pytest.mark.parametrize(("cause", "words"), [("revert", REVERT), ("opencode_archived", ARCHIVED)])
def test_what_must_happen_in_the_chat_comes_before_the_line_to_paste(cause, words):
    own = Fix(f"Open its OpenCode chat. {words} Then paste:", "Check the board.", "paste")
    assert next_steps.reachable_again(SAGE, "opencode", WakeView("unavailable", "wake_on_hold", cause=cause)) == own
    held = replace(CASE, chat=SAGE, cause=cause)
    # The board has seen this chat, so nobody is told what to do if it is gone.
    assert next_steps.reach(held) == next_steps.reach(replace(held, silent_for_a_day=True)) == own
    parent = f"sage runs this helper. Open the OpenCode chat of sage. {words} Then paste:"
    assert next_steps.reach(replace(CASE, parent=SAGE, cause=cause)).say == next_steps.reach_parent(SAGE, cause).say == parent
    lead = next_steps.reach(replace(GONE, lead=Lead(Chat("iris", "OpenCode"), reached=False, cause=cause)))
    assert lead.say == ("Its chat no longer exists. iris leads this project and cannot be reached either. "
                        f"Open the OpenCode chat of iris. {words} Then paste:")


def test_a_stopped_chat_gets_the_line_and_the_reason():
    """A person writes in it with that very line. Until then the board stays out of the chat."""
    fix = next_steps.reachable_again(SAGE, "opencode", WakeView("unavailable", "wake_on_hold", cause="interrupted"))
    assert fix == Fix("Open its OpenCode chat and paste:", "Check the board.", "paste",
                      "The chat was interrupted. Write in it to let wakes through.")


@pytest.mark.parametrize("cause", sorted(cli_opencode.WAITS))
def test_the_step_and_wake_show_use_the_same_words_for_an_opencode_chat(cause):
    words = next_steps.why_not_now(cause)
    assert words is not None and words in _shown(cause)
    fix = next_steps.reach(replace(CASE, chat=SAGE, cause=cause))
    assert f"{fix.say} {fix.then}".count(words) == 1


def test_a_chat_that_is_gone_is_never_asked_to_turn_wake_on():
    assert next_steps.reachable_again(FERN, "opencode", WakeView("stale", chat_gone=True)) == Fix("Its chat no longer exists.")


def _every_sentence():
    long = Chat("a" * 32, "Grok Build")
    flags = (False, True)
    leads = [Lead(None), *(Lead(long, *over) for over in product(flags, flags, flags))]
    for work, wakeable, approval, gone, day, parent, lead in product(
        ("review", "doc_review", "assignment", "fix", "claim", "answer", "question"), flags, flags, flags, flags, (None, long), leads,
    ):
        yield next_steps.reach(Case(Chat("b" * 32, "OpenCode"), "c" * 64, work, "T1000000", wakeable, approval, gone, day, parent, lead))
    for kind in ("claude", "codex"):
        yield next_steps.ended_wake(long, kind)
    yield from (next_steps.ending_wake(long), next_steps.held_back(long), next_steps.reach_parent(long))
    for cause, parent, gone in product((*CODEX_OFF, *cli_opencode.WAITS), (None, long), flags):
        yield next_steps.reach(Case(
            long, "c" * 64, "question", "T1000000", True, False, gone, True, parent, Lead(Chat("d" * 32, "OpenCode"), False, cause=cause), cause,
        ))
        yield next_steps.reach_parent(long, cause)
        yield next_steps.ending_wake(long, cause)


def test_every_sentence_is_short_plain_and_has_a_kind_exactly_when_it_has_a_text():
    for fix in set(_every_sentence()):
        assert (fix.text is None) == (fix.kind is None)
        for part in (fix.say, fix.text, fix.then):
            assert part is None or (0 < len(part) <= 400 and "\n" not in part and not set(part) & set("@*`<>"))
            assert part is None or "list of chats" not in part
