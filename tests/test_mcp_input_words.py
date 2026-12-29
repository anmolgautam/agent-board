"""A refused tool input names its fields, so that the next call can be right."""

import json
import re

import pytest

from agent_board.errors import InvalidInput, TooLarge, why_line
from agent_board.mcp_context import CodexToolCall, ToolContext
from agent_board.mcp_tools import call_tool, tool_descriptors
from agent_board.store_identity import window
from test_mcp_tools import Fake

AGENT = "codex-builder"
HANDLE = "123456789abc"
RESUME = {"mode": "resume", "kind": "codex", "name": AGENT, "handle": HANDLE}
RESUME_TAKES = 'mode "resume" takes kind, name and handle; op_key is optional.'
MODES = ('mode "new" takes kind, role and channel; team and op_key are optional. '
         'mode "helper" takes kind, as, role and channel; op_key is optional. ' + RESUME_TAKES)
VALID = {
    "board_join": RESUME,
    "board_status": {"as": AGENT},
    "board_inbox": {"as": AGENT, "limit": 5, "after": "e-1"},
    "board_pending": {"as": AGENT, "limit": 5, "after": "e-1"},
    "board_wake_enable": {"as": AGENT},
    "board_wake_confirm": {"as": AGENT, "nonce": "word"},
    "board_wake_show": {"as": AGENT},
    "board_wake_disable": {"as": AGENT},
    "board_pickup": {"as": AGENT, "event": "e-1", "commit": "a" * 40},
    "board_answer": {"as": AGENT, "question": "Q-1", "text": "Yes", "cause": "e-1"},
    "board_ack": {"as": AGENT, "ids": ["e-1"]},
    "board_read": {"as": AGENT, "target": "T1", "limit": 5, "before": "e-1"},
    "board_handoff": {"as": AGENT, "task": "T1"},
    "board_tasks": {"as": AGENT, "channel": "demo", "all": False, "unrouted": True, "before": "T1", "next": False},
    "board_post": {"as": AGENT, "task": "T1", "text": "Hi", "cause": "e-1", "op_key": "write-key1"},
    "board_ask": {"as": AGENT, "task": "T1", "target": "helper", "text": "Hi", "cause": "e-1", "op_key": "write-key1"},
    "board_review": {"as": AGENT, "task": "T1", "cause": "e-1", "commit": "a" * 40, "result": "pass", "text": "Hi"},
}
SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in tool_descriptors()}
SECRET = "s3cret-VALUE"
CODEX = CodexToolCall("01234567-89ab-7def-8123-456789abcdef")


@pytest.fixture
def context():
    made = ToolContext(Fake(), "/project", "/project", "/project/.git", "codex")
    call(made, "board_join", {"mode": "new", "kind": "codex", "role": "builder", "channel": "demo"})
    made.client.calls.clear()
    return made


def call(context, tool, args):
    return json.loads(call_tool(context, tool, args, codex_call=CODEX)["content"][0]["text"])


def _refuses(*_args, **_fields):
    raise InvalidInput()


def refused(context, tool, args, error="invalid_input"):
    reply = call(context, tool, args)
    assert (reply["ok"], reply["error"], reply["reason"]) == (False, error, None), reply
    assert context.client.calls == []
    return reply["fix"]


@pytest.mark.parametrize(("args", "words"), [
    ({"mode": "resume", "kind": "codex", "as": AGENT, "role": "builder", "channel": "demo"},
     f"{RESUME_TAKES} Add name and handle. Leave out as, role and channel."),
    ({"mode": "resume", "name": AGENT, "handle": HANDLE}, f"{RESUME_TAKES} Add kind."),
    ({**RESUME, "role": "builder", "channel": "demo"}, f"{RESUME_TAKES} Leave out role and channel."),
    ({"mode": "resume"}, f"{RESUME_TAKES} Add kind, name and handle."),
    ({**RESUME, "op_key": ""},
     f"{RESUME_TAKES} Correct op_key: 8 to 48 letters, digits, dots, underscores or hyphens."),
    ({**RESUME, "name": f"{AGENT}@{HANDLE}"},
     f"{RESUME_TAKES} Correct name: the agent name alone, without @ and the handle."),
    ({**RESUME, "name": "-"}, f"{RESUME_TAKES} Correct name: the agent name alone, without @ and the handle."),
    ({"kind": "codex", "name": AGENT, "handle": HANDLE}, f"{MODES} Add mode."),
    ({**RESUME, "mode": "again"}, f"{MODES} Correct mode: new, helper or resume."),
    ({"mode": "new", "kind": "codex", "role": "builder", "name": AGENT},
     'mode "new" takes kind, role and channel; team and op_key are optional. Add channel. Leave out name.'),
], ids=["as, role and channel", "no kind", "role and channel", "mode alone", "empty key", "selector as name",
        "hyphen as name", "no mode", "unknown mode", "new with a name"])
def test_a_refused_join_says_what_its_mode_takes(context, args, words):
    assert refused(context, "board_join", args) == words


def test_a_resume_needs_no_operation_key(context):
    assert call(context, "board_join", RESUME)["ok"]


@pytest.mark.parametrize("name", [
    "a", "A", "Codex-Builder", "a-b", "a--b", "9", "a" * 32, "a" * 33, "-", "a-", "-a", "", "a_b", "a b", "a@b", "é", "ſ", "K", "a\n",
])
@pytest.mark.parametrize("field", ["name", "handle"])
def test_the_published_form_is_what_the_board_accepts(field, name):
    def accepts():
        try:
            window(f"{name}@{HANDLE}" if field == "name" else f"{AGENT}@{name}")
        except InvalidInput:
            return False
        return True

    assert (re.fullmatch(SCHEMAS["board_join"]["properties"][field]["pattern"], name) is not None) is accepts()


def test_the_join_description_alone_is_enough_for_a_first_call():
    (join,) = [tool for tool in tool_descriptors() if tool["name"] == "board_join"]
    assert MODES in join["description"]
    assert "Send no other field" in join["description"]


@pytest.mark.parametrize(("tool", "change", "words"), [
    ("board_handoff", {"task": None, "claim_id": "c-1"},
     "board_handoff takes as and task. Leave out claim_id. Correct task: a task ID such as T12."),
    ("board_inbox", {"limit": 51}, "board_inbox takes as; limit and after are optional. Correct limit: a whole number from 1 to 50."),
    ("board_tasks", {"next": "no", "before": "e-1"},
     "board_tasks with unrouted takes as and channel; before is optional. "
     "Correct before: a task ID such as T12; next: true or false."),
    ("board_ack", {"ids": ["e-1", "T2"]}, "board_ack takes as and ids. Correct ids: a list of event IDs such as e-12."),
    ("board_answer", {"question": f"Q-{2**63}"},
     "board_answer takes as, question and text; cause is optional. Correct question: a question ID such as Q-3."),
    ("board_wake_confirm", {"nonce": "a\nb"}, "board_wake_confirm takes as and nonce. The board did not accept a value. Check nonce."),
    ("board_post", {SECRET: 1, "x" * 40: 1, "note": 1},
     "board_post takes as, task and text; cause and op_key are optional. Leave out note and unknown fields."),
    ("board_post", {SECRET: 1}, "board_post takes as, task and text; cause and op_key are optional. Leave out an unknown field."),
])
def test_other_tools_name_the_fields_too(context, tool, change, words):
    assert refused(context, tool, {**VALID[tool], **change}) == words


@pytest.mark.parametrize(("tool", "args", "words"), [
    ("board_read", {"target": "e-1", "limit": 5, "before": "e-1"}, "board_read of an event takes as and target. Leave out limit and before."),
    ("board_tasks", {"unrouted": True, "all": True},
     "board_tasks with unrouted takes as and channel; before is optional. Add channel. Leave out all."),
    ("board_tasks", {"before": "T1", "all": False},
     "board_tasks without next or unrouted takes as; channel and all are optional. Leave out before."),
    ("board_tasks", {"next": True, "all": True}, "board_tasks with next takes as; channel is optional. Leave out all."),
])
def test_fields_that_depend_on_each_other_are_explained(context, tool, args, words):
    # The board itself refuses these filters for tasks.
    context.client.request = _refuses
    assert call(context, tool, {"as": AGENT, **args})["fix"] == words


def test_the_fixed_line_about_one_value_stays_when_the_fields_are_right(context):
    short = {**VALID["board_review"], "commit": "a" * 7}
    assert refused(context, "board_review", short) == why_line("invalid_input", "commit_full_id_required")
    del short["text"]
    assert refused(context, "board_review", short) == (
        "board_review takes as, task, cause, commit, result and text. Add text. "
        "Correct commit: the full commit ID from git rev-parse HEAD.")


@pytest.mark.parametrize("tool", VALID)
def test_no_refused_input_comes_back_without_words(context, tool):
    valid, schema = VALID[tool], SCHEMAS[tool]
    assert call(context, tool, valid).get("error") not in ("invalid_input", "too_large")
    calls = [(field, {key: value for key, value in valid.items() if key != field}) for field in schema["required"]]
    calls.append(("extra", {**valid, "extra": SECRET}))
    for field in valid:
        calls += [(field, {**valid, field: bad}) for bad in (None, "", 7.5, True, [SECRET], {SECRET: 1}, "\ud800", f"{SECRET}\n")]
    said = 0
    for field, args in calls:
        reply = call(context, tool, args)
        assert reply["ok"] or reply["fix"] or reply["error"] not in ("invalid_input", "too_large"), (field, reply)
        assert reply["ok"] or reply["error"] != "internal", (field, reply)
        if reply.get("error") == "invalid_input":
            said += 1
            assert "s3cret" not in reply["fix"]
            assert field in reply["fix"].partition(". ")[2] or reply["fix"].startswith("invalid_input: "), (field, reply)
    assert said >= len(schema["required"]) + 1


@pytest.mark.parametrize("tool", [tool for tool in VALID if not tool.startswith("board_wake_")])
def test_a_value_that_only_the_board_refuses_names_the_fields_to_check(context, tool):
    context.client.request = _refuses
    context.client.load = lambda name, handle: context.bindings[name].session
    reply = call(context, tool, VALID[tool])
    assert reply["error"] == "invalid_input" and "The board did not accept a value. Check " in reply["fix"]


@pytest.mark.parametrize(("tool", "change", "words"), [
    ("board_ack", {"ids": ["e-1"] * 51}, "Send at most 50 event IDs in one call."),
    ("board_answer", {"text": "a" * 100_000}, "Shorten text."),
])
def test_an_input_that_is_too_long_says_what_to_shorten(context, tool, change, words):
    assert refused(context, tool, {**VALID[tool], **change}, "too_large") == words


def test_a_text_that_the_board_finds_too_long_says_so(context):
    def refuses(*_args, **_fields):
        raise TooLarge()

    context.client.request = refuses
    assert call(context, "board_post", VALID["board_post"])["fix"] == "Shorten text."


def test_a_tool_that_does_not_exist_is_named_as_that(context):
    assert refused(context, "board_nothing", {}) == "This server has no such tool. Use a name from its tool list."


def test_the_tool_list_and_the_longest_refusal_stay_short(context):
    # A host may cut a description after 2,048 characters.
    assert max(len(tool["description"]) for tool in tool_descriptors()) < 1500
    assert len(json.dumps(tool_descriptors())) < 20_000
    args = {field: [] for field in (*SCHEMAS["board_join"]["properties"], *(f"field_{'a' * n}" for n in range(1, 17)), *map(str, range(500)))}
    words = refused(context, "board_join", args)
    assert words.count("field_") == 4 and "and unknown fields." in words and len(words) < 1000
