"""The OpenCode adapter: what it asks before a send, the one send, and how each answer is read."""

import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from agent_board import wake_opencode
from agent_board.wake_opencode import HostUnavailable, OpenCode
import opencode_standin as standin

CHAT, OTHER = "ses_d43572d12ffeR0rLZvmgZJPqtd", "ses_otherchat00000Bcd34"
NOTICE = "msg_" + "0a" * 16
TEXT = "[Agent Board] 2 items waiting."
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the guard exists on macOS only")


@pytest.fixture
def program(tmp_path: Path) -> Path:
    return standin.install(tmp_path / "host", chats={CHAT: standin.chat(tmp_path), OTHER: standin.chat(tmp_path)})


@pytest.fixture
def host(program: Path, tmp_path: Path) -> OpenCode:
    path_file = tmp_path / "opencode-path"
    path_file.write_text(f"{program}\n")
    path_file.chmod(0o600)
    (tmp_path / "state").mkdir()
    return OpenCode(path_file, tmp_path / "state")


def _raw(program: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(program), *arguments], capture_output=True, text=True, check=False)


def _body(notice: str = NOTICE) -> str:
    return json.dumps({"id": notice, "text": TEXT, "description": "Agent Board", "delivery": "queue"})


def _direct(program: Path, notice: str = NOTICE, chat: str = CHAT) -> None:
    """Send past the board, as only a test may."""
    assert _raw(program, "api", "session.synthetic", "--param", f"sessionID={chat}", "--data", _body(notice)).returncode == 0


# The stand-in itself. A test that relies on it is worth nothing if it is kinder than the real command.

def test_the_stand_in_starts_a_stopped_chat_when_an_id_is_repeated(program: Path) -> None:
    standin.start_turn(program, CHAT)
    _direct(program)
    standin.press_stop(program, CHAT)
    assert standin.inside(program, CHAT)["turns"] == 0
    _direct(program)
    assert standin.inside(program, CHAT)["turns"] == 1


def test_the_stand_in_starts_a_reverted_chat_when_an_id_is_repeated(program: Path) -> None:
    _direct(program)
    _direct(program)
    assert standin.inside(program, CHAT)["turns"] == 1
    standin.revert(program, CHAT, commit=True)
    _direct(program)
    assert (standin.inside(program, CHAT)["turns"], standin.inside(program, CHAT)["repeats"]) == (2, 2)


def test_the_stand_in_hides_a_stop_when_a_delivered_id_is_repeated(program: Path) -> None:
    standin.update(program, long_turns=True)
    _direct(program)
    standin.press_stop(program, CHAT)
    _direct(program)
    shown = json.loads(_raw(program, "api", "session.get", "--param", f"sessionID={CHAT}").stdout)["data"]
    assert (shown["outcome"], standin.inside(program, CHAT)["turns"]) == ("succeeded", 1)


@pytest.mark.parametrize("extra", [["--server", "http://127.0.0.1:1"], ["--timeout", "2"], ["--param", "limit=1"], ["--quiet"]], ids=str)
def test_the_stand_in_refuses_what_the_real_command_does_not_have(program: Path, extra: list[str]) -> None:
    assert _raw(program, "api", "session.get", "--param", f"sessionID={CHAT}", *extra).returncode == 2


# The exact commands.

def test_every_command_is_one_of_the_listed_ones(host: OpenCode, program: Path) -> None:
    host.look(CHAT)
    host.look(CHAT, NOTICE)
    host.send(CHAT, NOTICE, TEXT)
    host.look(CHAT, NOTICE)
    service = [["service", "status"], ["api", "get", "/api/info"]]
    chat = ["api", "session.get", "--param", f"sessionID={CHAT}"]
    queued = ["api", "session.inbox.list", "--param", f"sessionID={CHAT}"]
    delivered = ["api", "session.message.get", "--param", f"sessionID={CHAT}", "--param", f"messageID={NOTICE}"]
    send = ["api", "session.synthetic", "--param", f"sessionID={CHAT}", "--data", _body().replace(", ", ",").replace(": ", ":")]
    # The text keeps its own spaces, so compare the body as JSON and the rest exactly.
    ran = [call["arguments"] for call in standin.calls(program)]
    sent = ran[9]
    assert json.loads(sent[-1]) == json.loads(_body()) and sent[:-1] == send[:-1]
    assert ran == [["--version"], *service, chat, *service, chat, queued, delivered, sent, *service, chat, queued, delivered]
    assert wake_opencode.guarded(program) == [
        "/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny process-fork)(deny signal)", str(program)]


# What the look finds.

def test_a_chat_without_a_title_can_be_read(host: OpenCode, program: Path, tmp_path: Path) -> None:
    fresh = standin.chat(tmp_path)
    del fresh["title"]
    standin.write(program, chats={CHAT: fresh})
    assert host.look(CHAT).title == ""


@pytest.mark.parametrize("shows_busy", [False, True], ids=["as 2.1.4 answers", "with time.busy"])
def test_stop_revert_and_a_turn_after_the_stop_are_seen(host: OpenCode, program: Path, shows_busy: bool) -> None:
    standin.update(program, shows_busy=shows_busy)

    def seen() -> tuple[bool, bool, bool | None]:
        look = host.look(CHAT)
        return look.was_interrupted, look.has_open_revert, look.runs_again

    # Without a Stop nobody needs to know, so it is not asked.
    assert seen() == (False, False, None)
    standin.start_turn(program, CHAT)
    assert seen() == (False, False, None)
    standin.press_stop(program, CHAT)
    assert seen() == (True, False, False)
    # The old outcome stays while the person's next turn runs.
    standin.start_turn(program, CHAT)
    assert seen() == (True, False, True)
    standin.end_turn(program, CHAT)
    assert seen() == (False, False, None)
    standin.revert(program, CHAT, commit=False)
    assert seen() == (False, True, None)


@pytest.mark.parametrize("answer", ["{", "[]", '{"data":[]}', '{"data":{"' + "x" * 70_000 + '":1}}', None],
                         ids=["broken", "a list", "no table", "too long", "refused"])
def test_an_unclear_list_of_running_chats_says_nothing(host: OpenCode, program: Path, answer: str | None) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.update(program, active=answer, active_exit=int(answer is None))
    look = host.look(CHAT)
    assert (look.was_interrupted, look.runs_again) == (True, None)


def test_a_slow_list_of_running_chats_does_not_spoil_the_look(host: OpenCode, program: Path) -> None:
    _direct(program)
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.update(program, slow_active=30)
    look = host.look(CHAT, NOTICE, seconds=30)
    assert (look.was_interrupted, look.notice, look.runs_again) == (True, "delivered", None)


@pytest.mark.parametrize("operation", standin._LISTS)
def test_a_turn_after_a_stop_that_waits_for_the_person_is_seen(host: OpenCode, program: Path, operation: str) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.start_turn(program, CHAT)
    look = host.look(CHAT)
    assert (look.runs_again, look.asks_person) == (True, False)
    standin.ask_person(program, CHAT, operation)
    look = host.look(CHAT)
    assert (look.runs_again, look.asks_person) == (True, True)
    assert "SECRET" not in repr(look)
    standin.ask_person(program, CHAT, None)
    assert not host.look(CHAT).asks_person


def test_a_failed_question_for_a_permission_does_not_spoil_the_look(host: OpenCode, program: Path) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.start_turn(program, CHAT)
    standin.ask_person(program, CHAT, "session.form.list")
    standin.update(program, refuses="session.permission.list")
    # The other list still counts.
    assert host.look(CHAT).asks_person
    standin.update(program, refuses="session.form.list")
    look = host.look(CHAT)
    assert (look.was_interrupted, look.runs_again, look.asks_person) == (True, True, False)


@pytest.mark.parametrize("answer", ["{", "[]", "{}", '{"data":{"a":1}}', '{"data":[]}', '{"data":"yes"}', '{"data":["' + "x" * 70_000 + '"]}'],
                         ids=["broken", "a list", "no data", "a table", "none", "a word", "too long"])
def test_an_unexpected_answer_about_permissions_changes_nothing(host: OpenCode, program: Path, answer: str) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.start_turn(program, CHAT)
    standin.update(program, asks_answer=answer)
    look = host.look(CHAT)
    assert (look.was_interrupted, look.runs_again, look.asks_person) == (True, True, False)


def test_an_opencode_without_the_two_lists_behaves_as_before(host: OpenCode, program: Path) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.start_turn(program, CHAT)
    standin.ask_person(program, CHAT, "session.form.list")
    standin.update(program, unknown=list(standin._LISTS))
    look = host.look(CHAT)
    assert (look.was_interrupted, look.runs_again, look.asks_person) == (True, True, False)


def test_a_slow_answer_about_permissions_does_not_spoil_the_look(host: OpenCode, program: Path) -> None:
    standin.start_turn(program, CHAT)
    standin.press_stop(program, CHAT)
    standin.start_turn(program, CHAT)
    standin.update(program, slow_asks=30)
    look = host.look(CHAT, seconds=30)
    assert (look.was_interrupted, look.runs_again, look.asks_person) == (True, True, False)


def test_a_chat_at_rest_is_not_asked_whether_it_waits(host: OpenCode, program: Path) -> None:
    standin.start_turn(program, CHAT)
    host.look(CHAT)
    standin.press_stop(program, CHAT)
    host.look(CHAT)
    assert not [call for call in standin.calls(program) if set(standin._LISTS) & set(call["arguments"])]


def test_another_running_chat_is_not_this_one(host: OpenCode, program: Path, tmp_path: Path) -> None:
    other = "ses_" + "0b" * 13
    standin.write(program, chats={CHAT: standin.chat(tmp_path, outcome="interrupted"), other: standin.chat(tmp_path)})
    standin.start_turn(program, other)
    assert host.look(CHAT).runs_again is False


def test_only_a_stopped_chat_costs_one_more_command(host: OpenCode, program: Path) -> None:
    host.look(CHAT)
    before = len(standin.calls(program))
    host.look(CHAT)
    normal = len(standin.calls(program)) - before
    standin.press_stop(program, CHAT)
    host.look(CHAT)
    assert (normal, len(standin.calls(program)) - before - normal) == (3, 4)
    assert standin.calls(program)[-1]["arguments"] == ["api", "session.active"]


def test_an_earlier_notice_is_queued_delivered_or_missing(host: OpenCode, program: Path) -> None:
    assert host.look(CHAT).notice is None
    assert host.look(CHAT, NOTICE).notice == "missing"
    standin.start_turn(program, CHAT)
    _direct(program)
    assert host.look(CHAT, NOTICE).notice == "queued"
    standin.end_turn(program, CHAT)
    assert host.look(CHAT, NOTICE).notice == "delivered"
    assert host.look(CHAT, "msg_" + "0b" * 16).notice == "missing"
    standin.revert(program, CHAT, commit=True)
    assert host.look(CHAT, NOTICE).notice == "missing"


# The one send.

@pytest.mark.parametrize("prepare", [None, standin.start_turn], ids=["idle", "busy"])
def test_an_accepted_notice(host: OpenCode, program: Path, prepare: object) -> None:
    if prepare is not None:
        standin.start_turn(program, CHAT)
    host.look(CHAT)
    assert host.send(CHAT, NOTICE, TEXT) == "accepted"
    kept = standin.inside(program, CHAT)
    where = kept["messages"] if prepare is None else kept["inbox"]
    assert where == [{"id": NOTICE, "text": TEXT, "description": "Agent Board"}]


@pytest.mark.parametrize("case", ["gone", "conflict", "invalid"])
def test_a_known_refusal_is_certain(host: OpenCode, program: Path, tmp_path: Path, case: str) -> None:
    host.look(CHAT)
    if case == "gone":
        standin.write(program, chats={})
    elif case == "conflict":
        _direct(program, chat=OTHER)
    notice = "other" if case == "invalid" else NOTICE
    assert host.send(CHAT, notice, TEXT) == "refused"


@pytest.mark.parametrize("state", [
    {"lost_answer": ""}, {"lost_answer": "{"}, {"lost_answer": "[]"}, {"lost_answer": '{"data":{"id":"msg_x","sessionID":"ses_x"}}'},
    {"lost_answer": "x" * 70_000}, {"lost_answer": '{"_tag":"UnauthorizedError"}', "exit": 1}, {"lost_answer": '{"_tag":"Other"}', "exit": 1},
    {"lost_answer": "killed", "exit": 1}, {"after_send": 30},
], ids=lambda state: str(state)[:50])
def test_any_other_answer_leaves_the_send_unknown(host: OpenCode, program: Path, state: dict[str, object]) -> None:
    host.look(CHAT)
    standin.update(program, **state)
    assert host.send(CHAT, NOTICE, TEXT) == "unknown"
    # It arrived all the same, and that is why it may not be repeated.
    assert standin.inside(program, CHAT)["turns"] == 1


@pytest.mark.parametrize("service", ["stopped", "hanging"])
def test_a_service_that_goes_away_before_the_send_is_not_touched(host: OpenCode, program: Path, service: str) -> None:
    other = subprocess.Popen(["/bin/sleep", "60"])
    try:
        host.look(CHAT)
        standin.update(program, service_at={"session.synthetic": service}, pid=other.pid)
        started = time.monotonic()
        assert host.send(CHAT, NOTICE, TEXT) == "unknown"
        assert time.monotonic() - started < 5
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()
    assert not any((program.parent / name).exists() for name in ("started", "killed"))
    assert standin.inside(program, CHAT)["turns"] == 0


def test_a_slow_look_ends_with_its_time_and_says_so_apart_from_a_stop(host: OpenCode, program: Path) -> None:
    host.look(CHAT)
    standin.update(program, slow=0.7)
    with pytest.raises(HostUnavailable) as error:
        host.look(CHAT, seconds=1.0)
    # Each command was within its own limit, so OpenCode is slow and not stopped.
    assert error.value.reason == "opencode_busy"


def test_a_send_that_never_ran_is_certain_and_not_unknown(host: OpenCode, program: Path) -> None:
    host.look(CHAT)
    program.chmod(0o600)
    assert host.send(CHAT, NOTICE, TEXT) == "refused"
    assert standin.inside(program, CHAT)["turns"] == 0


def test_a_send_waits_for_a_look_of_somebody_else(host: OpenCode, program: Path) -> None:
    host.look(CHAT)
    standin.update(program, slow=0.8)
    other = threading.Thread(target=host.look, args=(OTHER,))
    other.start()
    while len(standin.calls(program)) < 5:
        time.sleep(0.01)
    assert host.send(CHAT, NOTICE, TEXT) == "accepted"
    other.join(timeout=10)
