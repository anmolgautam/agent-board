"""Public Storage API diagnostics for UTF-8 text size limits."""

import pytest

from agent_board.errors import TooLarge
from conftest import COORDINATOR
from helpers_server import CHANNEL


def test_team_name_limit_reports_bytes(board):
    board.store.team_create(COORDINATOR, CHANNEL, "a" * 32)

    with pytest.raises(TooLarge, match=r"^Text exceeds 32 bytes$") as error:
        board.store.team_create(COORDINATOR, CHANNEL, "a" * 33)

    assert error.value.code == "too_large"
    assert error.value.details == {"limit": 32}


def test_task_group_limit_reports_utf8_bytes(board):
    board.store.create_task(COORDINATOR, CHANNEL, "At the limit", group="é" * 32)

    with pytest.raises(TooLarge, match=r"^Text exceeds 64 bytes$") as error:
        board.store.create_task(COORDINATOR, CHANNEL, "Over the limit", group="é" * 32 + "a")

    assert error.value.code == "too_large"
    assert error.value.details == {"limit": 64}


def test_task_brief_limit_still_reports_whole_kilobytes(board):
    limit = 64 * 1024
    with pytest.raises(TooLarge, match=r"^Text exceeds 64 KB$") as error:
        board.store.create_task(COORDINATOR, CHANNEL, "a" * (limit + 1))

    assert error.value.code == "too_large"
    assert error.value.details == {"limit": limit}
