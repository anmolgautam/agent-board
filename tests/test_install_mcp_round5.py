import copy
import json

import pytest

from agent_board.install_mcp import configure, remove


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return home, tmp_path / "state" / "mcp-entries.json"


def _add(env, apps=("claude",), **kw):
    home, record = env
    return configure(apps, home=home, record=record, **kw)


def _rm(env, **kw):
    home, record = env
    return remove(home=home, record=record, **kw)


def _nested(depth):
    return "[" * depth + "]" * depth


def _depth_json_accepts_but_deepcopy_rejects():
    for depth in (900, 700, 500, 300):
        text = '{"x":' + _nested(depth) + "}"
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        try:
            copy.deepcopy(data)
        except RecursionError:
            return depth
    return None


def test_non_utf8_record_fails_closed_for_add_and_remove(env):
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    record.write_bytes(b"\xff\xfe")
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_bytes() == b"\xff\xfe"


def test_deeply_nested_config_is_skipped_not_crashed(env):
    depth = _depth_json_accepts_but_deepcopy_rejects()
    if depth is None:
        pytest.skip("no nesting depth separates json from deepcopy on this interpreter")
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"x":' + _nested(depth) + "}")
    before = config.read_bytes()
    assert _add(env)[0].action == "skipped"
    assert config.read_bytes() == before
    assert not record.exists()


def test_deeply_nested_record_fails_closed(env):
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    text = '{"entries": ' + _nested(100_000) + "}"
    record.write_text(text)
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_text() == text


def _depth_loads_but_indented_dumps_fails():
    for depth in (1200, 1100, 1000, 1300, 1400, 900, 800):
        try:
            data = json.loads(_nested(depth))
        except (ValueError, RecursionError):
            continue
        try:
            json.dumps(data, indent=2)
        except RecursionError:
            return depth
    return None


@pytest.mark.parametrize("state", ["pending", "installed"])
def test_record_too_deep_to_rewrite_fails_closed(env, state):
    depth = _depth_loads_but_indented_dumps_fails()
    if depth is None:
        pytest.skip("no nesting depth separates json loading from indented dumping here")
    home, record = env
    config = home / ".claude.json"
    config.write_text('{"keep": 1}')
    record.parent.mkdir(parents=True)
    owned = config if state == "pending" else home / ".other.json"
    row = (
        '{"app": "claude", "path": ' + json.dumps(str(owned)) + ', "state": "' + state
        + '", "new_sha": "none", "old_sha": "x", "junk": ' + _nested(depth) + "}"
    )
    text = '{"version": 1, "entries": [' + row + "]}"
    record.write_text(text)
    assert _add(env)[0].action == "skipped"
    assert _rm(env)[0].action == "kept"
    assert config.read_text() == '{"keep": 1}'
    assert record.read_text() == text
