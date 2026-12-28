"""The one table that says what each wake method can do."""

import ast
from collections import Counter
from pathlib import Path
import re

import pytest

import agent_board
from agent_board import store_wake_recovery, wake_methods
from agent_board.agent_kinds import KINDS
from agent_board.wake_methods import UnknownWakeMethod, capabilities, is_wake_method, matching

_PACKAGE = Path(agent_board.__file__).resolve().parent
# These modules speak of one tool only: the table itself, the saved schema, the Codex chat pin at join, a
# Claude helper's copies, a Claude terminal's own command line and the owner page.
_OWN_METHOD = {
    "wake_methods.py", "store_schema.py", "store_identity.py", "store_pickup_read.py", "cli_claim.py", "cli_wait.py",
    "web_api/boards.py",
}


def test_each_method_answers_every_question() -> None:
    codex, claude = capabilities("codex_queue"), capabilities("claude_channel")
    assert (codex.kind, claude.kind) == ("codex", "claude")
    assert (codex.notice_while_open, claude.notice_while_open) == (True, False)
    assert (codex.combines_reminder, claude.combines_reminder) == (False, True)
    assert (codex.reminder_delays, claude.reminder_delays) == ((600.0, 1800.0), (120.0, 600.0, 1800.0))
    assert (codex.repeats_submitted, claude.repeats_submitted) == (False, True)
    assert (codex.sends_after_uncertain, claude.sends_after_uncertain) == (True, True)
    assert (codex.needs_connector, claude.needs_connector) == (False, True)
    assert (codex.stores_notice_id, claude.stores_notice_id) == (False, False)
    assert (codex.tells_coordinator, claude.tells_coordinator) == (True, False)
    assert (codex.needs_project, claude.needs_project) == (False, False)
    assert (codex.own_lane, claude.own_lane) == (False, False)


@pytest.mark.parametrize("name", ["", "parent", "none", "CODEX_QUEUE", "codex_queue ", "telegram", None])
def test_an_unknown_method_is_an_error_and_never_a_default(name: str | None) -> None:
    assert not is_wake_method(name)
    with pytest.raises(UnknownWakeMethod):
        capabilities(name)
    with pytest.raises(UnknownWakeMethod):
        store_wake_recovery.delays(name)  # type: ignore[arg-type]


def test_every_method_belongs_to_one_board_kind() -> None:
    kinds = [method.kind for method in wake_methods.METHODS]
    assert len(set(kinds)) == len(kinds) and set(kinds) <= set(KINDS)


def test_sql_conditions_name_exactly_the_methods_that_answer_yes() -> None:
    assert matching(lambda method: method.tells_coordinator and method.name != "opencode_session") == "='codex_queue'"
    assert matching(lambda method: method.kind in ("codex", "claude")) == " IN ('codex_queue','claude_channel')"
    with pytest.raises(UnknownWakeMethod):
        matching(lambda _: False)


def test_no_other_module_compares_a_method_name() -> None:
    names = {method.name for method in wake_methods.METHODS}
    found: Counter[tuple[str, str]] = Counter()
    for path in sorted(_PACKAGE.rglob("*.py")):
        module = str(path.relative_to(_PACKAGE))
        if module in _OWN_METHOD:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Compare):
                parts = [part.value for part in ast.walk(node) if isinstance(part, ast.Constant)]
                found.update((module, part) for part in parts if part in names)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(
                    r"method\s*(=|<>|!=|IN)", node.value) and any(name in node.value for name in names):
                found[module, node.value[:40]] += 1
    # The enable request has a field of the same name. These compare that field, not a method.
    assert found == {("api_wake.py", "claude_channel"): 1, ("cli_pickup.py", "claude_channel"): 2}
