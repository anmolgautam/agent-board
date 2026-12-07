"""Host detection stays explicit until a vendor is on the in-process allow-list."""

import dataclasses
from dataclasses import FrozenInstanceError
import hashlib

import pytest

from agent_board import store_identity
from agent_board.errors import BoardError, InvalidInput
from agent_board.window import KindMismatch, detect_window
from agent_board import window

_ID = "synthetic-window-1"
# sha256("agent-board/window\0" + kind + "\0" + id)[:32]
_CLAUDE_KEY = "b85e916b1373d38c588750df1107cac5"
_CODEX_KEY = "97cdc3d04c9897ca18725a8bc8e2e050"


def test_production_allow_list_is_empty():
    assert not window._ELIGIBLE


def test_claude_marker_makes_a_key_and_stays_ineligible():
    info = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID})

    assert info.kind == "claude"
    assert info.key == _CLAUDE_KEY
    assert info.eligible is False
    assert info.ambiguous is False
    assert _ID not in repr(info)


def test_codex_thread_is_both_marker_and_id():
    info = detect_window({"CODEX_THREAD_ID": _ID})

    assert (info.kind, info.key, info.eligible, info.ambiguous) == ("codex", _CODEX_KEY, False, False)


def test_cursor_marker_is_only_the_value_one_and_has_no_key():
    present = detect_window({"CURSOR_AGENT": "1"})
    other = detect_window({"CURSOR_AGENT": "0"})

    assert (present.kind, present.key, present.eligible, present.ambiguous) == ("cursor", None, False, False)
    assert (other.kind, other.key, other.eligible, other.ambiguous) == (None, None, False, False)


def test_missing_or_empty_id_keeps_the_kind_and_drops_the_key():
    missing = detect_window({"CLAUDECODE": "1"})
    empty = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": ""})

    assert (missing.kind, missing.key, missing.eligible) == ("claude", None, False)
    assert (empty.kind, empty.key, empty.eligible) == ("claude", None, False)
    assert detect_window({"CODEX_THREAD_ID": ""}).kind is None


def test_conflicting_requested_kind_is_kind_mismatch():
    with pytest.raises(KindMismatch) as raised:
        detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID}, "codex")

    assert raised.value.code == "kind_mismatch"


def test_invalid_requested_kind_is_invalid_input():
    with pytest.raises(InvalidInput):
        detect_window({"CLAUDECODE": "1"}, "owner")


def test_no_marker_supplies_no_kind():
    info = detect_window({})

    assert (info.kind, info.key, info.eligible, info.ambiguous) == (None, None, False, False)


def test_explicit_kind_without_a_marker_never_creates_a_key():
    info = detect_window({}, "opencode")

    assert (info.kind, info.key, info.eligible, info.ambiguous) == ("opencode", None, False, False)


def test_nested_markers_are_ambiguous_and_an_explicit_kind_still_has_no_key():
    nested = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID, "CODEX_THREAD_ID": _ID})
    chosen = detect_window(
        {"CLAUDECODE": "1", "CURSOR_AGENT": "1"}, "claude",
    )

    assert (nested.kind, nested.key, nested.eligible, nested.ambiguous) == (None, None, False, True)
    assert (chosen.kind, chosen.key, chosen.eligible, chosen.ambiguous) == ("claude", None, False, True)


def test_a_candidate_id_without_its_marker_is_not_a_window():
    info = detect_window({"CLAUDE_CODE_SESSION_ID": _ID, "CODEX_SANDBOX": "1", "CLAUDE_CODE_CHILD_SESSION": "1"})

    assert (info.kind, info.key, info.eligible, info.ambiguous) == (None, None, False, False)


def test_digest_is_domain_separated_from_the_raw_id():
    claude = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID})
    codex = detect_window({"CODEX_THREAD_ID": _ID})

    assert claude.key == _CLAUDE_KEY
    assert codex.key == _CODEX_KEY
    assert claude.key != codex.key
    assert claude.key != hashlib.sha256(_ID.encode()).hexdigest()[:32]


def test_parent_and_helper_with_one_candidate_share_a_key():
    parent = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID})
    helper = detect_window({
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SESSION_ID": _ID,
        "CLAUDE_CODE_CHILD_SESSION": "1",
    })

    assert parent.key == helper.key == _CLAUDE_KEY


def test_fake_environment_and_files_cannot_make_a_host_eligible(tmp_path):
    allow = tmp_path / "allow"
    allow.write_text("claude\n", encoding="utf-8")
    info = detect_window({
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SESSION_ID": _ID,
        "AGENT_BOARD_ALLOW": "claude",
        "BOARD_WINDOW_ALLOW": str(allow),
    })

    assert info.eligible is False
    assert info.key == _CLAUDE_KEY


def test_only_the_in_process_constant_can_mark_a_vendor_eligible(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude"}))
    claude = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID})
    codex = detect_window({"CODEX_THREAD_ID": _ID})
    cursor = detect_window({"CURSOR_AGENT": "1"})

    assert claude.eligible is True
    assert codex.eligible is False
    assert cursor.eligible is False


def test_window_info_is_frozen():
    info = detect_window({"CURSOR_AGENT": "1"})

    with pytest.raises(FrozenInstanceError):
        info.kind = "codex"  # type: ignore[misc]


# Added by builder-claude-1 on takeover (cases the J2-A brief lists that the first red file left implicit).


@pytest.mark.parametrize(
    ("env", "kind"),
    [
        ({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID}, "claude"),
        ({"CODEX_THREAD_ID": _ID}, "codex"),
    ],
)
def test_key_is_the_specified_digest_of_kind_and_id(env, kind):
    expected = hashlib.sha256(f"agent-board/window\0{kind}\0{_ID}".encode()).hexdigest()[:32]

    assert detect_window(env).key == expected


def test_an_empty_claude_marker_is_not_a_marker():
    info = detect_window({"CLAUDECODE": "", "CLAUDE_CODE_SESSION_ID": _ID})

    assert (info.kind, info.key, info.eligible, info.ambiguous) == (None, None, False, False)


def test_a_matching_requested_kind_keeps_the_key_and_eligibility(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"codex"}))

    info = detect_window({"CODEX_THREAD_ID": _ID}, "codex")

    assert (info.kind, info.key, info.eligible, info.ambiguous) == ("codex", _CODEX_KEY, True, False)


def test_a_requested_kind_outside_nested_markers_is_kind_mismatch():
    with pytest.raises(KindMismatch):
        detect_window({"CLAUDECODE": "1", "CODEX_THREAD_ID": _ID}, "cursor")


def test_nested_markers_stay_ineligible_even_when_both_vendors_are_listed(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude", "codex"}))

    nested = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID, "CODEX_THREAD_ID": _ID})
    chosen = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID, "CODEX_THREAD_ID": _ID}, "codex")

    assert (nested.key, nested.eligible, nested.ambiguous) == (None, False, True)
    assert (chosen.kind, chosen.key, chosen.eligible, chosen.ambiguous) == ("codex", None, False, True)


def test_a_listed_vendor_without_a_key_is_not_eligible(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"claude", "codex", "cursor"}))

    assert detect_window({"CURSOR_AGENT": "1"}).eligible is False
    assert detect_window({"CLAUDECODE": "1"}).eligible is False
    assert detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": ""}).eligible is False
    assert detect_window({}, "opencode").eligible is False


@pytest.mark.parametrize("requested", ["", "Claude", "claude ", "owner", "unknown"])
def test_requested_kinds_outside_the_board_kinds_are_invalid_input(requested):
    with pytest.raises(InvalidInput):
        detect_window({}, requested)


def test_the_window_kinds_match_the_board_kinds():
    assert tuple(window._KINDS) == tuple(store_identity._KINDS)


def test_detection_reads_only_the_supplied_mapping(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", _ID)
    monkeypatch.setenv("CODEX_THREAD_ID", _ID)
    monkeypatch.setenv("CURSOR_AGENT", "1")

    info = detect_window({})

    assert (info.kind, info.key, info.eligible, info.ambiguous) == (None, None, False, False)


def test_detection_does_not_change_the_supplied_mapping():
    env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID}
    before = dict(env)

    detect_window(env, "claude")

    assert env == before


def test_the_raw_id_never_appears_in_the_result_and_the_key_is_not_in_repr():
    info = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": _ID})

    assert _ID not in repr(info)
    assert _ID not in str(info)
    assert _CLAUDE_KEY not in repr(info)
    assert all(_ID not in str(value) for value in dataclasses.astuple(info))
    assert not hasattr(info, "__dict__")


def test_kind_mismatch_is_a_board_error_without_the_raw_id():
    with pytest.raises(KindMismatch) as raised:
        detect_window({"CODEX_THREAD_ID": _ID}, "claude")

    assert isinstance(raised.value, BoardError)
    assert KindMismatch.code == "kind_mismatch"
    assert _ID not in str(raised.value)
    assert _ID not in repr(raised.value.details)
    assert raised.value.details == {"detected": "codex", "requested": "claude"}


def test_the_production_constant_is_immutable():
    assert type(window._ELIGIBLE) is frozenset


@pytest.mark.parametrize("requested", [None, "claude"])
def test_an_id_that_is_not_utf8_counts_as_missing(requested):
    raw = "abc\udcff"

    info = detect_window({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": raw}, requested)

    assert (info.kind, info.key, info.eligible, info.ambiguous) == ("claude", None, False, False)
    assert raw not in repr(info)


def test_a_codex_thread_that_is_not_utf8_keeps_the_kind_without_a_key(monkeypatch):
    monkeypatch.setattr(window, "_ELIGIBLE", frozenset({"codex"}))

    info = detect_window({"CODEX_THREAD_ID": "abc\udcff"}, "codex")

    assert (info.kind, info.key, info.eligible, info.ambiguous) == ("codex", None, False, False)
