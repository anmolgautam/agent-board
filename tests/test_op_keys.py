"""Operation keys: one write per key, exact replay, refusal on reuse with other content."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3

import pytest

from agent_board import store_records as store_module
from agent_board.store_identity import Session
from agent_board.store_repo import Repository
from conftest import BUILDER, COORDINATOR
from helpers_server import CHANNEL, BoardHTTP, http_board


def _count(http: BoardHTTP, sql: str, *args: object) -> int:
    with closing(sqlite3.connect(http.database)) as db:
        return int(db.execute(sql, args).fetchone()[0])


def _posts(http: BoardHTTP, text: str) -> int:
    return _count(http, "SELECT count(*) FROM events WHERE type='post' AND json_extract(data,'$.text')=?", text)


def test_a_retried_post_with_the_same_key_writes_once_and_replays_the_original(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    body = {"text": "status update", "op_key": "k-1"}
    first = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body=body)
    http_board.clock.advance(60)
    second = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body=body)
    assert second == first
    assert _posts(http_board, "status update") == 1
    stored = _count(http_board, "SELECT event_id FROM op_keys WHERE actor=? AND op='post' AND key='k-1'", BUILDER)
    assert f"e-{stored}" == first["id"]


def test_the_same_key_with_other_content_is_refused(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "one", "op_key": "k-1"})
    reply = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "two", "op_key": "k-1"})
    assert (reply.status, reply.data) == (400, {"error": "invalid_input", "reason": "op_key_reused"})
    assert _posts(http_board, "two") == 0


def test_keys_are_scoped_by_agent_and_operation(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "mine", "op_key": "k-1"})
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "mine", "op_key": "k-1"})
    asked = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER,
                          body={"target": COORDINATOR, "text": "which file?", "op_key": "k-1"})
    assert _posts(http_board, "mine") == 2
    again = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER,
                          body={"target": COORDINATOR, "text": "which file?", "op_key": "k-1"})
    assert again == asked
    assert _count(http_board, "SELECT count(*) FROM questions") == 1


def test_a_key_expires_after_a_day(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "daily", "op_key": "k-1"})
    http_board.clock.advance(store_module.OP_KEY_SECONDS + 1)
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "daily", "op_key": "k-1"})
    assert _posts(http_board, "daily") == 2


def test_replay_survives_a_later_state_change(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    body = {"target": COORDINATOR, "text": "blocked?", "op_key": "q-1"}
    first = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body=body)
    http_board.ok("POST", f"/tasks/{task}/cancel", as_agent=COORDINATOR, body={"reason": "stop"})
    assert http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body=body) == first


@pytest.mark.parametrize("key", ["", " spaced", "x" * 65, 7])
def test_malformed_keys_are_refused(http_board: BoardHTTP, key: object) -> None:
    task, _ = http_board.start()
    reply = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "x", "op_key": key})
    assert (reply.status, reply.data["error"]) == (400, "invalid_input")


def test_parallel_retries_with_one_key_write_one_event(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    body = {"text": "race", "op_key": "race-1"}
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body=body), range(8)))
    assert all(reply == replies[0] for reply in replies)
    assert _posts(http_board, "race") == 1


def test_a_full_table_refuses_new_keys_but_still_replays_old_ones(http_board: BoardHTTP, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "MAX_OP_KEYS", 2)
    task, _ = http_board.start()
    first = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "a", "op_key": "k-1"})
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "b", "op_key": "k-2"})
    full = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "c", "op_key": "k-3"})
    assert (full.status, full.data) == (503, {"error": "busy", "reason": "limit_reached"})
    assert _posts(http_board, "c") == 0
    assert http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "a", "op_key": "k-1"}) == first
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "plain"})  # unkeyed writes still work
    http_board.clock.advance(store_module.OP_KEY_SECONDS + 1)
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "c", "op_key": "k-3"})


def test_the_stored_result_has_no_waiting_line_or_secret(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "plain data", "op_key": "k-1"})
    with closing(sqlite3.connect(http_board.database)) as db:
        stored = json.loads(db.execute("SELECT result_json FROM op_keys").fetchone()[0])
    assert "waiting" not in stored and stored["data"]["text"] == "plain data"


# Join and resume: a lost reply is reported, never silently repeated.

def _join_body(http: BoardHTTP, **extra: object) -> dict[str, object]:
    repository = Repository.inspect(http.repo)
    return {"kind": "claude", "channels": [CHANNEL], "repo": repository.root, "git_dir": repository.git_dir, **extra}


def test_a_retried_join_reports_the_lost_reply_without_a_twin(http_board: BoardHTTP) -> None:
    body = _join_body(http_board, op_key="j-1")
    joined = http_board.ok("POST", "/join", unix=True, body=body)
    agents = _count(http_board, "SELECT count(*) FROM agents")
    retry = http_board.call("POST", "/join", unix=True, body=body)
    assert (retry.status, retry.data) == (409, {"error": "identity_conflict", "reason": "join_reply_lost", "name": joined["name"]})
    assert joined["secret"] not in json.dumps(retry.data)
    assert _count(http_board, "SELECT count(*) FROM agents") == agents
    fresh = http_board.ok("POST", "/join", unix=True, body=_join_body(http_board, op_key="j-2"))
    assert fresh["name"] != joined["name"]


def test_a_retried_resume_reports_the_new_handle_only_to_the_old_proof(http_board: BoardHTTP) -> None:
    joined = http_board.ok("POST", "/join", unix=True, body=_join_body(http_board))
    old = f"{joined['name']}@{joined['handle']}.{joined['secret']}"
    body = {"name": joined["name"], "kind": "claude", "resume": joined["handle"], "cwd": str(http_board.repo), "op_key": "r-1"}
    headers = {"Authorization": f"Bearer {old}"}
    resumed = http_board.ok("POST", "/join", unix=True, body=body, headers=headers)
    assert resumed["handle"] != joined["handle"]
    retry = http_board.call("POST", "/join", unix=True, body=body, headers=headers)
    assert (retry.status, retry.data) == (409, {
        "error": "session_replaced", "reason": "rotated", "name": joined["name"], "handle": resumed["handle"],
    })
    forged = {"Authorization": f"Bearer {joined['name']}@{joined['handle']}." + "0" * 64}
    assert http_board.call("POST", "/join", unix=True, body=body, headers=forged).data == {"error": "no_session"}
    assert resumed["secret"] not in json.dumps(retry.data)


def test_a_helper_join_replay_needs_the_parents_proof(http_board: BoardHTTP) -> None:
    body = _join_body(http_board, helper=True, op_key="h-1")
    body.pop("channels")
    joined = http_board.ok("POST", "/join", as_agent=BUILDER, body=body)
    retry = http_board.call("POST", "/join", as_agent=BUILDER, body=body)
    assert retry.data == {"error": "identity_conflict", "reason": "join_reply_lost", "name": joined["name"]}
    tokens = http_board.tokens[BUILDER]
    forged = {"Authorization": "Bearer " + tokens.rpartition(".")[0] + "." + "0" * 64}
    assert http_board.call("POST", "/join", unix=True, body=body, headers=forged).data == {"error": "no_session"}


def test_recover_cannot_restore_a_lost_rotation(http_board: BoardHTTP) -> None:
    """store_identity.recover needs the live session's proof, which a lost rotation reply never delivered."""
    from agent_board.errors import SessionReplaced
    from agent_board.store import Store

    joined = http_board.ok("POST", "/join", unix=True, body=_join_body(http_board))
    old = Session(joined["name"], joined["handle"], joined["secret"])
    http_board.ok("POST", "/join", unix=True, headers={"Authorization": f"Bearer {old.name}@{old.handle}.{old.secret}"},
                  body={"name": old.name, "kind": "claude", "resume": old.handle, "cwd": str(http_board.repo)})
    http_board.clock.advance(3600)
    with closing(Store(http_board.database, clock=http_board.clock)) as store, pytest.raises(SessionReplaced):
        store.recover(old, "claude", cwd=str(http_board.repo))


# Fix round 1: a cause replay claims the key; keys are refused beside uploads.

def _key_rows(http: BoardHTTP, key: str) -> int:
    return _count(http, "SELECT count(*) FROM op_keys WHERE key=?", key)


def test_a_cause_replay_claims_the_key_for_the_original_post(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    cause = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "please report"})["id"]
    original = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "report", "cause": cause})
    replayed = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "report", "cause": cause, "op_key": "k-c"})
    assert replayed == original
    assert _key_rows(http_board, "k-c") == 1
    other = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "different", "op_key": "k-c"})
    assert other.data == {"error": "invalid_input", "reason": "op_key_reused"}
    later = http_board.ok("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "next", "op_key": "k-d"})["id"]
    moved = http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, body={"text": "report", "cause": later, "op_key": "k-c"})
    assert moved.data == {"error": "invalid_input", "reason": "op_key_reused"}
    assert _posts(http_board, "different") == 0 and _posts(http_board, "report") == 1


def test_a_cause_replay_claims_the_key_for_the_original_question(http_board: BoardHTTP) -> None:
    task, _ = http_board.start()
    cause = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "ask me"})["id"]
    body = {"target": COORDINATOR, "text": "which?", "cause": cause}
    original = http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body=body)
    assert http_board.ok("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body={**body, "op_key": "q-c"}) == original
    assert _key_rows(http_board, "q-c") == 1
    changed = http_board.call("POST", f"/tasks/{task}/ask", as_agent=BUILDER, body={**body, "text": "what?", "op_key": "q-c"})
    assert changed.data == {"error": "invalid_input", "reason": "op_key_reused"}
    assert _count(http_board, "SELECT count(*) FROM questions") == 1


def test_an_op_key_is_refused_beside_an_upload_but_cause_retries_still_work(http_board: BoardHTTP) -> None:
    from test_attachment_types import _png
    from test_attachments_transport import _MEDIA_TYPE, _envelope

    task, _ = http_board.start()
    png = _png()

    def upload(fields: dict[str, object]):
        return http_board.call("POST", f"/tasks/{task}/post", as_agent=BUILDER, headers={"Content-Type": _MEDIA_TYPE},
                               body=_envelope(fields, [{"filename": "a.png", "byte_size": len(png)}], png))

    keyed = upload({"text": "with file", "op_key": "k-u"})
    assert (keyed.status, keyed.data) == (400, {"error": "invalid_input", "reason": "op_key_with_attachments"})
    assert _posts(http_board, "with file") == 0 and _key_rows(http_board, "k-u") == 0
    cause = http_board.ok("POST", f"/tasks/{task}/post", as_agent=COORDINATOR, body={"text": "send it"})["id"]
    first = upload({"text": "with file", "cause": cause})
    assert first.status == 200, first.data
    assert upload({"text": "with file", "cause": cause}).data["id"] == first.data["id"]
