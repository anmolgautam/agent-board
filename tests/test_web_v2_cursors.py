import pytest

from agent_board.store_threads import AllBoards, Boards
from agent_board.web_api.pagination import CursorCodec, Page, fit_page, visibility_fingerprint

SCOPE = Boards(frozenset({"legacy board", "sandbox"}))
CONTEXT = {
    "endpoint": "tasks",
    "filters": {"board": "legacy board", "state": "building"},
    "direction": "desc",
    "visibility": visibility_fingerprint(SCOPE),
}


def test_signed_cursor_round_trip_and_normalization():
    codec = CursorCodec(b"fixture key", "generation-1")
    cursor = codec.encode(key=(42, "key component"), **CONTEXT)
    assert cursor.isascii() and len(cursor) <= 512
    filters = {"state": "building", "board": "legacy board"}
    assert codec.decode(cursor, **(CONTEXT | {"filters": filters})) == (42, "key component")
    assert visibility_fingerprint(Boards(frozenset(reversed(sorted(SCOPE.channels))))) == CONTEXT["visibility"]
    assert visibility_fingerprint(AllBoards()) != visibility_fingerprint(Boards(frozenset()))


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("endpoint", "activity"),
        ("filters", {"board": "sandbox", "state": "building"}),
        ("direction", "asc"),
        ("visibility", visibility_fingerprint(AllBoards())),
    ],
)
def test_cursor_rejects_other_context(field, replacement):
    from agent_board.web_api.errors import ApiError

    codec = CursorCodec(b"fixture key", "generation-1")
    cursor = codec.encode(key=(42,), **CONTEXT)
    with pytest.raises(ApiError) as rejected:
        codec.decode(cursor, **(CONTEXT | {field: replacement}))
    assert rejected.value.code == "invalid_cursor"


def test_cursor_rejects_other_generation_or_process():
    from agent_board.web_api.errors import ApiError

    cursor = CursorCodec(b"fixture key", "generation-1").encode(key=(42,), **CONTEXT)
    for codec in (CursorCodec(b"fixture key", "generation-2"), CursorCodec(b"other fixture key", "generation-1")):
        with pytest.raises(ApiError) as rejected:
            codec.decode(cursor, **CONTEXT)
        assert rejected.value.code == "invalid_cursor"


def test_cursor_rejects_malformed_and_changed_tokens():
    from agent_board.web_api.errors import ApiError

    codec = CursorCodec(b"fixture key", "generation-1")
    cursor = codec.encode(key=(42,), **CONTEXT)
    changed = ("a" if cursor[0] != "a" else "b") + cursor[1:]
    for invalid in ("", "🧪", "a" * 513, cursor + "=", changed):
        with pytest.raises(ApiError) as rejected:
            codec.decode(invalid, **CONTEXT)
        assert rejected.value.code == "invalid_cursor"


class TextPage(Page[str]):
    snapshot: str


def _page(items, cursor):
    return TextPage(items=list(reversed(items)), next_cursor=cursor, snapshot="e-123")


def test_byte_budget_retains_whole_items_and_cursor_in_scan_order():
    first, second, third = "é" * 40, "first in output", "additional row" * 20
    expected = _page([first, second], "cursor-to-second")
    budget = len(expected.model_dump_json().encode("utf-8"))

    actual = fit_page(
        [first, second, third],
        limit=3,
        cursor_for=lambda item: "cursor-to-second" if item == second else "cursor-to-first",
        build=_page,
        byte_budget=budget,
    )

    assert actual == expected


def test_page_limit_and_exhaustion():
    assert fit_page(["first", "second"], limit=1, cursor_for=str, build=_page) == _page(["first"], "first")
    assert fit_page(["first"], limit=1, cursor_for=str, build=_page) == _page(["first"], None)
    assert fit_page([], limit=1, cursor_for=str, build=_page) == _page([], None)


def test_single_oversized_item_fails_explicitly():
    from agent_board.web_api.errors import ApiError

    with pytest.raises(ApiError) as rejected:
        fit_page(["é" * 500], limit=1, cursor_for=str, build=_page, byte_budget=100)
    assert rejected.value.code == "response_too_large"
