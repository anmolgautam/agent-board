"""A harmless stand-in for the OpenCode command. It reads one state file and never opens a network port.

The answers copy what versions 2.1.4 and 2.4.5 print. Like the real command, ``api`` tries to start a
service when none runs, and sends a signal to one that hangs. The tests prove that the board's guard
stops both.
"""

import json
import os
from pathlib import Path
import signal
import stat
import sys
import time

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
    default = {"version": "2.4.5", "service": "running", "pid": 4242, "url": "http://127.0.0.1:49374", "chats": {}}
    (program.parent / "state.json").write_text(json.dumps({**default, **state}))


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


def _reach_service(state: dict[str, object]) -> None:
    if state["service"] == "stopped":
        child = os.fork()
        if child == 0:
            (ROOT / "started").touch()
            os._exit(0)
        os.waitpid(child, 0)
    if state["service"] == "hanging":
        try:
            os.kill(int(str(state["pid"])), signal.SIGTERM)
        finally:
            time.sleep(30)


def _main(arguments: list[str]) -> int:
    state = json.loads((ROOT / "state.json").read_text())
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
    if arguments[:1] != ["api"]:
        print("unknown command", file=sys.stderr)
        return 2
    _reach_service(state)
    if arguments == ["api", "get", "/api/info"]:
        # The service can be another version than the command: an update replaces one before the other.
        info = {"version": state.get("service_version", state["version"]), "pid": state["pid"], "urls": state.get("urls", [state["url"]])}
        print(json.dumps({name: value for name, value in info.items() if name not in state.get("omit", ())}))
        return 0
    if arguments[1:3] == ["session.get", "--param"] and len(arguments) == 4:
        name = arguments[3].removeprefix("sessionID=")
        if name not in state["chats"]:
            return _refuse("404 Not Found", _tag="SessionNotFoundError", sessionID=name, message=f"Session not found: {name}")
        print(json.dumps({"data": {"id": name, **state["chats"][name]}}))
        return 0
    return _refuse("400 Bad Request", _tag="InvalidRequestError", message="unknown")


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
