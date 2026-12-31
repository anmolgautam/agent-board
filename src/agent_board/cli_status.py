"""`board status`: is everything working, and what is the next step. It only reads."""

from argparse import Namespace
from datetime import datetime
import os
import sys
from typing import Protocol, cast

from . import build_id, cli_lifecycle, cli_opencode, program_rights, release
from .cli_owner import owner_operation
from .client import Client, InvalidResponse, Unreachable
from .errors import BoardError, Busy, IdentityConflict, InvalidInput, NotFound
from .install_look import look_at_apps
from .next_steps import CODEX_OFF, app_label
from .paths import Paths
from .store_identity import window

EXIT_WELL, EXIT_PROBLEMS, EXIT_UNKNOWN = 0, 1, 3
_CANNOT_SAY = "The board cannot say yet. Try again in a minute."
_WHO_MAY_ASK = "For the projects, run it in your own terminal, or with --as."
_WORK = {
    "review": "the review of {}", "doc_review": "the review of {}", "assignment": "{}", "fix": "the findings on {}",
    "claim": "{}", "answer": "the answer on {}", "question": "the question in {}",
}


class _Output(Protocol):
    actor: str | None

    def hide(self, token: str) -> None: ...

    def show(self, result: dict[str, object], text: str) -> None: ...


def execute(args: Namespace, paths: Paths, output: _Output) -> int:
    """Look at this computer first, then ask the board once. Exit 0 when all is well, 1 with problems, 3 when unknown."""
    selected = _selected(args)
    apps = _apps(paths)
    try:
        build = release.probe_server_build(paths)
    except (Unreachable, InvalidResponse):
        return _say(output, EXIT_UNKNOWN, {"running": None, "apps": apps}, [_CANNOT_SAY, "Board             does not answer"])
    if build is None:
        lines = ["1 problem.", "1. The board is not running.", "   Start it: board up"]
        return _say(output, EXIT_PROBLEMS, {"running": False, "apps": apps}, lines)
    outdated = "unknown" not in (build, build_id()) and build != build_id()
    local: dict[str, object] = {"running": True, "restart_required": outdated, "apps": apps}
    if selected is None and not cli_lifecycle.owner_terminal():
        return _say(output, EXIT_UNKNOWN, local, [*_facts(None, outdated, apps), _WHO_MAY_ASK])
    try:
        report = _ask(paths, selected, output)
    except (Unreachable, Busy):
        return _say(output, EXIT_UNKNOWN, local, [_CANNOT_SAY, *_facts(None, outdated, apps)])
    except BoardError as error:
        # A board of an earlier version has no such question. Anything else is a refusal of its own.
        if not outdated or not isinstance(error, (NotFound, InvalidInput, InvalidResponse)):
            raise
        return _say(output, EXIT_UNKNOWN, local, ["The board cannot say: it is older than this command.", *_facts(None, True, apps)])
    code, lines = render(report, outdated=outdated, apps=apps, now=datetime.now().astimezone())
    if selected is None:
        lines = with_repairs(lines, paths)
    return _say(output, code, {**report, **local}, lines)


def _selected(args: Namespace) -> str | None:
    selectors = {"@".join(window(value)) for value in (args.selector, os.environ.get("BOARD_AS")) if value is not None}
    if len(selectors) > 1:
        raise IdentityConflict()
    return next(iter(selectors), None)


def _ask(paths: Paths, selected: str | None, output: _Output) -> dict[str, object]:
    if selected is None:
        return owner_operation(paths, None, lambda client: client.request("GET", "/owner/status"))
    session = paths.read_session(selected)
    output.actor = session.name
    output.hide(session.secret)
    return Client(paths.socket, session).request("GET", "/status")


def _say(output: _Output, code: int, result: dict[str, object], lines: list[str]) -> int:
    output.show(result, "\n".join(lines))
    return code


# This computer.


def _apps(paths: Paths) -> list[dict[str, object]]:
    """Name the apps found here, and whether each has the skill and the board tools. Nothing is started or changed."""
    # The board has no entry of its own for OpenCode, so nothing here can tell whether its tools are set up.
    return [{"app": app_label(app.tool, None), "skill": app.skill, "tools": app.tools_on} for app in look_at_apps(paths) if app.found]


def _app_state(app: dict[str, object]) -> str:
    match app["skill"], app["tools"]:
        case True, True:
            return "set up"
        case True, None:
            return "skill set up"
        case True, _:
            return "board tools missing"
        case _, True:
            return "skill missing"
    return "not set up"


# The words.


def render(
    report: dict[str, object], *, outdated: bool, apps: list[dict[str, object]], now: datetime,
) -> tuple[int, list[str]]:
    """Put the answer first, then the facts, then each problem with its next step."""
    try:
        return _render(report, outdated, apps, now)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise InvalidResponse() from None


def with_repairs(lines: list[str], paths: Paths) -> list[str]:
    """Say below each step about a refused program what the owner can do. The board names no path; this computer knows it."""
    codex, opencode = CODEX_OFF["codex_not_allowed"].wrong, cli_opencode.NOT_FOUND
    # OpenCode can be refused before any agent waits for it, and the refusal sends the owner here. Its wake exists on macOS only.
    looks = sys.platform == "darwin" or any(opencode in line for line in lines)
    for_codex = program_rights.codex_advice(paths) if any(codex in line for line in lines) else None
    for_opencode = program_rights.opencode_advice(paths) if looks else None
    shown = []
    for line in lines:
        shown.append(line)
        if codex in line and for_codex is not None:
            shown.append(f"   {for_codex}")
        elif opencode in line and for_opencode is not None:
            shown.append(f"   {cli_opencode.REFUSED} {for_opencode}")
    if for_opencode is not None and not any(opencode in line for line in lines):
        shown += ["", "Optional: OpenCode cannot be woken yet, because other users of this computer can change its program, its folder or opencode-path.",
                  f"   {for_opencode}"]
    return shown


def _render(report: dict[str, object], outdated: bool, apps: list[dict[str, object]], now: datetime) -> tuple[int, list[str]]:
    problems, needs = _object(report["problems"]), _object(report["needs_you"])
    agents, wakes = _object(report["unreachable"]), _object(report["wakes"])
    count, capped = _number(problems["count"]), bool(problems["capped"])
    shown_wakes = _items(wakes["items"])
    listed = [_agent(item, now) for item in _items(agents["items"])]
    listed += [_wake(item, now) for item in shown_wakes if item["over"]]
    code = EXIT_PROBLEMS if count else EXIT_UNKNOWN if capped else EXIT_WELL
    if count:
        first = f"{'At least ' if capped else ''}{_many(count, 'problem')}."
    else:
        first = _CANNOT_SAY if capped else "All is well."
    projects = _items(report["projects"])
    lines = [first, *_facts(_text(report["version"]) if report["version"] is not None else None, outdated, apps)]
    members = _number(report["agents"])
    if projects or report["scope"] != "all":
        lines.append(_fact("Projects", _names(projects, _number(report["projects_more"]))))
    else:
        lines.append("No project yet. In its folder run: board init")
    if unknown := [item for item in projects if _object(item["needs_you"])["capped"]]:
        lines.append(_fact("Cannot say now", _names(unknown, 0)))
    if code == EXIT_WELL and projects:
        lines.append(_fact("Waiting work", "no agent with open work is out of reach" if members else "no agents yet"))
        if not _number(needs["count"]) and report["scope"] == "all":
            lines.append(_fact("Needs you", "nothing"))
    if listed:
        lines.append("")
        for number, (what, steps) in enumerate(listed, 1):
            lines += [f"{number}. {what}", *(f"   {step}" for step in steps)]
        if count > len(listed):
            lines.append(f"and {count - len(listed)} more")
    also = _for_you(_items(report["for_you"]), _number(report["for_you_more"]), "you" if report["scope"] == "all" else "the owner")
    for wake in shown_wakes:
        if not wake["over"]:
            also += _soon(wake, now)
    return code, [*lines, "", *also] if also else lines


def _facts(version: str | None, outdated: bool, apps: list[dict[str, object]]) -> list[str]:
    running = f"running, version {version}" if version else "running"
    if outdated:
        running += f". It is another build than this command. Restart it: {release.RESTART_COMMAND}"
    states: dict[str, list[str]] = {}
    for app in apps:
        states.setdefault(_app_state(app), []).append(_text(app["app"]))
    lines = [_fact("Board", running)]
    if states:
        lines.append(_fact("Apps", ". ".join(f"{', '.join(names)}: {state}" for state, names in states.items())))
    return lines


def _fact(name: str, value: str) -> str:
    return f"{name:<18}{value}"


def _agent(item: dict[str, object], now: datetime) -> tuple[str, list[str]]:
    subject = _text(_object(item["subject"])["id"])
    work = _WORK[_text(item["work"])].format(subject)
    agent, since = _text(item["agent"]), _moment(item["since"])
    if item["picked_up_at"] is not None:
        verb = "took" if item["work"] == "claim" else "picked up"
        end = "no answer yet" if item["work"] == "question" else "no result yet"
        what = f"{agent} {verb} {work} {_at(_moment(item['picked_up_at']), now)}, {end}"
    elif item["state"] == "no_answer":
        what = f"{agent} was sent {work} {_at(since, now)}, no answer yet"
    else:
        what = f"{agent} has not picked up {work} since {_since(since, now)}"
    more = _number(item["more"])
    rest = f" and {_many(more, 'more piece')} of work" if more else ""
    return f"{what}{rest} ({_text(item['board'])}).", _steps(item)


def _wake(item: dict[str, object], now: datetime) -> tuple[str, list[str]]:
    return f"{_text(item['agent'])}: its wake ran out {_at(_moment(item['ends_at']), now)} ({_text(item['board'])}).", _steps(item)


def _soon(item: dict[str, object], now: datetime) -> list[str]:
    ends = _at(_moment(item["ends_at"]), now)
    return [f"Soon: the wake of {_text(item['agent'])} runs out {ends} ({_text(item['board'])}).", *(f"   {step}" for step in _steps(item))]


def _steps(item: dict[str, object]) -> list[str]:
    fix = _object(item["fix"])
    first = _text(fix["say"]) if fix["text"] is None else f"{_text(fix['say'])} {_text(fix['text'])}"
    return [first] if fix["then"] is None else [first, _text(fix["then"])]


def _for_you(items: list[dict[str, object]], more: int, whom: str) -> list[str]:
    lines = []
    for item in items:
        merges, decisions, requests = (_number(item[key]) for key in ("merges", "decisions", "wake_requests"))
        parts = [
            words for number, words in (
                (merges, f"{_many(merges, 'task')} to merge"), (decisions, f"{_many(decisions, 'question')} to decide"),
                (requests, f"{_many(requests, 'wake request')} to approve"),
            ) if number
        ]
        lines.append(f"Also for {whom}: {', '.join(parts)} ({_text(item['board'])}).")
    return [*lines, f"and {_many(more, 'more project')} with something for {whom}"] if more else lines


def _names(projects: list[dict[str, object]], more: int) -> str:
    names = [_text(item["id"]) for item in projects]
    hidden = max(0, len(names) - 10) + more
    return (", ".join(names[:10]) or "none") + (f" and {hidden} more" if hidden else "")


def _many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"


def _moment(value: object) -> datetime:
    return datetime.fromisoformat(cast(str, value)).astimezone()


def _day(moment: datetime, now: datetime) -> str:
    year = "" if moment.year == now.year else f" {moment.year}"
    return f"{moment.day} {moment:%b}{year}"


def _at(moment: datetime, now: datetime) -> str:
    if moment.date() == now.date():
        return f"today at {moment:%H:%M}"
    return f"on {_day(moment, now)} at {moment:%H:%M}"


def _since(moment: datetime, now: datetime) -> str:
    return f"{moment:%H:%M}" if moment.date() == now.date() else f"{_day(moment, now)}, {moment:%H:%M}"


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError
    return value


def _items(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise TypeError
    return [_object(item) for item in value]


def _number(value: object) -> int:
    if type(value) is not int or value < 0:
        raise TypeError
    return value


def _text(value: object) -> str:
    """Keep the words on their line: a name from the board can never steer the terminal."""
    if not isinstance(value, str):
        raise TypeError
    return "".join(char if char.isprintable() else " " for char in value)
