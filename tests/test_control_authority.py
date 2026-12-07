"""Control-channel authority across normal startup, shutdown and restart."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import pytest

from agent_board.errors import InvalidInput, NotAllowed
from agent_board.store import Store
from helpers_server import http_board
from test_cli_repo import up
from test_join_cli import invoke
from test_store_repo import info, repository


@pytest.mark.parametrize("first,second", [("alpha", "zulu"), ("zulu", "alpha")])
def test_first_successful_up_persists_and_authorizes_only_its_lead(tmp_path, repository, first, second):
    db = tmp_path / "board.db"
    repo = info(repository)
    with closing(Store(db)) as store:
        store.join("early", "codex", channels=[second], repository=repo)
        with pytest.raises(InvalidInput):
            store.up("failed", "unknown", second, repo)
        assert store.control_lead() is None
        store.up("first-chief", "codex", first, repo)
        store.up("second-chief", "codex", second, repo)
    with closing(Store(db)) as store:
        assert store.control_lead() == (first, "first-chief")
        store.authorize_down("first-chief")
        with pytest.raises(NotAllowed):
            store.authorize_down("second-chief")


@pytest.mark.parametrize("first,second", [("alpha", "zulu"), ("zulu", "alpha")])
def test_other_channel_can_start_and_gets_a_hint_for_global_operations(http_board, first, second):
    root = http_board.repo
    control = up(root, "codex-lead-first", first)
    secondary = up(root, "codex-lead-second", second)
    assert "login_url" not in control and "login_url" not in secondary
    assert secondary["lead"] == "codex-lead-second"
    assert secondary["login_hint"] == control["login_hint"]
    selected = f"codex-lead-second@{secondary['handle']}"
    again = invoke("up", identity=selected, cwd=root)
    assert again.returncode == 0 and secondary["login_hint"] in again.stdout
    stop = invoke("down", identity=selected, cwd=root)
    assert stop.returncode != 0 and stop.stderr.startswith("not_allowed")
    assert f"control channel {first}" in stop.stderr
    control_again = invoke("--json", "up", identity=f"codex-lead-first@{control['handle']}", cwd=root)
    assert control_again.returncode == 0 and "login_url" not in json.loads(control_again.stdout)


def test_two_channels_starting_concurrently_elect_one_control_lead(http_board):
    def start(channel):
        return up(http_board.repo, "codex-lead-" + channel, channel)

    with ThreadPoolExecutor(max_workers=2) as pool:
        starts = list(pool.map(start, ("alpha", "zulu")))
    assert all(start["name"] == start["lead"] for start in starts)
    assert all("login_url" not in start for start in starts)
    with closing(Store(http_board.database)) as store:
        assert store.control_lead() in {(start["channel"], start["name"]) for start in starts}
