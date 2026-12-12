"""Check that the CLI reports an early server refusal during a file upload."""

from contextlib import closing

from agent_board import server_attachments
from agent_board.store import Store
from conftest import COORDINATOR
from helpers_server import http_board
from test_cli import cli
from test_store_rooms import room


def test_large_room_attachment_returns_typed_refusal(cli, http_board, tmp_path, monkeypatch):
    with closing(Store(http_board.database, clock=http_board.clock)) as store:
        room_id = room(store)
    original = http_board.ok("GET", f"/tasks/{room_id}/thread", as_agent=COORDINATOR)
    source = tmp_path / "report.txt"
    source.write_bytes(b"Ordinary report\n" * (256 * 1024))
    attempted = []
    preflight = server_attachments._preflight

    def track_preflight(store, actor, path):
        attempted.append(path)
        return preflight(store, actor, path)

    monkeypatch.setattr(server_attachments, "_preflight", track_preflight)

    result = cli.call(COORDINATOR, "post", room_id, "Please read the report", "--attach", str(source))

    assert result.returncode == 3
    assert result.stderr.startswith("attachments_scope_unsupported ")
    assert attempted == [f"/tasks/{room_id}/post"]
    assert http_board.ok("GET", f"/tasks/{room_id}/thread", as_agent=COORDINATOR) == original
