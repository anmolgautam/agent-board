"""Every reason that a part of the board can give for a wake that waits, against the words that each reader gets."""

from pathlib import Path
import re
from typing import get_args

import pytest

from agent_board import cli_opencode, codex_check, errors, health_read, store_wake_hold, wake_lane, wake_opencode
from agent_board.cli_pickup import wake_text
from agent_board.health_read import SENT_BY_ITSELF, WakeReason, WakeView
from agent_board.next_steps import CODEX_OFF, Chat, reachable_again, why_not_now

ROOT = Path(__file__).parents[1]
# `wake show` says for this one that the notice waits for its pickup, and nobody has to do anything.
NEEDS_NO_WORDS = {store_wake_hold.QUEUED}


def _written_in(*modules):
    """The reasons that these modules write down themselves, so that a new one cannot come without words."""
    sources = "".join(Path(module.__file__).read_text() for module in modules)
    return set(re.findall(r'"(opencode_[a-z_]+|interrupted[a-z_]*|revert|unknown|queued)"', sources)) - {"opencode_session"}


def _lane_reasons():
    reasons = _written_in(wake_lane, store_wake_hold) | set(get_args(wake_opencode.Reason)) | set(store_wake_hold.TOLD)
    return {"notice_unknown" if reason == store_wake_hold.UNKNOWN else reason for reason in reasons}


OPENCODE = sorted(_lane_reasons() - NEEDS_NO_WORDS)
CODEX = sorted(codex_check._REASONS.values())


def test_the_list_holds_the_reasons_of_every_part():
    assert {"interrupted", "interrupted_running", "interrupted_unconfirmed", "revert", "notice_unknown", "opencode_archived",
            "opencode_moved", "opencode_busy", "opencode_unclear"} <= set(OPENCODE)
    assert len(CODEX) == 5


@pytest.mark.parametrize("reason", [*OPENCODE, *CODEX])
def test_every_reason_has_words_for_the_owner_and_for_the_agent(reason):
    words = why_not_now(reason)
    assert words
    shown = wake_text("show", {"agent": "sage", "wake": "unavailable", "thread": None, "handshake": None, "parent_route": None,
                               "unavailable_reason": reason})
    assert (CODEX_OFF[reason].for_agent if reason in CODEX_OFF else words) in shown


# These are found only for a wake that is already confirmed.
AT_A_CONFIRMATION = sorted({*OPENCODE} - {store_wake_hold.RUNS_AGAIN, store_wake_hold.ASKS, "notice_unknown"})


@pytest.mark.parametrize("reason", AT_A_CONFIRMATION)
def test_after_a_confirmation_that_was_not_sent_nothing_promises_a_wake(reason):
    unsent = {"agent": "sage", "wake": "unavailable", "thread": None, "handshake": "failed", "parent_route": None,
              "unavailable_reason": reason, "binding_state": "awaiting_verification"}
    shown = wake_text("show", unsent)
    page = why_not_now(cli_opencode.not_confirmed(reason))
    assert page and page in shown and f"({reason})" in shown
    # Nothing repeats it, so the words say how to get another one. Without the guard there is none.
    assert ("nable wake again" in page) is (reason != "opencode_guard")
    assert not re.search(r"is sent\.|goes out|let wakes through|looks again", page)
    assert why_not_now(reason) in wake_text("show", {**unsent, "wake": "held", "binding_state": "ready"})


def test_no_words_are_left_for_a_reason_that_no_part_gives():
    assert set(cli_opencode.WAITS) == set(OPENCODE) and set(CODEX_OFF) == set(CODEX)


@pytest.mark.parametrize("reason", get_args(wake_opencode.Reason))
def test_a_command_that_is_refused_for_a_reason_of_opencode_says_why(reason):
    assert all(errors._OPENCODE_WHY[reason])


@pytest.mark.parametrize("reason", get_args(WakeReason))
def test_every_reason_of_the_page_has_its_words_and_a_step(reason):
    page = (ROOT / "web-v2/src/features/agents/reach.ts").read_text()
    assert re.search(rf'^  {reason}: "[^"]+",$', page, re.MULTILINE)
    assert reachable_again(Chat("sage", "OpenCode"), "opencode", WakeView("unavailable", reason)) is not None


def test_what_goes_out_by_itself_is_the_notice_in_the_chat_and_a_chat_that_runs_again():
    assert {store_wake_hold.QUEUED, store_wake_hold.RUNS_AGAIN} == SENT_BY_ITSELF
    # Nobody hears of these, neither the owner on the page nor the coordinator.
    assert SENT_BY_ITSELF.isdisjoint(store_wake_hold.TOLD)
    assert health_read.SENT_BY_ITSELF.isdisjoint({"interrupted", "interrupted_unconfirmed"})
