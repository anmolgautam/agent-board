from dataclasses import replace
import hashlib
import sqlite3

import pytest

from agent_board.errors import BoardError
from agent_board.store import Store


@pytest.fixture
def identities(tmp_path):
    store = Store(tmp_path / "board.db")
    try:
        yield store
    finally:
        store.close()


@pytest.mark.parametrize("name,code", [
    ("owner", "not_allowed"), ("OwNeR", "not_allowed"), ("OWNER", "not_allowed"),
    ("", "invalid_input"), ("-a", "invalid_input"), ("a-", "invalid_input"),
    ("a_b", "invalid_input"), ("a/b", "invalid_input"), ("K", "invalid_input"),
    ("x" * 33, "invalid_input"),
])
def test_invalid_join_names(identities, name, code):
    with pytest.raises(BoardError) as refusal:
        identities.join(name, "codex")
    assert refusal.value.code == code


def test_canonical_uniqueness_and_boundaries(identities):
    for name in ("A", "A" * 32, "T-2"):
        assert identities.join(name, "codex").name == name.lower()
        with pytest.raises(BoardError) as refusal:
            identities.join(name.swapcase(), "claude")
        assert refusal.value.code == "name_taken"


def test_allocates_per_kind_skipping_taken_names(identities):
    identities.join("codex-1", "claude")
    assert identities.join(None, "codex").name == "codex-2"
    assert identities.join(None, "codex").name == "codex-3"
    assert identities.join(None, "claude").name == "claude-1"


def test_resume_replaces_only_live_session(identities, tmp_path):
    old = identities.join("Alice", "codex", channels=["one"])
    new = identities.resume(old, "codex")
    assert new.handle != old.handle and new.secret != old.secret
    who = identities.authenticate(new)
    assert (who.name, who.handle, who.channels) == ("alice", new.handle, ("one",))
    for attempt in (lambda: identities.authenticate(old), lambda: identities.resume(old, "codex")):
        with pytest.raises(BoardError) as refusal:
            attempt()
        assert refusal.value.code == "session_replaced"
    with sqlite3.connect(tmp_path / "board.db") as db:
        assert db.execute("SELECT end_reason FROM sessions WHERE handle=?", (old.handle,)).fetchone() == ("replaced",)
        digest, = db.execute("SELECT secret_hash FROM sessions WHERE handle=?", (new.handle,)).fetchone()
    assert len(bytes.fromhex(new.secret)) == 32
    assert digest == hashlib.sha256(bytes.fromhex(new.secret)).hexdigest()


def test_wrong_resume_proof_leaves_current_session_live(identities):
    original = identities.join("alice", "codex")
    for bad in (replace(original, handle="000000000000"), replace(original, secret="00" * 32)):
        with pytest.raises(BoardError):
            identities.resume(bad, "codex")
    assert identities.authenticate(original).handle == original.handle


def test_helper_parent_requires_live_session(identities):
    parent = identities.join("parent", "claude")
    child = identities.join("kid", "codex", parent=parent)
    assert identities.authenticate(child).joined_by == "parent"
    identities.resume(parent, "claude")
    with pytest.raises(BoardError) as refusal:
        identities.join("second", "codex", parent=parent)
    assert refusal.value.code == "session_replaced"


@pytest.mark.parametrize("name", ["UPPER", "valid\0tail"])
def test_database_enforces_canonical_spelling(identities, tmp_path, name):
    with sqlite3.connect(tmp_path / "board.db") as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO agents(name,kind,channels) VALUES (?, 'codex', '[]')", (name,))
