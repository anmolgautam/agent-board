"""Exercise the packaged React shell over the real owner listener."""

import asyncio
from contextlib import closing
from http.client import HTTPConnection
from importlib.resources import files
import re
from threading import Event, current_thread
from time import sleep
from urllib.parse import urlsplit

import pytest

from helpers_server import http_board  # noqa: F401
from waits import MUST_HAPPEN


def document():
    return files("agent_board").joinpath("web_dist", "index.html").read_bytes()


def refs(html):
    return re.findall(r'(?:src|href)="(/[^"]+)"', html.decode())


def test_resources_are_self_contained():
    html = document()
    assert b'id="root"' in html
    assert not re.search(rb"<script(?![^>]* src=)", html)
    paths = refs(html)
    assert any(p.endswith(".css") for p in paths)
    assert any(p.startswith("/assets/") and p.endswith(".js") for p in paths)
    for path in paths:
        content = files("agent_board").joinpath("web_dist", path[1:]).read_bytes()
        assert content
        if path.endswith(".js"):
            assert b"Fixture data until the live stream is connected" not in content


def get(board, path, headers=None):
    address = urlsplit(board.origin)
    with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as connection:
        connection.request("GET", path, headers=headers or {})
        r = connection.getresponse()
        return r.status, r.headers, r.read()


@pytest.mark.parametrize("path", ["/", "/agents", "/unknown/route", "/tasks/T1", "/legacy", "/legacy/tasks/T1", "/theme-init.js", "/assets/missing.js"])
def test_requires_owner(http_board, path):
    status, headers, _ = get(http_board, path)
    assert status == 303 and headers["location"] == "/login-required"
    assert headers["cache-control"] == "no-store"


def test_navigation_and_assets(http_board):
    from agent_board.web_policy import DEFAULT_CSP

    auth = http_board.owner_headers()
    html = document()
    for path in ("/", "/index.html", "/tasks/T1", "/dashboard?board=%23alpha", "/agents/builder", "/docs/DOC-5", "/all?sort=updated", "/other/path"):
        status, headers, payload = get(http_board, path, auth)
        assert status == 200 and payload == html
        assert headers["cache-control"] == "no-store"
        assert headers["content-security-policy"] == DEFAULT_CSP
    for path in refs(html):
        assert get(http_board, path)[0] == 303
        status, headers, payload = get(http_board, path, auth)
        assert status == 200 and payload == files("agent_board").joinpath("web_dist", path[1:]).read_bytes()
        assert headers["content-type"].split(";")[0] == ("text/css" if path.endswith(".css") else "text/javascript")
        if path.startswith("/assets/"):
            assert "immutable" in headers["cache-control"] and "private" in headers["cache-control"]
        else:
            assert headers["cache-control"] == "no-store"
        assert headers["content-security-policy"] == DEFAULT_CSP


def test_reserved_paths_and_api(http_board):
    auth = http_board.owner_headers()
    for path in ("/assets", "/assets/missing.js", "/absent.css", "/api/unknown", "/API/v1/overview", "/login-test", "/legacy/other"):
        status, _, payload = get(http_board, path, auth)
        assert status in (403, 404) and b'id="root"' not in payload
    assert get(http_board, "/api/v1/overview")[0] == 401
    status, headers, payload = get(http_board, "/api/v1/overview", auth)
    assert status == 200, payload[:160]
    assert headers["content-type"].startswith("application/json")


def test_cold_overview_tolerates_delayed_projection(http_board, monkeypatch):
    from agent_board.web_api import boards

    approved_read_seconds = 2.0
    original = boards._overview

    def delayed(*args, **kwargs):
        sleep(approved_read_seconds * 0.6)
        return original(*args, **kwargs)

    monkeypatch.setattr(boards, "_overview", delayed)
    status, _, payload = get(http_board, "/api/v1/overview", http_board.owner_headers())
    assert status == 200, payload[:160]


def test_startup_tolerates_delayed_reader_connection(request, monkeypatch):
    from agent_board.web_api import reader

    approved_web_start_seconds = 6.0
    original = reader.open_read_connection

    def delayed(*args, **kwargs):
        if current_thread().name == "board-read-3":
            sleep(approved_web_start_seconds * 0.55)
        return original(*args, **kwargs)

    monkeypatch.setattr(reader, "open_read_connection", delayed)
    board = request.getfixturevalue("http_board")
    assert get(board, "/api/v1/overview", board.owner_headers())[0] == 200


@pytest.fixture
def delay_live_feed_close(monkeypatch):
    from agent_board.web_api.reader import ReadPool

    original = asyncio.to_thread
    closing_pools = []

    async def delayed(func, /, *args, **kwargs):
        pool = getattr(func, "__self__", None)
        if isinstance(pool, ReadPool) and pool._workers == 1 and func.__name__ == "close":
            closing_pools.append(pool)
            await asyncio.sleep(0.12)
        return await original(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", delayed)
    yield
    closed_before_exit = [pool._closed for pool in closing_pools]
    for pool in closing_pools:
        pool.close()
        pool.wait_closed()
    assert closed_before_exit == [True]


def test_overview_closes_live_feed_before_shutdown(delay_live_feed_close, http_board):
    assert get(http_board, "/api/v1/overview", http_board.owner_headers())[0] == 200


def test_live_feed_close_has_a_bound(tmp_path, monkeypatch, caplog):
    from agent_board.store import Store
    from agent_board.web_api import live_feed, reader
    from agent_board.web_api.errors import ApiError

    database = tmp_path / "live-feed.sqlite"
    with closing(Store(database)):
        pass
    feed = live_feed.LiveFeed(database)
    entered = Event()
    release = Event()

    def stall(*_args):
        entered.set()
        release.wait()
        return []

    monkeypatch.setattr(live_feed, "read_keys", stall)
    monkeypatch.setattr(reader, "_READ_SECONDS", 0.05)
    monkeypatch.setattr(live_feed, "_LIVE_READER_CLOSE_SECONDS", 0.08, raising=False)

    async def exercise():
        async def run_feed():
            async with feed.running(asyncio.Event()):
                assert await asyncio.to_thread(entered.wait, MUST_HAPPEN)

        try:
            with pytest.raises(ApiError, match="unavailable"):
                await asyncio.wait_for(run_feed(), timeout=1)
        finally:
            release.set()

    asyncio.run(exercise())
    assert any(record.getMessage() == "web_event_reader_close_timeout" for record in caplog.records)
    feed._reader.wait_closed()


def test_legacy_navigation_and_saved_links(http_board):
    task, _ = http_board.start()
    auth = http_board.owner_headers()
    for path in ("/legacy", "/legacy/tasks/" + task):
        status, headers, payload = get(http_board, path, auth)
        assert status == 200
        links = re.findall(rb'href="(/[^"]*)"', payload)
        assert links and all(p.startswith(b"/legacy") for p in links)
        assert b'href="/legacy/tasks/' + task.encode() + b'"' in payload
        assert "sha256-" in headers["content-security-policy"]
    for path in ("/rooms/R1", "/tasks/" + task + "?full=1", "/tasks/" + task + "?full=1&before=e-10"):
        status, headers, _ = get(http_board, path, auth)
        assert status == 303 and headers["location"] == "/legacy" + path


def copy_bundle(tmp_path):
    root = files("agent_board").joinpath("web_dist")
    target = tmp_path / "web_dist"
    (target / "assets").mkdir(parents=True)
    for item in ("index.html", *(p[1:] for p in refs(document()))):
        (target / item).write_bytes(root.joinpath(item).read_bytes())
    return target


@pytest.fixture(params=["absent", "theme-init.js", "assets/*.js", "assets/*.css", "invalid-html", "empty-script"])
def missing_build(tmp_path, monkeypatch, request):
    from agent_board import web_static

    part = request.param
    if part != "absent":
        root = copy_bundle(tmp_path)
        if part == "invalid-html":
            (root / "index.html").write_bytes(b"\xff")
        elif part == "empty-script":
            next(root.glob("assets/*.js")).write_bytes(b"")
        else:
            next(root.glob(part)).unlink()
    monkeypatch.setattr(web_static, "files", lambda package: tmp_path)


def test_missing_build_falls_back_to_legacy(missing_build, http_board, caplog):
    task, _ = http_board.start()
    auth = http_board.owner_headers()
    for path in ("/", "/tasks/" + task):
        assert get(http_board, path)[0] == 303
        status, _, body = get(http_board, path, auth)
        assert status == 200 and b'id="root"' not in body
    assert any(r.message == "web_dist_missing" for r in caplog.get_records("setup"))


def test_saved_room_link_preserves_the_legacy_response(http_board):
    from agent_board.store import Store
    from helpers_server import CHANNEL

    with closing(Store(http_board.database)) as store:
        room = store.sidebar_rooms([CHANNEL])[CHANNEL]
    auth = http_board.owner_headers()
    status, headers, _ = get(http_board, f"/rooms/{room}", auth)
    assert (status, headers["location"]) == (303, f"/legacy/rooms/{room}")
    assert get(http_board, headers["location"], auth)[0] == 409  # D-89


def test_http_board_reports_supervisor_startup_error(request, monkeypatch):
    from agent_board.server import _AsgiServer
    from agent_board.web_runtime import WebRuntimeStartFailed

    def fail_start(_service):
        raise WebRuntimeStartFailed()

    monkeypatch.setattr(_AsgiServer, "_start_tcp", fail_start)
    with pytest.raises(WebRuntimeStartFailed, match="web_runtime_start_failed"):
        request.getfixturevalue("http_board")


@pytest.mark.parametrize("case", ["header-only", "empty", "expired"])
def test_current_browser_login_is_required_for_each_packaged_route(http_board, case):
    if case == "expired":
        headers = http_board.owner_headers()
        http_board.clock.advance(30 * 24 * 60 * 60)
    elif case == "empty":
        port = urlsplit(http_board.origin).port
        headers = {"Cookie": f"board_owner_{port}="}
    else:
        # Scheme alone never establishes a browser login. No private proof is used.
        headers = {"Authorization": "Bearer synthetic-test-marker"}
    for path in ("/", "/tasks/T1", "/other/path", *refs(document())):
        status, response, body = get(http_board, path, headers)
        assert (status, response["location"], body) == (303, "/login-required", b"")
        assert response["cache-control"] == "no-store"


@pytest.fixture
def extra_assets(tmp_path, monkeypatch):
    from agent_board import web_static

    copy_bundle(tmp_path)
    types = {"body-12345678.woff2": "font/woff2", "cover-12345678.avif": "image/avif", "main-12345678.js.map": "application/json", "logo.svg": "image/svg+xml"}
    for name in types:
        (tmp_path / "web_dist" / "assets" / name).write_bytes(b"fixture")
    monkeypatch.setattr(web_static, "files", lambda _: tmp_path)
    return types


def test_local_build_can_include_fonts_images_and_maps(extra_assets, http_board):
    headers = http_board.owner_headers()
    for name, media in extra_assets.items():
        status, response, body = get(http_board, "/assets/" + name, headers)
        assert status == 200 and body == b"fixture" and response["content-type"] == media
        cache = response["cache-control"]
        assert ("immutable" in cache) == ("12345678" in name)


def test_local_owner_fixture_requires_its_exact_browser_login(tmp_path):
    """Exercise the page dispatcher in process without a listener or saved credentials."""
    from email.message import Message
    from types import SimpleNamespace
    from agent_board.auth import RequestAuth
    from agent_board.store import Store
    from agent_board.web_legacy import _browser_page
    from agent_board.web_static import load_build

    build = load_build()
    with closing(Store(tmp_path / "isolated.sqlite")) as store:
        proof = store.bootstrap_owner()
        auth = RequestAuth(store, proof)
        port = 7400
        service = SimpleNamespace(auth=auth, port=port)
        value = auth.exchange(auth.open(proof), port=port).partition(";")[0]
        for field, sample in (("Authorization", "Bearer " + proof), ("Cookie", value + "x")):
            headers = Message()
            headers[field] = sample
            for path in ("/", "/tasks/T1", "/other/path", *refs(document())):
                response = _browser_page(service, headers, path, "", build)
                assert response.status_code == 303
                assert response.headers["location"] == "/login-required"
                assert response.headers["cache-control"] == "no-store"
                assert not response.body


def test_linked_optional_resources_are_skipped(tmp_path, monkeypatch):
    from agent_board import web_static

    root = copy_bundle(tmp_path)
    (root / "assets/logo.png").symlink_to(root / "theme-init.js")
    monkeypatch.setattr(web_static, "files", lambda _: tmp_path)
    build = web_static.load_build()
    assert "/index.html" in build and "/assets/logo.png" not in build


@pytest.mark.parametrize("part", [".", "assets", "index.html", "theme-init.js", "assets/*.js"])
def test_linked_required_resource_uses_legacy(tmp_path, monkeypatch, part, caplog):
    from agent_board import web_static

    root = copy_bundle(tmp_path)
    entry = root if part == "." else next(root.glob(part))
    target = entry.rename(tmp_path / "fixture")
    entry.symlink_to(target, target_is_directory=target.is_dir())
    monkeypatch.setattr(web_static, "files", lambda _: tmp_path)
    assert not web_static.load_build()
    assert any(r.message == "web_dist_missing" for r in caplog.records)


def test_skipped_entries_log_one_count_without_names(tmp_path, monkeypatch, caplog):
    from agent_board import web_static

    root = copy_bundle(tmp_path)
    for name in ("sample.wasm", "sample.json", "sample.txt", ".sample.js"):
        (root / "assets" / name).write_bytes(b"fixture")
    (root / "assets/sample.svg").symlink_to(root / "theme-init.js")
    monkeypatch.setattr(web_static, "files", lambda _: tmp_path)
    assert web_static.load_build()
    records = [r.message for r in caplog.records if r.name == "agent_board.web_static"]
    assert records == ["web_dist_skipped count=5"]


def test_all_tasks_search_counts_and_cursor_use_the_same_query(http_board):
    from urllib.parse import urlencode

    first = http_board.create()["task_id"]
    second = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    path = "/api/v1/tasks?" + urlencode({"q": "old tool", "sort": "updated", "limit": 1})
    reply = http_board.call("GET", path, headers=headers)
    assert reply.status == 200
    assert [row["id"] for row in reply.data["items"]] == [second]
    assert reply.data["group_counts"]["all"] == 2
    cursor = reply.data["next_cursor"]
    following = http_board.call("GET", path + "&" + urlencode({"before": cursor}), headers=headers)
    assert [row["id"] for row in following.data["items"]] == [first]
    invalid = http_board.call("GET", path.replace("sort=updated", "sort=created") + "&" + urlencode({"before": cursor}), headers=headers)
    assert invalid.status == 400 and invalid.data["error"]["code"] == "invalid_cursor"
    incompatible = http_board.call("GET", "/api/v1/tasks?state=done&group=ready", headers=headers)
    assert incompatible.status == 400 and incompatible.data["error"]["code"] == "invalid_input"


def test_lane_counts_and_previews_are_exclusive_bounded_and_authenticated(http_board):
    for _ in range(7):
        http_board.create()
    assert http_board.call("GET", "/api/v1/lane").status == 401
    headers = http_board.owner_headers()
    reply = http_board.call("GET", "/api/v1/lane?tz=Asia%2FKolkata", headers=headers)
    assert reply.status == 200
    groups = {group["key"]: group for group in reply.data["groups"]}
    assert groups["ready"]["count"] == 7
    assert len(groups["ready"]["preview"]) == 5
    assert sum(group["count"] for group in groups.values()) == 7
    invalid = http_board.call("GET", "/api/v1/lane?tz=Mars%2FBase", headers=headers)
    assert invalid.status == 400 and invalid.data["error"]["code"] == "invalid_input"


def test_all_tasks_updated_paging_refreshes_new_and_moved_tasks_without_duplicates(http_board):
    from urllib.parse import urlencode

    from conftest import COORDINATOR

    first = http_board.create()["task_id"]
    middle = http_board.create()["task_id"]
    latest = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    path = "/api/v1/tasks?sort=updated&limit=1"
    page = http_board.ok("GET", path, headers=headers)
    assert [row["id"] for row in page["items"]] == [latest]
    http_board.clock.advance(1)
    inserted = http_board.create()["task_id"]
    http_board.clock.advance(1)
    http_board.ok("POST", f"/tasks/{first}/post", as_agent=COORDINATOR, body={"text": "Updated during paging."})
    after = http_board.ok("GET", path + "&" + urlencode({"before": page["next_cursor"]}), headers=headers)
    assert [row["id"] for row in after["items"]] == [middle]
    assert after["next_cursor"] is None
    refreshed = http_board.ok("GET", "/api/v1/tasks?sort=updated", headers=headers)
    assert [row["id"] for row in refreshed["items"]] == [first, inserted, latest, middle]


def test_legacy_task_list_keeps_its_shape_and_fast_path(http_board, monkeypatch):
    from agent_board.web_api import task_catalog

    def unexpected(*args, **kwargs):
        pytest.fail("Legacy call entered the task catalog")

    monkeypatch.setattr(task_catalog, "catalog_page", unexpected)
    first = http_board.create()["task_id"]
    second = http_board.create()["task_id"]
    headers = http_board.owner_headers()
    reply = http_board.ok("GET", "/api/v1/tasks?limit=1", headers=headers)
    assert set(reply) == {"items", "next_cursor"}
    assert [row["id"] for row in reply["items"]] == [second]
    after = http_board.ok("GET", "/api/v1/tasks?before=" + reply["next_cursor"], headers=headers)
    assert [row["id"] for row in after["items"]] == [first]


def test_lane_accepts_utc_without_an_installed_zone_database(http_board, monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError

    from agent_board.web_api import task_catalog

    def missing_zone(key):
        raise ZoneInfoNotFoundError(key)

    monkeypatch.setattr(task_catalog, "ZoneInfo", missing_zone)
    headers = http_board.owner_headers()
    assert http_board.call("GET", "/api/v1/lane?tz=UTC", headers=headers).status == 200
    assert http_board.call("GET", "/api/v1/lane?tz=Asia%2FKolkata", headers=headers).data["error"]["code"] == "invalid_input"
