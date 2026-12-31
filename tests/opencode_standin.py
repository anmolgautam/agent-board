"""A harmless stand-in for the OpenCode command. It works on one state file and never opens a network port.

The answers copy what versions 2.1.4 and 2.4.5 print. A running turn shows only in ``session.active``, as
the service 2.1.4 has it; with ``shows_busy`` the chat carries ``time.busy`` too. It is as dangerous as the real command: ``api``
starts a service when none runs and sends a signal to one that hangs, and a repeated notice id can
start a turn in a stopped or reverted chat. The tests prove that the board causes none of this.

A chat keeps its public fields as ``session.get`` returns them, and beside them its inbox, its
messages, how many turns the notices started, and whether a turn runs now. Several processes may use one state.
"""

from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import sys
import time
from typing import Any

ROOT = Path(__file__).parent


def install(folder: Path, **state: object) -> Path:
    """Write a runnable copy into a private folder and return its path."""
    folder.mkdir(mode=0o700, exist_ok=True)
    program = folder / "opencode"
    program.write_text(f"#!{sys.executable} -I\n" + Path(__file__).read_text())
    program.chmod(stat.S_IRWXU)
    write(program, **state)
    return program


def write(program: Path, **state: object) -> None:
    """Replace the state that later commands answer from."""
    default = {"version": "2.4.5", "service": "running", "pid": 4242, "url": "http://127.0.0.1:49374", "chats": {}, "inside": {}}
    with _locked(program.parent) as stored:
        stored.clear()
        stored.update({**default, **state})


def update(program: Path, **state: object) -> None:
    """Change some of the state and keep the chats with their messages."""
    with _locked(program.parent) as stored:
        stored.update(state)


def inside(program: Path, name: str) -> dict[str, object]:
    """Return one chat's ``inbox``, ``messages``, ``turns``, ``repeats`` and ``busy``."""
    with _locked(program.parent) as stored:
        return _inside(stored, name)


def everything(program: Path) -> dict[str, dict[str, object]]:
    """Return the same for every chat that received something."""
    with _locked(program.parent) as stored:
        return dict(stored["inside"])


def start_turn(program: Path, name: str) -> None:
    """The person writes in the chat. The old outcome stays until this turn ends, as measured."""
    with _locked(program.parent) as stored:
        _begin(stored, name)
        _inside(stored, name)["turns"] -= 1


def ask_person(program: Path, name: str, operation: str | None) -> None:
    """The running turn waits for a permission or an answer, or with None it goes on."""
    with _locked(program.parent) as stored:
        _inside(stored, name)["asks"] = operation


def end_turn(program: Path, name: str, outcome: str = "succeeded") -> None:
    """End the running turn. After anything but a Stop the first waiting notice starts the next turn."""
    with _locked(program.parent) as stored:
        _end(stored, name, outcome)
        kept = _inside(stored, name)
        if outcome != "interrupted" and kept["inbox"]:
            _deliver(stored, name, kept["inbox"].pop(0))


def press_stop(program: Path, name: str) -> None:
    """The person stops the running turn. Waiting notices stay where they are."""
    end_turn(program, name, "interrupted")


def revert(program: Path, name: str, *, commit: bool) -> None:
    """Take the last turn back: only marked, or also removed from the chat."""
    with _locked(program.parent) as stored:
        shown, kept = stored["chats"][name], _inside(stored, name)
        shown.pop("revert", None)
        if commit:
            kept["messages"] = []
        else:
            shown["revert"] = {"messageID": "msg_first"}


@contextmanager
def _locked(folder: Path) -> Iterator[dict[str, Any]]:
    path = folder / "state.json"
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_text()) if path.exists() else {}
        before = json.dumps(state)
        yield state
        if json.dumps(state) != before:
            fresh = folder / "state.new"
            fresh.write_text(json.dumps(state))
            fresh.replace(path)


def _inside(state: dict[str, Any], name: str) -> dict[str, Any]:
    empty = {"inbox": [], "messages": [], "turns": 0, "repeats": 0, "busy": False}
    kept: dict[str, Any] = state.setdefault("inside", {}).setdefault(name, empty)
    return kept


def _begin(state: dict[str, Any], name: str) -> None:
    kept, times = _inside(state, name), state["chats"][name]["time"]
    kept.update(busy=True, turns=kept["turns"] + 1)
    if state.get("shows_busy"):
        times["busy"] = times.get("idle", times["created"]) + 1


def _end(state: dict[str, Any], name: str, outcome: str) -> None:
    shown = state["chats"][name]
    _inside(state, name).update(busy=False, asks=None)
    shown["outcome"] = outcome
    shown["time"]["idle"] = max(shown["time"].get(name, 0) for name in ("created", "busy", "idle")) + 1


def _deliver(state: dict[str, Any], name: str, item: dict[str, Any]) -> None:
    _inside(state, name)["messages"].append(item)
    _begin(state, name)
    # A turn takes no time here, unless the test says that turns stay open.
    if not state.get("long_turns"):
        _end(state, name, "succeeded")


def chat(folder: Path, title: str = "Fix the login page", **extra: object) -> dict[str, object]:
    """Build one chat as ``session.get`` returns it."""
    return {"projectID": "p", "cost": 0, "time": {"created": 1, "updated": 1}, "title": title, "location": {"directory": str(folder)}, **extra}


def calls(program: Path) -> list[dict[str, object]]:
    """Return each start of the program: its arguments, environment names and working folder."""
    log = program.parent / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _refuse(status: str, **body: object) -> int:
    print(json.dumps(body))
    print(f"HTTP {status}")
    return 1


def _reach_service(service: str, pid: int) -> None:
    if service == "stopped":
        child = os.fork()
        if child == 0:
            (ROOT / "started").touch()
            os._exit(0)
        os.waitpid(child, 0)
    if service == "hanging":
        # The real command waits about 6 seconds and then ends the service. The board must be gone by then,
        # and its guard must hold also when it is not. So this one does not wait.
        try:
            os.kill(pid, signal.SIGTERM)
            (ROOT / "killed").touch()
        finally:
            time.sleep(30)


def _parameters(arguments: list[str]) -> tuple[dict[str, str], str | None] | None:
    """Read ``--param name=value`` and ``--data JSON``. The real command knows no other option here."""
    found: dict[str, str] = {}
    data = None
    while arguments:
        if len(arguments) < 2 or arguments[0] not in ("--param", "--data"):
            return None
        option, value, *arguments = arguments
        if option == "--data":
            data = value
        else:
            name, _, text = value.partition("=")
            found[name] = text
    return found, data


def _synthetic(state: dict[str, Any], name: str, data: str | None) -> tuple[str, dict[str, object]]:
    body = json.loads(data or "null")
    if (not isinstance(body, dict) or not isinstance(body.get("text"), str) or not str(body.get("id", "msg_")).startswith("msg_")
            or set(body) - {"id", "text", "description", "metadata", "delivery", "resume"}):
        return "400 Bad Request", {"_tag": "InvalidRequestError", "message": "Expected a message"}
    kept, shown = _inside(state, name), state["chats"][name]
    item = {"id": body["id"], "text": body["text"], "description": body.get("description")}
    answer = {"data": {"id": item["id"], "sessionID": name, "time": {"created": 1}, "type": "synthetic",
                       "payload": {"text": item["text"], "description": item["description"]}, "delivery": body.get("delivery", "steer")}}
    if any(item["id"] == seen["id"] for other, chat in state["inside"].items() if other != name for seen in (*chat["inbox"], *chat["messages"])):
        return "409 Conflict", {"_tag": "ConflictError", "message": "conflicts", "resource": item["id"]}
    seen_before = item["id"] in state.setdefault("ids", [])
    if seen_before:
        # Measured: the same id again starts a chat that was stopped with the notice waiting, and a chat
        # whose notice was taken back. For a delivered notice it only hides that the person pressed Stop.
        kept["repeats"] += 1
        waiting = [old for old in kept["inbox"] if old["id"] == item["id"]]
        if waiting and not kept["busy"]:
            kept["inbox"].remove(waiting[0])
            _deliver(state, name, waiting[0])
        elif not waiting and all(old["id"] != item["id"] for old in kept["messages"]):
            _deliver(state, name, item)
        elif not waiting:
            shown["outcome"] = "succeeded"
        return "200 OK", answer
    state["ids"].append(item["id"])
    if kept["busy"] or shown.get("revert") or state.get("in_transit"):
        if not state.get("in_transit"):
            kept["inbox"].append(item)
    else:
        _deliver(state, name, item)
    return "200 OK", answer


def _api(operation: str, state: dict[str, Any], parameters: dict[str, str], data: str | None) -> tuple[str, dict[str, object]]:
    if operation == "session.active":
        return "200 OK", {"data": {name: {"type": "running"} for name, kept in state["inside"].items() if kept["busy"]}}
    name = parameters.get("sessionID", "")
    if name not in state["chats"]:
        return "404 Not Found", {"_tag": "SessionNotFoundError", "sessionID": name, "message": f"Session not found: {name}"}
    if operation == "session.get":
        return "200 OK", {"data": {"id": name, **state["chats"][name]}}
    if operation == "session.synthetic":
        return _synthetic(state, name, data)
    kept = _inside(state, name)
    if operation == "session.inbox.list":
        return "200 OK", {"data": [{"id": item["id"], "sessionID": name, "type": "synthetic", "payload": {"text": item["text"]}} for item in kept["inbox"]]}
    if operation in _LISTS:
        # Each entry quotes what the chat wants to do.
        return "200 OK", {"data": [{"id": "x_1", "sessionID": name, "text": "SECRET"}] if kept.get("asks") == operation else []}
    wanted = parameters.get("messageID", "")
    found = next((item for item in kept["messages"] if item["id"] == wanted), None)
    if found is None:
        return "404 Not Found", {"_tag": "MessageNotFoundError", "sessionID": name, "messageID": wanted, "message": f"Message not found: {wanted}"}
    return "200 OK", {"data": {"type": "synthetic", "time": {"created": 1}, **found}}


_LISTS = ("session.permission.list", "session.form.list")
_OPERATIONS: dict[str, tuple[set[str], bool]] = {
    "session.get": ({"sessionID"}, False), "session.message.get": ({"sessionID", "messageID"}, False),
    "session.inbox.list": ({"sessionID"}, False), "session.synthetic": ({"sessionID"}, True), "session.active": (set(), False),
    **{name: ({"sessionID"}, False) for name in _LISTS},
}


def _wait(state: dict[str, Any], when: str) -> None:
    """Stay before or after the change, and leave a file that tells the test so."""
    if (seconds := state.get(when)) is not None:
        (ROOT / when).touch()
        until = time.monotonic() + seconds
        while time.monotonic() < until and not (ROOT / "go_on").exists():
            time.sleep(0.01)


def _main(arguments: list[str]) -> int:
    with _locked(ROOT) as stored:
        state = json.loads(json.dumps(stored))
        with (ROOT / "calls.jsonl").open("a") as log:
            log.write(json.dumps({"arguments": arguments, "environment": sorted(os.environ), "folder": os.getcwd()}) + "\n")
    if arguments == ["--version"]:
        print(f"opencode v{state['version']}")
        return 0
    if state.get("raw") is not None:
        sys.stdout.write(state["raw"] * state.get("times", 1))
        return int(state.get("exit", 0))
    if arguments == ["service", "status"]:
        time.sleep(state.get("slow", 0))
        print(state["url"] if state["service"] == "running" or state.get("looks_alive") else "stopped")
        return 0
    if arguments[:1] != ["api"] or len(arguments) < 2:
        print("unknown command", file=sys.stderr)
        return 2
    operation = arguments[1]
    # The service can stop or hang between two commands.
    _reach_service(state.get("service_at", {}).get(operation, state["service"]), int(str(state["pid"])))
    time.sleep(state.get("slow", 0))
    if arguments == ["api", "get", "/api/info"]:
        # The service can be another version than the command: an update replaces one before the other.
        info = {"version": state.get("service_version", state["version"]), "pid": state["pid"], "urls": state.get("urls", [state["url"]])}
        print(json.dumps({name: value for name, value in info.items() if name not in state.get("omit", ())}))
        return 0
    given = _parameters(arguments[2:])
    names, takes_data = _OPERATIONS.get(operation, (set(), False))
    if operation in state.get("unknown", ()) or given is None or set(given[0]) != names or (given[1] is not None) != takes_data:
        print("Unrecognized flag or operation", file=sys.stderr)
        return 2
    if operation == state.get("refuses"):
        return _refuse("500 Internal Server Error", _tag="UnknownError", message="SECRET")
    if operation in _LISTS:
        time.sleep(state.get("slow_asks", 0))
        if state.get("asks_answer") is not None:
            sys.stdout.write(state["asks_answer"])
            return 0
    if operation == "session.active":
        time.sleep(state.get("slow_active", 0))
        if state.get("active") is not None or state.get("active_exit"):
            sys.stdout.write(state["active"] or "")
            return int(state.get("active_exit", 0))
    if takes_data:
        _wait(state, "before_send")
    with _locked(ROOT) as stored:
        status, body = _api(operation, stored, *given)
    if takes_data:
        _wait(state, "after_send")
        if state.get("lost_answer") is not None:
            sys.stdout.write(state["lost_answer"])
            return int(state.get("exit", 0))
    if status != "200 OK":
        return _refuse(status, **body)
    print(json.dumps(body))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
