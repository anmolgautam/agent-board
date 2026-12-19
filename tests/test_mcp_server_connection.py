"""Server-issued MCP connections (provenance only) and the via/connection columns on events."""

from contextlib import closing
import hashlib
import re
import sqlite3

import pytest

from agent_board import server_connection
from agent_board.clock import FakeClock
from agent_board.errors import Busy, InvalidInput
from agent_board.store import Store
from agent_board.store_records import Provenance, bind_provenance, current_provenance, read_provenance, reset_provenance
from conftest import BUILDER, COORDINATOR, Board, board
from helpers_server import BoardHTTP, http_board

HEADER = server_connection.CONNECTION_HEADER


def _open(http: BoardHTTP) -> str:
    reply = http.ok("POST", "/connections", unix=True)
    return f"{reply['id']}.{reply['secret']}"


def _events(http: BoardHTTP, *numbers: int) -> dict[str, tuple[str, str | None]]:
    with closing(sqlite3.connect(http.database)) as db:
        return {key: (value.via, value.connection) for key, value in read_provenance(db, list(numbers)).items()}


def _number(event_id: str) -> int:
    return int(event_id.removeprefix("e-"))


def test_open_issues_an_id_and_secret_and_stores_only_a_hash(http_board: BoardHTTP) -> None:
    reply = http_board.ok("POST", "/connections", unix=True)
    assert reply.keys() == {"id", "secret"}
    assert re.fullmatch(r"c-[0-9a-f]{12}", reply["id"])
    assert re.fullmatch(r"[0-9a-f]{64}", reply["secret"])
    with closing(sqlite3.connect(http_board.database)) as db:
        stored = db.execute("SELECT secret_hash FROM connections WHERE id=?", (reply["id"],)).fetchone()[0]
        dump = "\n".join(db.iterdump())
    assert stored == hashlib.sha256(bytes.fromhex(reply["secret"])).hexdigest()
    assert reply["secret"] not in dump


def test_open_takes_no_fields(http_board: BoardHTTP) -> None:
    reply = http_board.call("POST", "/connections", unix=True, body={"id": "c-000000000000"})
    assert (reply.status, reply.data) == (400, {"error": "invalid_input"})


def test_writes_record_cli_without_a_header_and_mcp_with_one(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    token = _open(http_board)
    cli = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "from the terminal"})
    mcp = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "from a tool"},
                        headers={HEADER: token})
    connection = token.partition(".")[0]
    assert _events(http_board, _number(cli["id"]), _number(mcp["id"])) == {
        cli["id"]: ("cli", None), mcp["id"]: ("mcp", connection),
    }
    assert token.partition(".")[2] not in str(mcp)


@pytest.mark.parametrize("value", [
    "c-000000000000." + "0" * 64,  # unknown id
    "c-0000000000",  # malformed
    "nonsense",
])
def test_unknown_or_malformed_connection_refuses_before_any_write(http_board: BoardHTTP, value: str) -> None:
    task, _ = http_board.start()
    before = http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"]
    reply = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "hi"}, headers={HEADER: value})
    assert reply.status == 400
    assert reply.data == {"error": "invalid_input", "reason": "connection_unknown"}
    assert http_board.ok("GET", f"/tasks/{task}/thread", as_agent=BUILDER)["events"] == before


def test_a_wrong_secret_is_refused(http_board: BoardHTTP) -> None:
    token = _open(http_board)
    forged = token.partition(".")[0] + "." + "f" * 64
    reply = http_board.call("GET", "/whoami", as_agent=BUILDER, headers={HEADER: forged})
    assert reply.data == {"error": "invalid_input", "reason": "connection_unknown"}


def test_close_frees_the_connection_and_later_use_is_refused(http_board: BoardHTTP) -> None:
    token = _open(http_board)
    assert http_board.call("POST", "/connections/close", unix=True).data == {"error": "invalid_input", "reason": "connection_unknown"}
    assert http_board.ok("POST", "/connections/close", unix=True, headers={HEADER: token}) == {"closed": True}
    reply = http_board.call("GET", "/whoami", as_agent=BUILDER, headers={HEADER: token})
    assert reply.data == {"error": "invalid_input", "reason": "connection_unknown"}
    with closing(sqlite3.connect(http_board.database)) as db:
        assert db.execute("SELECT count(*) FROM connections").fetchone() == (0,)


def test_authorless_events_written_during_an_mcp_request_are_system(board: Board) -> None:
    token = bind_provenance(Provenance("mcp", "c-0123456789ab"))
    try:
        assert current_provenance("codex-1") == Provenance("mcp", "c-0123456789ab")
        assert current_provenance(None) == Provenance("system", None)
    finally:
        reset_provenance(token)
    assert current_provenance("codex-1") == Provenance("unknown", None)
    assert current_provenance(None) == Provenance("system", None)


def test_provenance_rejects_unknown_transports() -> None:
    with pytest.raises(InvalidInput):
        bind_provenance(Provenance("web", None))
    with pytest.raises(InvalidInput):
        bind_provenance(Provenance("cli", "c-0123456789ab"))


def test_request_scope_resets_after_a_refused_request(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    token = _open(http_board)
    refused = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": " "}, headers={HEADER: token})
    assert refused.status == 400
    # The server reuses request threads: a later header-less write must not inherit the connection.
    for _ in range(8):
        event = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "plain"})
        assert _events(http_board, _number(event["id"]))[event["id"]] == ("cli", None)


def test_store_writes_outside_a_request_are_unknown_or_system(board: Board) -> None:
    task, _ = board.start()
    event = board.store.post(BUILDER, task, "direct")
    assert read_provenance(board.store._db, [_number(event.id)])[event.id] == Provenance("unknown", None)
    with board.store._write():
        system = board.store._db.execute("SELECT id FROM events WHERE author IS NULL").fetchall()
    for row in system:
        assert read_provenance(board.store._db, [row[0]])[f"e-{row[0]}"] == Provenance("system", None)


def test_read_provenance_is_bounded(board: Board) -> None:
    from agent_board.errors import TooLarge

    with pytest.raises(TooLarge):
        read_provenance(board.store._db, list(range(1, 52)))


# Store-level connection lifecycle: the cap, idle expiry and pruning use the injected clock.

def _store(tmp_path) -> tuple[Store, FakeClock]:
    clock = FakeClock(1_000)
    return Store(tmp_path / "board.sqlite", clock=clock), clock


def test_live_connections_are_capped_and_idle_ones_free_their_slot(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_LIVE", 3)
    store, clock = _store(tmp_path)
    with closing(store):
        tokens = [server_connection.open_connection(store) for _ in range(3)]
        with pytest.raises(Busy) as refused:
            server_connection.open_connection(store)
        assert refused.value.details["reason"] == "limit_reached"
        clock.advance(server_connection.IDLE_SECONDS - 1)
        server_connection.verify(store, f"{tokens[0]['id']}.{tokens[0]['secret']}")  # keeps one alive
        clock.advance(server_connection.TOUCH_SECONDS + 2)
        server_connection.open_connection(store)  # two idle slots were freed
        server_connection.open_connection(store)
        with pytest.raises(Busy):
            server_connection.open_connection(store)


def test_an_idle_connection_revives_only_when_a_slot_is_free(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_LIVE", 1)
    store, clock = _store(tmp_path)
    with closing(store):
        first = server_connection.open_connection(store)
        clock.advance(server_connection.EXPIRY_SECONDS + 1)
        second = server_connection.open_connection(store)
        with pytest.raises(Busy):
            server_connection.verify(store, f"{first['id']}.{first['secret']}")
        server_connection.close(store, f"{second['id']}.{second['secret']}")
        assert server_connection.verify(store, f"{first['id']}.{first['secret']}") == first["id"]


def test_rows_are_pruned_a_week_after_last_use_and_total_rows_are_bounded(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_ROWS", 4)
    store, clock = _store(tmp_path)
    with closing(store):
        old = server_connection.open_connection(store)
        clock.advance(server_connection.PRUNE_SECONDS + 1)
        server_connection.open_connection(store)
        with pytest.raises(InvalidInput):
            server_connection.verify(store, f"{old['id']}.{old['secret']}")
        for _ in range(3):
            clock.advance(server_connection.EXPIRY_SECONDS + 1)
            server_connection.open_connection(store)
        clock.advance(server_connection.EXPIRY_SECONDS + 1)
        server_connection.open_connection(store)
        assert store._db.execute("SELECT count(*) FROM connections").fetchone()[0] <= 4


def test_last_use_is_touched_at_most_once_a_minute(tmp_path) -> None:
    store, clock = _store(tmp_path)
    with closing(store):
        issued = server_connection.open_connection(store)
        token = f"{issued['id']}.{issued['secret']}"
        clock.advance(10)
        server_connection.verify(store, token)
        assert store._db.execute("SELECT last_used FROM connections").fetchone()[0] == 1_000
        clock.advance(server_connection.TOUCH_SECONDS)
        server_connection.verify(store, token)
        assert store._db.execute("SELECT last_used FROM connections").fetchone()[0] == 1_000 + 10 + server_connection.TOUCH_SECONDS


def test_request_scope_resets_the_transport_even_when_the_request_fails(tmp_path) -> None:
    from email.message import Message

    store, _ = _store(tmp_path)
    with closing(store):
        issued = server_connection.open_connection(store)
        headers = Message()
        headers[HEADER] = f"{issued['id']}.{issued['secret']}"
        with pytest.raises(RuntimeError), server_connection.request_scope(store, headers, "/tasks/T1/post"):
            assert current_provenance("codex-1") == Provenance("mcp", issued["id"])
            raise RuntimeError("refused")
        assert current_provenance("codex-1") == Provenance("unknown", None)
        with server_connection.request_scope(store, Message(), "/whoami"):
            assert current_provenance("codex-1") == Provenance("cli", None)
        assert current_provenance("codex-1") == Provenance("unknown", None)


def test_a_connection_used_within_the_coalescing_minute_is_never_expired_early(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_LIVE", 1)
    store, clock = _store(tmp_path)
    with closing(store):
        first = server_connection.open_connection(store)
        clock.advance(server_connection.TOUCH_SECONDS - 1)
        server_connection.verify(store, f"{first['id']}.{first['secret']}")  # used, but not yet persisted
        clock.advance(server_connection.IDLE_SECONDS - 1)  # 30 min minus 1 s after that use
        with pytest.raises(Busy):
            server_connection.open_connection(store)


def test_close_succeeds_for_an_idle_connection_when_every_slot_is_taken(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server_connection, "MAX_LIVE", 1)
    store, clock = _store(tmp_path)
    with closing(store):
        idle = server_connection.open_connection(store)
        clock.advance(server_connection.EXPIRY_SECONDS + 1)
        server_connection.open_connection(store)
        server_connection.close(store, f"{idle['id']}.{idle['secret']}")
        assert store._db.execute("SELECT count(*) FROM connections WHERE id=?", (idle["id"],)).fetchone()[0] == 0
        with pytest.raises(InvalidInput):
            server_connection.close(store, f"{idle['id']}.{idle['secret']}")
