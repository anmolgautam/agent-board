"""Reserve new lookalike names without changing legacy agent identities."""

from contextlib import closing

import pytest

from agent_board.errors import NotAllowed, SessionReplaced
from agent_board.store import Store


@pytest.mark.parametrize("name", ["system", "SyStEm", "owner-relay", "Owner2", "ownership"])
@pytest.mark.parametrize("is_helper", [False, True], ids=["direct", "helper"])
def test_rejects_new_reserved_name(tmp_path, name, is_helper):
    with closing(Store(tmp_path / "board.db")) as store:
        parent = store.join("parent", "claude") if is_helper else None
        with pytest.raises(NotAllowed):
            store.join(name, "codex", parent=parent)
        assert store._db.execute("SELECT 1 FROM agents WHERE name=?", (name.lower(),)).fetchone() is None


@pytest.mark.parametrize("name", ["system", "owner-relay", "owner2"])
def test_legacy_reserved_agent_can_authenticate_resume_and_post(tmp_path, name):
    path = tmp_path / "board.db"
    with closing(Store(path)) as store:
        chief = store.join("chief", "claude")
        store.coordinator_take(chief.name, "general")
        task = store.create_task(chief.name, "general", "Existing history", team="claude").task_id
        with store._write():
            # Model an identity written before the registration restriction.
            store._db.execute(
                "INSERT INTO agents(name,kind,channels) VALUES (?, 'claude', '[\"general\"]')", (name,),
            )
            store._db.execute("INSERT INTO team_members(channel,agent,team) VALUES ('general',?,'claude')", (name,))
            original = store._issue(name)
        earlier = store.post(name, task, "Posted before upgrade")

    with closing(Store(path)) as store:
        assert store.authenticate(original).name == name
        resumed = store.resume(original, "claude")
        assert store.authenticate(resumed).name == name
        with pytest.raises(SessionReplaced):
            store.authenticate(original)
        later = store.post(resumed.name, task, "Posted after resuming")
        observed = {event.id: event.author for event in store.read_thread(resumed.name, task)}
        assert observed[earlier.id] == observed[later.id] == name


def test_ordinary_names_and_generated_helpers_still_join(tmp_path):
    with closing(Store(tmp_path / "board.db")) as store:
        parent = store.join("co-owner", "claude")
        ordinary = store.join("systems", "codex", parent=parent)
        generated = store.join(None, "codex", parent=parent)

        assert store.authenticate(ordinary).name == "systems"
        helper = store.authenticate(generated)
        assert helper.name == "codex-1"
        assert helper.joined_by == parent.name
