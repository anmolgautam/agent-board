"""Exercise startup capacity without modifying the test process's FD limits."""

from errno import EBADF, EPERM
from unittest.mock import Mock

import pytest

from agent_board import cli_errors, server_capacity
from agent_board.errors import InvalidInput


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for key in ("BOARD_MAX_WAITERS", "BOARD_MAX_REQUESTS"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def limits(monkeypatch):
    get_limit = Mock(return_value=(256, 1024))
    set_limit = Mock()
    open_count = Mock(return_value=32)
    monkeypatch.setattr(server_capacity.resource, "getrlimit", get_limit)
    monkeypatch.setattr(server_capacity.resource, "setrlimit", set_limit)
    monkeypatch.setattr(server_capacity, "_open_fd_count", open_count)
    return get_limit, set_limit, open_count


def test_default_fits_when_soft_limit_matches_budget(limits):
    get_limit, set_limit, _ = limits
    get_limit.return_value = (568, 1024)
    assert server_capacity.connection_limits() == (128, 32)
    get_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE)
    set_limit.assert_not_called()


def test_default_raises_soft_limit_only_as_much_as_needed(limits):
    _, set_limit, open_count = limits
    open_count.return_value = 72
    assert server_capacity.connection_limits() == (128, 32)
    set_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE, (608, 1024))


@pytest.mark.parametrize(("uploads", "downloads", "additional_fds"), [(0, 0, 0), (4, 0, 12), (0, 8, 24), (4, 8, 36)])
def test_reserves_three_descriptors_per_transfer(monkeypatch, limits, uploads, downloads, additional_fds):
    _, set_limit, _ = limits
    monkeypatch.setattr(server_capacity, "MAX_ATTACHMENT_UPLOADS", uploads)
    monkeypatch.setattr(server_capacity, "MAX_ATTACHMENT_DOWNLOADS", downloads)
    assert server_capacity.connection_limits() == (128, 32)
    set_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE, (532 + additional_fds, 1024))


@pytest.mark.parametrize(("slots", "extra"), [(0, 0), (1, 5), (4, 20)])
def test_reserves_five_descriptors_per_owner_file_slot(monkeypatch, limits, slots, extra):
    _, set_limit, _ = limits
    monkeypatch.setattr(server_capacity, "MAX_OWNER_ATTACHMENT_DOWNLOADS", slots)
    assert server_capacity.connection_limits() == (128, 32)
    set_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE, (548 + extra, 1024))


@pytest.mark.parametrize(("waiters", "requests"), [(1, 1), (1024, 256)])
def test_accepts_capacity_boundaries(monkeypatch, limits, waiters, requests):
    get_limit, set_limit, _ = limits
    required = 32 + 3 * waiters + requests + 36 + 20 + 64
    get_limit.return_value = (65, required)
    monkeypatch.setenv("BOARD_MAX_WAITERS", str(waiters))
    monkeypatch.setenv("BOARD_MAX_REQUESTS", str(requests))
    assert server_capacity.connection_limits() == (waiters, requests)
    set_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE, (required, required))


@pytest.mark.parametrize(("setting", "raw", "maximum"), [
    ("BOARD_MAX_WAITERS", "0", 1024),
    ("BOARD_MAX_WAITERS", "1025", 1024),
    ("BOARD_MAX_WAITERS", "9" * 100, 1024),
    ("BOARD_MAX_WAITERS", "１２８", 1024),
    ("BOARD_MAX_WAITERS", " 128", 1024),
    ("BOARD_MAX_REQUESTS", "-1", 256),
    ("BOARD_MAX_REQUESTS", "257", 256),
    ("BOARD_MAX_REQUESTS", "", 256),
])
def test_rejects_invalid_env_before_inspecting_resources(monkeypatch, limits, setting, raw, maximum):
    get_limit, set_limit, open_count = limits
    monkeypatch.setenv(setting, raw)
    with pytest.raises(InvalidInput) as caught:
        server_capacity.connection_limits()
    assert caught.value.details == {
        "why": "invalid_connection_limit", "setting": setting, "minimum": 1, "maximum": maximum,
    }
    get_limit.assert_not_called()
    set_limit.assert_not_called()
    open_count.assert_not_called()


@pytest.mark.parametrize(("waiters", "requests", "required"), [(128, 32, 568), (1024, 256, 3480)])
def test_low_hard_limit_refuses_without_clamping(monkeypatch, limits, waiters, requests, required):
    get_limit, set_limit, _ = limits
    get_limit.return_value = (128, required - 1)
    monkeypatch.setenv("BOARD_MAX_WAITERS", str(waiters))
    monkeypatch.setenv("BOARD_MAX_REQUESTS", str(requests))
    with pytest.raises(InvalidInput) as caught:
        server_capacity.connection_limits()
    assert caught.value.code == "invalid_input"
    assert caught.value.details == {
        "why": "fd_limit_too_low", "required": required, "soft": 128, "hard": required - 1,
    }
    set_limit.assert_not_called()


@pytest.mark.parametrize("infinity", [-1, 2**63 - 1], ids=["linux", "macos"])
def test_unlimited_hard_limit_allows_raise_and_unlimited_soft_needs_none(monkeypatch, limits, infinity):
    get_limit, set_limit, open_count = limits
    monkeypatch.setattr(server_capacity.resource, "RLIM_INFINITY", infinity)
    open_count.return_value = 72
    get_limit.return_value = (256, infinity)
    assert server_capacity.connection_limits() == (128, 32)
    set_limit.assert_called_once_with(server_capacity.resource.RLIMIT_NOFILE, (608, infinity))

    set_limit.reset_mock()
    get_limit.return_value = (infinity, infinity)
    assert server_capacity.connection_limits() == (128, 32)
    set_limit.assert_not_called()


@pytest.mark.parametrize("failure", [OSError(EPERM, "private detail"), ValueError("private detail")])
def test_kernel_refusal_reports_only_safe_limits(limits, failure):
    get_limit, set_limit, open_count = limits
    get_limit.return_value = (256, server_capacity.resource.RLIM_INFINITY)
    open_count.return_value = 72
    set_limit.side_effect = failure
    with pytest.raises(InvalidInput) as caught:
        server_capacity.connection_limits()
    assert caught.value.details == {
        "why": "fd_limit_too_low", "required": 608, "soft": 256, "hard": None,
    }
    assert "private detail" not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("has_proc", [True, False], ids=["proc", "dev"])
def test_counts_live_descriptors_without_counting_the_directory_itself(monkeypatch, has_proc):
    def listdir(path):
        if path == "/proc/self/fd" and not has_proc:
            raise FileNotFoundError(path)
        return ["0", "9", "10", "sentinel"]

    def fstat(fd):
        if fd == 10:
            raise OSError(EBADF, "gone after listing")

    listing = Mock(side_effect=listdir)
    with monkeypatch.context() as patch:
        patch.setattr(server_capacity.os, "listdir", listing)
        patch.setattr(server_capacity.os, "fstat", fstat)
        assert server_capacity._open_fd_count() == 2
    assert [call.args[0] for call in listing.call_args_list] == (
        ["/proc/self/fd"] if has_proc else ["/proc/self/fd", "/dev/fd"]
    )


def test_fails_closed_when_fd_usage_cannot_be_measured(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(server_capacity.os, "listdir", Mock(side_effect=OSError(EPERM, "private detail")))
        with pytest.raises(InvalidInput) as caught:
            server_capacity._open_fd_count()
    assert caught.value.details == {"why": "fd_limit_unavailable"}
    assert "private detail" not in str(caught.value)


def test_capacity_hint_renders_only_validated_reason_fields():
    unknown_limit = InvalidInput("PRIVATE", why="fd_limit_too_low", required=296, soft=128, hard=None)
    assert cli_errors.fix_line(unknown_limit, None) == (
        "invalid_input: fd_limit_too_low. Need 296 open file descriptors"
        " (soft limit 128, hard limit unlimited). Lower BOARD_MAX_WAITERS or BOARD_MAX_REQUESTS."
    )
    invalid_setting = InvalidInput("PRIVATE", why="invalid_connection_limit", setting="BOARD_MAX_REQUESTS", minimum=1, maximum=256)
    assert cli_errors.fix_line(invalid_setting, None) == "invalid_input: invalid_connection_limit. Set BOARD_MAX_REQUESTS to an integer from 1 to 256."
    for details in (
        {"why": "fd_limit_too_low", "required": True, "soft": 128, "hard": None},
        {"why": "fd_limit_too_low", "required": 2**64, "soft": 128, "hard": None},
        {"why": "fd_limit_too_low", "required": 296, "soft": "PRIVATE", "hard": None},
        {"why": "invalid_connection_limit", "setting": "PRIVATE", "minimum": 1, "maximum": 256},
        {"why": "invalid_connection_limit", "setting": "BOARD_MAX_REQUESTS", "minimum": True, "maximum": 256},
    ):
        assert cli_errors.fix_line(InvalidInput("PRIVATE", **details), None) is None
