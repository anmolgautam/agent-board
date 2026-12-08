"""Defaults and isolation for the internal Board policy resolver."""

from dataclasses import FrozenInstanceError, replace

import pytest

from agent_board.board_policy import BoardPolicyContext, resolve_board_policy


def test_default_policy_matches_owner_decisions():
    policy = resolve_board_policy(BoardPolicyContext())

    assert policy.quiet_after_seconds == 600
    assert policy.not_listening_after_seconds == 600
    assert policy.escalation_seconds == (600, 1800, 3600)
    assert policy.wake_after_seconds == 120
    assert policy.wake_retry_after_seconds == 600
    assert policy.parent_copy_default is True


def test_board_policies_are_immutable():
    policy = resolve_board_policy(BoardPolicyContext())
    context = BoardPolicyContext(override=policy)

    with pytest.raises(FrozenInstanceError):
        policy.quiet_after_seconds = 900
    with pytest.raises(FrozenInstanceError):
        context.override = None

    assert resolve_board_policy(context).quiet_after_seconds == 600


def test_overrides_are_isolated_and_wake_retry_follows_stage_one():
    default_context = BoardPolicyContext()
    defaults = resolve_board_policy(default_context)
    first_board = BoardPolicyContext(override=replace(defaults, escalation_seconds=(900, 2100, 4200)))
    second_board = BoardPolicyContext(override=replace(defaults, quiet_after_seconds=450, parent_copy_default=False))

    assert resolve_board_policy(first_board).wake_retry_after_seconds == 900
    assert resolve_board_policy(first_board).quiet_after_seconds == 600
    assert resolve_board_policy(second_board).quiet_after_seconds == 450
    assert resolve_board_policy(second_board).wake_retry_after_seconds == 600
    assert resolve_board_policy(second_board).parent_copy_default is False
    assert resolve_board_policy(default_context).parent_copy_default is True


def test_not_listening_threshold_is_overridable_per_board():
    defaults = resolve_board_policy(BoardPolicyContext())
    custom = BoardPolicyContext(override=replace(defaults, not_listening_after_seconds=300))
    assert resolve_board_policy(custom).not_listening_after_seconds == 300
    assert resolve_board_policy(BoardPolicyContext()).not_listening_after_seconds == 600


def test_existing_positional_arguments_keep_their_meaning():
    from agent_board.board_policy import BoardPolicy
    policy = BoardPolicy(450, (60, 120, 180), 30, False)
    assert (policy.quiet_after_seconds, policy.escalation_seconds, policy.wake_after_seconds) == (450, (60, 120, 180), 30)
    assert policy.parent_copy_default is False
    assert policy.not_listening_after_seconds == 600
