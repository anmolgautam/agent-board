"""Public read API contract and integrated listener tests."""

import pytest

from helpers_server import CHANNEL, http_board


def test_read_contract_complete():
    from agent_board.web_api import create_api_app

    schema = create_api_app().openapi()
    paths = {
        "/api/v1/" + path
        for path in (
            "session",
            "events/live",
            "boards",
            "overview",
            "lane",
            "tasks",
            "tasks/{task_id}",
            "tasks/{task_id}/events",
            "activity",
            "attachments/{attachment_id}",
            "commit-links",
            "pending",
            "presence",
            "docs",
            "docs/{doc_id}",
            "docs/{doc_id}/versions",
            "docs/{doc_id}/versions/{version}",
            "docs/{doc_id}/versions/{version}/body",
            "docs/{doc_id}/versions/{version}/raw",
            "docs/{doc_id}/diff",
            "docs/{doc_id}/threads",
            "docs/{doc_id}/threads/{root_id}/replies",
            "docs/{doc_id}/versions/{version}/markers",
        )
    }
    assert set(schema["paths"]) == paths
    operations = []
    for resource in schema["paths"].values():
        assert set(resource) == {"get"}
        operations.append(resource["get"]["operationId"])
        assert "422" not in resource["get"]["responses"]
        assert "401" in resource["get"]["responses"]
    assert len(set(operations)) == len(operations)
    session = schema["components"]["schemas"]["SessionStatus"]
    assert set(session["properties"]) == {"authenticated", "generation"}


def test_bootstrap_is_opaque_bounded_and_scoped():
    from agent_board.store_threads import AllBoards, Boards
    from agent_board.web_api.context import BootstrapCache

    now = [1.0]
    cache = BootstrapCache(clock=lambda: now[0])
    principal = cache.bind(b"one")
    scope = Boards(frozenset({"board"}))
    token = principal.mint(scope, 876543210)
    assert "876543210" not in token and token != principal.mint(scope, 876543210)
    assert principal.lookup(scope, token) == 876543210
    assert principal.lookup(AllBoards(), token) is None
    assert cache.bind(b"two").lookup(scope, token) is None
    assert BootstrapCache().bind(b"one").lookup(scope, token) is None
    now[0] += 30
    assert principal.lookup(scope, token) is None
    old = principal.mint(scope, 1)
    for value in range(128):
        latest = principal.mint(scope, value)
    assert principal.lookup(scope, old) is None
    assert principal.lookup(scope, latest) == 127


def test_session_reports_only_authentication_and_generation(http_board):
    headers = http_board.owner_headers()
    response = http_board.call("GET", "/api/v1/session", headers=headers)
    assert response.status == 200
    assert set(response.data) == {"authenticated", "generation"}
    assert response.data["authenticated"] is True
    assert isinstance(response.data["generation"], str) and response.data["generation"]
    assert response.headers["Cache-Control"] == "no-store"
    assert http_board.call("GET", "/api/v1/session", headers=headers).data == response.data


def test_api_uses_nested_errors_and_existing_tcp_agent_paths_remain_flat(http_board):
    cases = (
        ("GET", "session", 401, "unauthorized"),
        ("GET", "tasks", 401, "unauthorized"),
        ("GET", "missing", 404, "not_found"),
        ("POST", "session", 405, "method_not_allowed"),
    )
    for method, path, status, code in cases:
        response = http_board.call(method, "/api/v1/" + path)
        assert response.status == status
        assert response.data["error"]["code"] == code
        assert set(response.data["error"]) == {"code", "message"}
        assert response.headers["Cache-Control"] == "no-store"
    assert http_board.call("GET", "/whoami").data == {"error": "not_allowed"}


def test_bad_query_rejected_without_echo(http_board):
    headers = http_board.owner_headers()
    for path in ("session?unexpected=marker", "tasks?limit=marker", "tasks?limit=1&limit=2", "tasks?limit=0"):
        response = http_board.call("GET", "/api/v1/" + path, headers=headers)
        assert (response.status, response.data) == (
            400,
            {"error": {"code": "invalid_input", "message": "Invalid request."}},
        )


def test_failed_reader_open_prevents_ready_and_releases_lock(tmp_path, monkeypatch):
    from threading import Event

    import pytest

    from agent_board import server
    from agent_board.errors import BoardError
    from agent_board.paths import Paths

    def unavailable(*args, **kwargs):
        raise OSError

    monkeypatch.setattr("agent_board.web_api.reader.open_read_connection", unavailable)
    ready = Event()
    paths = Paths()
    paths.prepare_home()
    with server.create_server(paths.db, port=0) as board:

        def announce():
            ready.set()
            board.request_stop()

        with pytest.raises(BoardError):
            board.serve_forever(on_ready=announce)
    assert not ready.is_set()
    assert not paths.socket.exists()
    with paths.server_lock(paths.db):
        pass


def _resources(task):
    return ("session", "boards", "overview?live_bootstrap=true", "lane", "tasks", f"tasks/{task}", f"tasks/{task}/events", "activity", "pending", "presence")


def _assert_public_keys(value):
    if isinstance(value, list):
        for item in value:
            _assert_public_keys(item)
    elif isinstance(value, dict):
        assert value.get("type") != "unknown", value.get("id")
        assert not value.keys() & {
            "handle",
            "secret",
            "worktree",
            "path",
            "owned_files",
            "token",
            "cookie_key",
            "login_code",
            "thread_uuid",
            "binding",
            "nonce",
            "nonce_hash",
            "session_handle",
            "recipients",
            "window_id",
            "selector",
            "raw",
            "watermark",
        }
        for item in value.values():
            _assert_public_keys(item)


def test_every_resource_requires_owner(http_board):
    task = http_board.create()["task_id"]
    for path in _resources(task):
        response = http_board.call("GET", "/api/v1/" + path)
        assert response.status == 401, path
        assert response.data["error"]["code"] == "unauthorized"


def test_answering_owner_decision_clears_owner_next(http_board):
    task, claim = http_board.start()
    asked = http_board.question(task, claim)
    headers = http_board.owner_headers()

    def assert_owner_next(expected):
        (row,) = http_board.ok("GET", "/api/v1/tasks", headers=headers)["items"]
        assert row["id"] == task
        assert row["owner_next"] is expected

        detail = http_board.ok("GET", f"/api/v1/tasks/{task}", headers=headers)
        assert detail["owner_next"] is expected

        events = http_board.ok("GET", "/api/v1/activity", headers=headers)["items"]
        (ask_event,) = (event for event in events if event["id"] == asked["id"])
        assert ask_event["task_id"] == task
        assert ask_event["owner_next"] is expected

    assert_owner_next(True)
    http_board.relay(asked["data"]["decision_id"], "overall")
    assert_owner_next(False)


def test_public_projections_omit_internal_metadata(http_board):
    from contextlib import closing
    import json
    import sqlite3

    task, claim = http_board.start()
    http_board.question(task, claim)
    marker = "internal-fixture-marker"
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute("UPDATE events SET data=json_set(data, '$.internal_annotation', ?, '$.worktree', ?)", (marker, marker))
    headers = http_board.owner_headers()
    for path in _resources(task):
        reply = http_board.call("GET", "/api/v1/" + path, headers=headers)
        assert reply.status == 200, path
        serialized = json.dumps(reply.data)
        assert marker not in serialized
        assert str(http_board.repo) not in serialized
        _assert_public_keys(reply.data)
        assert reply.headers["Cache-Control"] == "no-store"


def test_presence_reports_live_wake_without_binding_details(http_board, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing
    from uuid import uuid4

    from agent_board.pickup_runtime import PickupRuntime
    from agent_board.store_threads import Boards
    from agent_board.web_api.context import ApiState
    from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER

    claude_binding, codex_binding, other_session_binding = str(uuid4()), str(uuid4()), str(uuid4())
    nonce_hash = "private-synthetic-nonce-hash"
    with closing(sqlite3.connect(http_board.database)) as db, db:
        claude_handle = db.execute("SELECT handle FROM sessions WHERE name=?", (COORDINATOR,)).fetchone()[0]
        db.execute("UPDATE agents SET kind='cursor' WHERE name=?", (OBSERVER,))
        db.executemany(
            """INSERT INTO wake_targets(agent, method, thread_uuid, state, session_handle, nonce_hash, set_at)
               VALUES (?, ?, ?, ?, (SELECT handle FROM sessions WHERE name=?), ?, ?)""",
            [
                (COORDINATOR, "claude_channel", claude_binding, "verified", COORDINATOR, nonce_hash, 100),
                (BUILDER, "codex_queue", codex_binding, "verified", BUILDER, None, 100),
                (REPLACEMENT, "none", None, "off", REPLACEMENT, None, 100),
            ],
        )
    connected = True
    codex_available = False
    checks = []

    def channel_connected(runtime, agent, handle, binding):
        checks.append((agent, handle, binding))
        return connected

    monkeypatch.setattr(PickupRuntime, "channel_connected", channel_connected, raising=False)
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda self: codex_available))
    headers = http_board.owner_headers()

    def read():
        response = http_board.call("GET", "/api/v1/presence", headers=headers)
        assert response.status == 200
        serialized = json.dumps(response.data)
        for marker in (claude_binding, codex_binding, other_session_binding, nonce_hash, claude_handle):
            assert marker not in serialized
        _assert_public_keys(response.data)
        return {item["name"]: item["wake"] for item in response.data["items"]}

    rows = read()
    assert rows[COORDINATOR] == {"state": "verified", "unavailable_reason": None, "expires_at": None, "board": None}
    assert rows[REVIEWER] == {"state": "unavailable", "unavailable_reason": "terminal_channel_required", "expires_at": None, "board": None}
    assert rows[OBSERVER] == {"state": "unavailable", "unavailable_reason": "unsupported_tool", "expires_at": None, "board": None}
    assert rows[BUILDER] == {"state": "unavailable", "unavailable_reason": "codex_unavailable", "expires_at": None, "board": None}
    assert rows[REPLACEMENT] == {"state": "off", "unavailable_reason": None, "expires_at": None, "board": None}
    assert set(checks) == {(COORDINATOR, claude_handle, claude_binding)}

    connected = False
    codex_available = True
    rows = read()
    assert rows[COORDINATOR] == {"state": "unavailable", "unavailable_reason": "channel_disconnected", "expires_at": None, "board": None}
    assert rows[BUILDER] == {"state": "verified", "unavailable_reason": None, "expires_at": None, "board": None}

    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute(
            """INSERT INTO wake_targets(agent, method, thread_uuid, state, session_handle, set_at)
               VALUES (?, 'claude_channel', ?, 'pending', ?, 100)""",
            (REVIEWER, other_session_binding, claude_handle),
        )
        db.execute("UPDATE wake_targets SET state='pending' WHERE agent=?", (COORDINATOR,))
    connected = True
    checks.clear()
    rows = read()
    assert rows[COORDINATOR] == {"state": "pending", "unavailable_reason": None, "expires_at": None, "board": None}
    assert rows[REVIEWER] == {"state": "unavailable", "unavailable_reason": "terminal_channel_required", "expires_at": None, "board": None}
    assert set(checks) == {(COORDINATOR, claude_handle, claude_binding)}

    def lasts_until(expires_at):
        with closing(sqlite3.connect(http_board.database)) as db, db:
            db.execute(
                """UPDATE wake_targets SET state='verified', generation=1, generation_floor=1, expires_at=?,
                   channel=(SELECT channel FROM team_members WHERE agent=wake_targets.agent),
                   repo_id='0123456789abcdef0123456789abcdef' WHERE agent IN (?, ?)""",
                (expires_at, COORDINATOR, BUILDER),
            )

    lasts_until(4_000_000_000.0)
    assert read()[BUILDER] == {"state": "verified", "unavailable_reason": None, "expires_at": "2096-10-02T07:06:40Z", "board": CHANNEL}
    lasts_until(100.0)
    connected = codex_available = False  # A passed date outranks a runtime that is down: renewing comes first.
    rows = read()
    assert rows[BUILDER] == {"state": "expired", "unavailable_reason": None, "expires_at": None, "board": CHANNEL}
    assert rows[COORDINATOR] == {"state": "expired", "unavailable_reason": None, "expires_at": None, "board": CHANNEL}

    monkeypatch.setattr(ApiState, "_visibility", lambda _: Boards(frozenset()))
    checks.clear()
    assert read() == {}
    assert checks == []


def test_presence_wake_falls_back_without_live_runtime(board):
    import asyncio
    from uuid import uuid4

    from agent_board.store_threads import AllBoards
    from agent_board.web_api.boards import list_presence
    from agent_board.web_api.context import ApiContext, BootstrapCache
    from agent_board.web_api.pagination import BoardPageQuery, CursorCodec
    from agent_board.web_api.reader import ReadPool
    from conftest import BUILDER, COORDINATOR, OBSERVER, REPLACEMENT, REVIEWER

    with board.store._write():
        db = board.store._db
        db.executemany(
            """INSERT INTO wake_targets(agent, method, thread_uuid, state, session_handle, set_at)
               VALUES (?, ?, ?, ?, (SELECT handle FROM sessions WHERE name=?), ?)""",
            [
                (BUILDER, "codex_queue", str(uuid4()), "verified", BUILDER, 100),
                (COORDINATOR, "claude_channel", str(uuid4()), "approved", COORDINATOR, 100),
                (REVIEWER, "claude_channel", str(uuid4()), "pending", REVIEWER, 100),
                (OBSERVER, "claude_channel", str(uuid4()), "stale", OBSERVER, 100),
                (REPLACEMENT, "parent", None, "off", REPLACEMENT, 100),
            ],
        )
    pool = ReadPool(board.path)
    context = ApiContext(
        AllBoards(), "generation", CursorCodec(b"x" * 32, "generation"),
        board.clock.now(), BootstrapCache().bind(b"principal"), lambda: None, pool, lambda: None,
    )
    pool.start()
    try:
        page = asyncio.run(list_presence(context, BoardPageQuery()))
    finally:
        pool.close()
        pool.wait_closed()
    wakes = {item.name: item.wake.model_dump() if item.wake is not None else None for item in page.items}
    assert wakes[BUILDER] == {"state": "unavailable", "unavailable_reason": "codex_unavailable", "expires_at": None, "board": None}
    assert wakes[COORDINATOR] == {"state": "unavailable", "unavailable_reason": "channel_disconnected", "expires_at": None, "board": None}
    assert wakes[REVIEWER] == {"state": "unavailable", "unavailable_reason": "channel_disconnected", "expires_at": None, "board": None}
    assert wakes[OBSERVER] == {"state": "stale", "unavailable_reason": None, "expires_at": None, "board": None}
    assert wakes[REPLACEMENT] is None


@pytest.mark.parametrize(("state", "reason", "shown"), [
    (None, None, ("off", None)),
    ("pending", "opencode_stopped", ("pending", None)),
    ("approved", None, ("approved", None)),
    ("approved", "opencode_stopped", ("unavailable", "wake_on_hold")),
    ("verified", None, ("verified", None)),
    ("verified", "interrupted", ("unavailable", "wake_on_hold")),
    ("verified", "opencode_archived", ("unavailable", "wake_on_hold")),
    ("verified", "queued", ("verified", None)),  # The notice waits in the chat: the wake works.
    ("stale", "opencode_gone", ("stale", None)),
    ("off", None, ("off", None)),
])
def test_presence_tells_how_an_opencode_chat_can_be_reached(http_board, monkeypatch, state, reason, shown):
    import json
    import sqlite3
    from contextlib import closing

    from agent_board.pickup_runtime import PickupRuntime
    from conftest import BUILDER

    asked = []

    def hold_reason(runtime, agent, generation):
        asked.append((agent, generation))
        return reason

    monkeypatch.setattr(PickupRuntime, "hold_reason", hold_reason)
    monkeypatch.setattr(PickupRuntime, "wake_available", property(lambda self: False))  # Codex says nothing about OpenCode.
    with closing(sqlite3.connect(http_board.database)) as db, db:
        db.execute("UPDATE agents SET kind='opencode' WHERE name=?", (BUILDER,))
        if state is not None:
            db.execute(
                """INSERT INTO wake_targets(agent, method, thread_uuid, state, session_handle, set_at, generation, generation_floor,
                                            expires_at, channel, repo_id)
                   VALUES (?, 'opencode_session', 'ses_syntheticchat01', ?, (SELECT handle FROM sessions WHERE name=?), 100, ?, 1, ?,
                           (SELECT channel FROM team_members WHERE agent=?), '0123456789abcdef0123456789abcdef')""",
                (BUILDER, state, BUILDER, int(state == "verified"), 4_000_000_000.0 if state == "verified" else None, BUILDER),
            )
    response = http_board.call("GET", "/api/v1/presence", headers=http_board.owner_headers())
    assert response.status == 200
    assert "ses_syntheticchat01" not in json.dumps(response.data)
    wake = next(item["wake"] for item in response.data["items"] if item["name"] == BUILDER)
    assert (wake["state"], wake["unavailable_reason"]) == shown
    assert (wake["expires_at"] is not None) is (shown[0] == "verified")
    assert asked in ([], [(BUILDER, int(state == "verified"))])


def test_hidden_and_missing_resources_indistinguishable(http_board, monkeypatch):
    from agent_board.store_threads import Boards
    from agent_board.web_api.context import ApiState

    task = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    monkeypatch.setattr(ApiState, "_visibility", lambda _: Boards(frozenset()))
    for suffix in ("", "/events"):
        hidden = http_board.call("GET", f"/api/v1/tasks/{task}{suffix}", headers=headers)
        missing = http_board.call("GET", f"/api/v1/tasks/T999999{suffix}", headers=headers)
        assert hidden.status == missing.status == 404
        assert hidden.data == missing.data
    for resource in ("boards", "tasks", "pending", "presence", "activity"):
        reply = http_board.call("GET", "/api/v1/" + resource, headers=headers)
        assert reply.status == 200, resource
        assert reply.data["items"] == []
        assert reply.data["next_cursor"] is None


def test_public_event_timestamp_is_utc_rfc3339(http_board):
    from datetime import datetime, timedelta

    task = http_board.create()["task_id"]
    reply = http_board.call("GET", f"/api/v1/tasks/{task}/events", headers=http_board.owner_headers())
    stamp = reply.data["items"][0]["created_at"]
    assert isinstance(stamp, str)
    parsed = datetime.fromisoformat(stamp)
    assert parsed.utcoffset() == timedelta(0)
    assert parsed.timestamp() == http_board.clock.now()


def test_task_continuation_survives_inserts_and_rejects_changed_filter(http_board):
    from urllib.parse import urlencode

    ids = [http_board.create()["task_id"] for _ in range(3)]
    headers = http_board.owner_headers()
    page = http_board.call("GET", "/api/v1/tasks?limit=1", headers=headers)
    assert [item["id"] for item in page.data["items"]] == [ids[2]]
    cursor = page.data["next_cursor"]
    http_board.create()
    continuation = urlencode({"before": cursor})
    page = http_board.call("GET", "/api/v1/tasks?" + continuation, headers=headers)
    assert [item["id"] for item in page.data["items"]] == ids[1::-1]
    assert page.data["next_cursor"] is None
    reply = http_board.call("GET", "/api/v1/tasks?state=ready&" + continuation, headers=headers)
    assert (reply.status, reply.data["error"]["code"]) == (400, "invalid_cursor")


def test_bootstrap_opt_in_and_session_generation_agree(http_board):
    http_board.create()
    headers = http_board.owner_headers()
    generation = http_board.call("GET", "/api/v1/session", headers=headers).data["generation"]
    for query, requested in (("", False), ("?live_bootstrap=true", True)):
        reply = http_board.call("GET", "/api/v1/overview" + query, headers=headers)
        assert reply.status == 200
        assert reply.data["generation"] == generation
        assert bool(reply.data["bootstrap_cursor"]) is requested
        assert reply.data["snapshot_event_id"].startswith("e-")


def test_overview_contract_has_closed_counts_and_recency(http_board):
    from datetime import datetime

    from agent_board.states import STATES
    from agent_board.web_api import create_api_app

    task, claim = http_board.start()
    http_board.question(task, claim)
    reply = http_board.call("GET", "/api/v1/overview", headers=http_board.owner_headers())
    assert reply.status == 200
    assert set(reply.data["counts"]) == set(STATES)
    assert reply.data["counts"]["cancelled"] == {"count": 0, "capped": False}
    ask = reply.data["pending"]["items"][0]
    assert datetime.fromisoformat(ask["asked_at"]).timestamp() == http_board.clock.now()
    models = create_api_app().openapi()["components"]["schemas"]
    counts = models["TaskCounts"]
    assert counts["additionalProperties"] is False
    assert set(counts["required"]) == set(STATES)
    assert set(models["PresenceClaim"]["properties"]["state"]["enum"]) == set(STATES)
    assert set(models["PresenceItem"]["properties"]["kind"]["enum"]) == {"claude", "codex", "cursor", "opencode", "other"}


def test_event_union_is_narrowable_and_tasks_have_latest_time(http_board):
    from datetime import datetime

    from agent_board.server import _WAIT_EVENT_TYPES
    from agent_board.web_api import create_api_app
    from agent_board.web_api.tasks import _EVENT_MODELS

    schema = create_api_app().openapi()
    models = schema["components"]["schemas"]
    system = set(models["SystemEvent"]["properties"]["type"]["enum"])
    assert system.isdisjoint(_EVENT_MODELS)
    assert system | set(_EVENT_MODELS) >= _WAIT_EVENT_TYPES
    assert models["EventItem"]["discriminator"]["mapping"]["pr.opened"] == "#/components/schemas/PullRequestOpenedEvent"
    for resource in schema["paths"].values():
        for parameter in resource["get"].get("parameters", []):
            if parameter["name"] == "before":
                assert any(branch.get("maxLength") == 512 for branch in parameter["schema"]["anyOf"])
    task = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    listing = http_board.call("GET", "/api/v1/tasks", headers=headers).data["items"][0]
    detail = http_board.call("GET", "/api/v1/tasks/" + task, headers=headers).data
    assert detail["latest_event_at"] == listing["latest_event_at"]
    assert datetime.fromisoformat(detail["latest_event_at"]).timestamp() == http_board.clock.now()
    response = http_board.call("GET", "/api/v1/tasks?before=" + "a" * 513, headers=headers)
    assert (response.status, response.data["error"]["code"]) == (400, "invalid_cursor")


def test_rest_doc_comment_names_its_kind_without_invalid_payload_fallback(http_board, caplog):
    from agent_board.web_api.tasks import EventPage, SystemEvent
    from conftest import BUILDER

    sentinel = "doc-comment-payload-044"
    initial = http_board.ok(
        "POST",
        "/docs/create",
        as_agent=BUILDER,
        body={
            "board": CHANNEL,
            "title": "Notes",
            "body": "Page",
            "reason": "Initial",
        },
    )
    comment = http_board.ok("POST", "/docs/comment", as_agent=BUILDER, body={"doc_id": initial["subject"], "text": sentinel})
    response = http_board.call("GET", "/api/v1/activity", headers=http_board.owner_headers())
    assert response.status == 200
    assert sentinel not in str(response.data)
    (item,) = (event for event in EventPage.model_validate(response.data).items if event.id == comment["id"])
    assert isinstance(item, SystemEvent)
    assert item.type == "doc.comment"
    assert item.payload.model_dump() == {}
    assert "event_payload_invalid" not in caplog.text


def test_rest_task_move_names_its_kind_and_the_new_builder(http_board, caplog):
    from conftest import COORDINATOR
    from agent_board.web_api.tasks import EventPage, TaskMoveEvent

    item = http_board.create()
    http_board.ok("POST", "/team/create", as_agent=COORDINATOR, body={"team": "destination", "channel": CHANNEL})
    event = http_board.ok(
        "POST",
        f"/tasks/{item['task_id']}/move",
        as_agent=COORDINATOR,
        body={
            "cause": item["id"],
            "team": "destination",
            "expected_team": "claude",
            "expected_state": "ready",
        },
    )
    response = http_board.call("GET", "/api/v1/activity", headers=http_board.owner_headers())
    assert response.status == 200
    (entry,) = (e for e in EventPage.model_validate(response.data).items if e.id == event["id"])
    assert isinstance(entry, TaskMoveEvent) and entry.type == "task.move" and set(entry.payload.model_dump()) == {"builder"}
    assert "event_payload_invalid" not in caplog.text
