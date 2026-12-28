"""Exercise actual owner-page presence wiring on the temporary HTTP board."""

from threading import Event

from agent_board.server import BoardService
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, http_board  # noqa: F401
from test_web import request as http_request
from waits import MUST_HAPPEN


def test_owner_page_reads_active_wait_and_refreshes_through_production_cache(request, monkeypatch):
    calls = []
    boards = []
    original_reader = BoardService.read_owner_presence

    def count_reader(server, channels):
        boards.append(server)
        calls.append(tuple(channels))
        return original_reader(server, channels)

    monkeypatch.setattr(BoardService, "read_owner_presence", count_reader)
    http_board = request.getfixturevalue("http_board")
    task = http_board.create()["task_id"]
    http_board.drain(BUILDER)
    headers = http_board.owner_headers()

    def sidebar():
        status, _, html = http_request(http_board, "/legacy", headers=headers)
        assert status == 200
        assert "Who’s here" in html
        row = next(row for row in html.split('<li class="bp-row">') if f'>{BUILDER}</span>' in row)
        return row.split("</li>", 1)[0]

    assert ">Active</span>" in sidebar()
    assert calls == [(CHANNEL,)]
    server = boards[0]
    real_wait = server._changed.wait
    blocked = Event()

    def observe_wait(timeout):
        blocked.set()
        return real_wait(timeout)

    monkeypatch.setattr(server._changed, "wait", observe_wait)
    http_board.clock.advance(15)
    pending = http_board.background_wait(BUILDER, timeout=10)
    assert blocked.wait(MUST_HAPPEN), "fixture wait did not block"
    try:
        changes = server.store._db.total_changes
        assert ">Waiting · 0 s</span>" in sidebar()
        assert ">Waiting · 0 s</span>" in sidebar()
        assert calls == [(CHANNEL,), (CHANNEL,)]
        assert server.store._db.total_changes == changes
    finally:
        http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR,
                      body={"text": f"@{BUILDER} Inspect the fictional result."})
        response = pending.get(timeout=MUST_HAPPEN)
    assert isinstance(response, dict) and response["entries"]

    http_board.clock.advance(14)
    assert ">Waiting · 0 s</span>" in sidebar()
    assert calls == [(CHANNEL,), (CHANNEL,)]
    http_board.clock.advance(1)
    changes = server.store._db.total_changes
    assert ">Active</span>" in sidebar()
    assert calls == [(CHANNEL,), (CHANNEL,), (CHANNEL,)]
    assert server.store._db.total_changes == changes
