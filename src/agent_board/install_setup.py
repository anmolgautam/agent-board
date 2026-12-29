"""`board init`: look first, then ask, write and say what happened, one app at a time.

Every line goes through one writer at the moment it is true, so nothing is printed twice or kept for the end.
The last line is always the one next step.
"""

from argparse import Namespace
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
import os
from pathlib import Path
from tempfile import mkstemp
from typing import Protocol

from . import cli_lifecycle, cli_owner, install_attach, install_look, install_mcp, install_next
from .codex_check import reason_for
from .errors import BoardError
from .install import InitResult, InstallChange, init_repository, install_skills, project_root
from .install_look import App, Attached, Places, short
from .next_steps import CODEX_OFF
from .paths import Paths
from .wake_codex import probe_codex_version

_ORDER = ("claude", "codex", "cursor", "opencode")
_APPS = {"claude": "claude", "codex": "codex", "cursor": "grok"}
_CONFIGURED = "Board tools configured. Reopen this app's chat to load them."
_OPENCODE = "OpenCode: It uses the board in its shell. Nothing to add."
_NO_CURSOR = "Grok Build uses Cursor's skill and tools files. ~/.cursor is missing. Cursor will see the tools too."
_NOT_RUNNING = "The board is not running, so this cannot tell whether the project is attached."
_REPAIR = {
    "codex_not_allowed": "Repair that", "codex_too_old": "Update Codex", "codex_no_version": "Repair or reinstall it",
    "codex_no_answer": "Wait a minute", "codex_not_set_up": "Look at the board's folder",
}
STOPPED = 130


class Output(Protocol):
    """What the command line prints with."""

    def show(self, result: dict[str, object], text: str) -> None:
        """Print one result."""


def _harmless(text: str) -> str:
    """Replace what could steer the terminal. A folder may have any name."""
    return "".join(character if character.isprintable() or character == "\n" else "?" for character in text)


class Writer:
    """Say each line once. In the owner's terminal it appears at once, otherwise as one text at the end."""

    def __init__(self, output: Output, *, live: bool) -> None:
        self._output = output
        self.live = live
        self.lines: list[str] = []
        self._tall = False

    def part(self, *lines: str, tall: bool = True) -> None:
        """Begin a new part. An empty line stands between two parts unless both are single lines of a list."""
        if self.lines and (tall or self._tall):
            self.say("")
        self._tall = tall
        self.say(*lines)

    def say(self, *lines: str) -> None:
        """Say lines that belong to the part above."""
        for line in map(_harmless, lines):
            self.lines.append(line)
            if self.live:
                self._output.show({}, line)

    def ask(self, question: str) -> bool:
        """Ask the person at the terminal. Only a typed yes counts; Ctrl-C ends the whole setup."""
        with suppress(cli_owner.OwnerTerminalOnly):
            typed = cli_owner.typed_line(f"{_harmless(question)} ")
            return typed is not None and typed.strip().lower() in {"y", "yes"}
        return False

    @property
    def text(self) -> str:
        """Everything that was said."""
        return "\n".join(self.lines)


class _Setup:
    def __init__(self, args: Namespace, paths: Paths, output: Output) -> None:
        self.args = args
        self.paths = paths
        self.home = Path.home()
        self.terminal = cli_lifecycle.owner_terminal() and not getattr(args, "json", False)
        self.asks = self.terminal and not args.dry_run and args.channel is None
        self.out = Writer(output, live=self.terminal)
        self.direct = tuple(dict.fromkeys(install_mcp.canonical(app) for app in args.mcp or ()))
        self.root = project_root()
        self.result: InitResult | None = None
        self.binding: dict[str, object] | None = None
        self.apps: list[App] = []
        self.codex = install_look.CodexProgram(None)
        self.mcp: dict[str, install_mcp.McpChange] = {}
        self.before: _State | None = None
        self.offered = False

    def run(self) -> tuple[int, str]:
        """Do everything and return the exit code with the next step."""
        args = self.args
        self.result = self._install(dry_run=True)
        if self.result.blocked:
            return self._conflict()
        if args.channel is not None:
            self.binding = install_attach.request(args, self.paths, self.root, preview=True, plan=self.result)
            if self.binding["action"] == "refused":
                return self._refused()
        self._look()
        places = None if args.channel is not None else install_look.look_at_attached(self.paths, self.root)
        if places is not None and places.items and self._is_settled():
            self.out.part("Everything is set up.")
            self.out.part(*_places_lines(places))
            return 0, self._next(None)
        self.before = self._state()
        if not args.dry_run:
            self.result = self._install(dry_run=False)
            if self.result.blocked:
                return self._conflict()
        self._say_files()
        place = None
        if args.channel is None:
            self._each_app()
        else:
            for app in self._wanted(only=self.direct):
                self._app(app)
            if not args.dry_run:
                self.binding = install_attach.request(args, self.paths, self.root, preview=False)
                if self.binding["action"] == "refused":
                    return self._refused()
            place = self._attached()
        if args.dry_run:
            self.out.part("Nothing was asked or changed.")
            return 0, install_next.init_command(args)
        if place is None and not install_look.uncommitted_gate(self.root) and not install_look.runs(self.paths):
            self.out.part(_NOT_RUNNING)
        return 0, self._next(place)

    def stop(self) -> tuple[int, str]:
        """End after Ctrl-C. What was changed comes from a new look, because the key can fall between a change and its line."""
        before, now = self.before, self._state() if self.before is not None else None
        changed, copies = now.since(before) if before is not None and now is not None else ([], [])
        unknown = before is not None and now is not None and before.attached is False and now.attached is None
        self.out.part(
            f"Stopped. Changed until then: {', '.join(changed)}." if changed else "Stopped." if unknown else "Stopped. Nothing was changed.",
            *(["The board does not answer, so this cannot tell whether the project is attached."] if unknown else []),
            *(line for copy in copies if (line := _kept_copy(short(copy))) not in self.out.lines),
        )
        return STOPPED, install_next.init_command(self.args)

    # What is there.

    def _install(self, *, dry_run: bool) -> InitResult:
        args = self.args
        return init_repository(
            Path.cwd(), install_ci=not args.no_ci, dry_run=dry_run, dev=args.dev, force=args.force, link_skills=tuple(args.link_skills or ()),
        )

    def _state(self) -> "_State":
        """Read everything that this command may change."""
        settings = {app.label: app.tools.path for app in self.apps if app.tools is not None}
        return _State(
            files={
                "the gate files": tuple(_content(self.root / name) for name in install_look.GATE_FILES),
                "the skill links": tuple(_content(app.skill_path) for app in self.apps),
                **{f"the settings of {label}": (_content(path),) for label, path in settings.items()},
                "the Codex path": (_content(self.paths.codex_path_file),),
                "the folder ~/.cursor": (str((self.home / ".cursor").is_dir()),),
            },
            copies=frozenset(copy for path in settings.values() for copy in install_mcp.copies(path)),
            attached=self._holds_channel(),
        )

    def _holds_channel(self) -> bool | None:
        """Ask the board whether the channel of this command has this project. None without a channel or an answer."""
        if self.args.channel is None:
            return None
        with suppress(BoardError):
            binding = install_attach.request(self.args, self.paths, self.root, preview=True)
            return None if binding.get("reason") == "unreachable" else binding["action"] == "kept"
        return None

    def _in_project(self, change: InstallChange) -> bool:
        return any(change.path == self.root / name for name in install_look.GATE_FILES)

    def _look(self) -> None:
        found = {app.tool: app for app in install_look.look_at_apps(self.paths, project=self.root)}
        self.apps = [found[tool] for tool in _ORDER]
        if any(app.tool == "codex" and app.found for app in self.apps):
            self.codex = install_look.look_at_codex(self.paths, self.root)

    def _is_settled(self) -> bool:
        apps = [app for app in self.apps if app.found]
        return (
            bool(apps) and all(app.skill and (app.tools is None or app.tools_on) for app in apps) and self.codex.settled
            and not self.direct and not install_look.uncommitted_gate(self.root)
            and not any(change.action.startswith("would") for change in self._result.changes)
        )

    @property
    def _result(self) -> InitResult:
        if self.result is None:
            raise RuntimeError("The first look comes before everything else")
        return self.result

    def _next(self, place: Attached | None) -> str:
        return install_next.next_step(self.args, self.paths, self.root, self.apps, place)

    # What stands in the way.

    def _conflict(self) -> tuple[int, str]:
        blocking = [change for change in self._result.changes if change.action == "conflict"]
        first, spare = blocking[0], install_next.spare_place()
        self.out.part(*(f"Conflict {short(change.path)}. {change.note}" for change in blocking))
        if "already exists" in first.note:
            self.out.say(_what_lies_there(first.path), f"It is yours and is kept: the step below moves it, unchanged, to {short(spare)}.")
        self.out.say("Nothing was changed.")
        return 3, install_next.after_conflict(self.args, first, spare)

    def _refused(self) -> tuple[int, str]:
        binding = self.binding or {}
        self.out.part(install_attach.refusal(binding))
        return 3, install_next.after_refusal(self.args, self.paths, self.root, str(binding["reason"]), str(binding["checkout"]))

    # The project.

    def _say_files(self) -> None:
        lines = [
            f"{change.action.capitalize()} {os.path.relpath(change.path)}" for change in self._result.changes
            if self._in_project(change) and change.action != "kept"
        ]
        # A replaced link names its place. The other notes are the same for every app, so one line says them.
        notes = dict.fromkeys(
            f"{short(change.path)}: {change.note}" if change.action in ("updated", "would update") else change.note
            for change in self._result.changes if change.note and not self._in_project(change)
        )
        if lines or notes:
            self.out.part(*lines, *notes)

    def _attached(self) -> Attached:
        binding = self.binding or {}
        lead = binding["lead"]
        place = Attached(str(binding["channel"]), str(binding["checkout"]), str(binding["branch"]), None if lead is None else str(lead))
        label = {"create": "Would attach", "created": "Attached", "kept": "Already attached"}[str(binding["action"])]
        self.out.part(*_attached_lines(label, place))
        found = [app for app in self.apps if app.found]
        folder = short(place.checkout)
        for number, app in enumerate(found):
            role = "lead" if number == 0 and place.lead is None else "builder"
            self.out.part(f"Open {app.label} in {folder} and paste:", install_next.paste_line(folder, place.channel, role))
        if found:
            self.out.part("Every agent can build and review. The lead decides for each task.")
        return place

    # The apps.

    def _wanted(self, *, only: Sequence[str] | None = None) -> list[App]:
        return [app for app in self.apps if _APPS.get(app.tool, "") in self.direct or (only is None and app.found)]

    def _each_app(self) -> None:
        for app in self._wanted():
            self._app(app)
            if app.tool == "codex" and app.found and (app.config.is_dir() or app.moved):
                self._codex_wake()
        if self.codex.saved == "":
            self.out.part("Codex wake: path already set.", tall=False)
        if self.offered and not self.terminal:
            self.out.part("No app settings were changed.")

    def _app(self, app: App) -> None:
        if app.tools is None:
            self.out.part(_OPENCODE if app.skill or self.args.dry_run or app.config.is_dir() else self._run_it_once(app), tall=False)
        elif self.args.dry_run:
            self._preview(app, app.tools)
        elif _APPS[app.tool] in self.direct:
            self.out.part()
            self._add(app)
        elif app.tools.state == "on":
            self._already_on(app, app.tools)
        else:
            self._offer(app, app.tools)

    def _already_on(self, app: App, tools: install_mcp.McpChange) -> None:
        other = tools.entry != install_mcp.SERVER_NAME
        why = [] if app.skill or app.config.is_dir() else [self._run_it_once(app)]
        self.out.part(_stands(app, "on"), *why, tall=other or bool(why))
        if other:
            self.out.say(f"They are in {tools.shown} under the name {install_mcp.printable(tools.entry)}.")

    def _run_it_once(self, app: App) -> str:
        if app.moved:
            return f"{app.label}: {short(app.config)} is missing. To link the skill there: board init --link-skills {app.tool}"
        return f"{app.label}: {short(app.config)} is missing. Run the app once, then run board init again."

    def _offer(self, app: App, tools: install_mcp.McpChange) -> None:
        name = _APPS[app.tool]
        no_cursor = app.tool == "cursor" and not app.config.is_dir()
        self.out.part(_stands(app, "off" if tools.state != "unknown" else "unknown"))
        if no_cursor:
            self.out.say(_NO_CURSOR)
        elif not app.config.is_dir() and not app.moved:
            self.out.say(self._run_it_once(app))
            return
        elif tools.state == "foreign":
            self.out.say(_foreign(tools, name))
            return
        elif tools.action == "skipped":
            self.out.say(f"{tools.shown}: {tools.note}")
            return
        if app.moved and not app.skill and not app.config.is_dir():
            self.out.say(self._run_it_once(app))
        if not self.asks:
            self.offered = True
            self.out.say(f"To add the board tools: board init --mcp {name}")
        elif self.out.ask(_question(app, no_cursor=no_cursor)):
            self._add(app)
        else:
            self.out.say(f"Board tools for {app.label} stay off. Run board init --mcp {name} when you want them.")

    def _add(self, app: App) -> None:
        """Write the entry and say what is true afterwards. An error here ends this app only."""
        name = _APPS[app.tool]
        try:
            if app.tool == "cursor" and app.found and not app.config.is_dir():
                app.config.mkdir()
                install_skills(policy="preserve", dev=self.args.dev, home=self.home, tool_dirs=(app.config / "skills",))
            change, = install_mcp.configure(
                (name,), home=self.home, record=install_mcp.record_path(self.paths.home), project=self.root, env=os.environ,
            )
        except (OSError, BoardError) as error:
            reason = error.strerror or "I/O error" if isinstance(error, OSError) else error.code
            self.out.say(f"Could not set up {app.label} ({reason}).")
            return
        self.mcp[name] = change
        if change.backup:
            self.out.say(_kept_copy(change.backup))
        self.out.say(_stands(app, "off" if change.state == "foreign" else change.state))
        if change.action == "added":
            if name in self.direct:
                self.out.say(f"Added to {change.shown}.")
            self.out.say(_CONFIGURED, *([change.note] if change.note else []), change.hint)
        elif change.state == "foreign":
            self.out.say(_foreign(change, name))
        elif change.action == "skipped":
            self.out.say(f"{change.shown}: {change.note}", "To add it by hand:", change.preview.rstrip())
        elif change.entry != install_mcp.SERVER_NAME:
            self.out.say(f"They are in {change.shown} under the name {install_mcp.printable(change.entry)}.")

    def _preview(self, app: App, tools: install_mcp.McpChange) -> None:
        name = _APPS[app.tool]
        no_cursor = app.tool == "cursor" and app.found and not app.config.is_dir()
        words = [_stands(app, "off" if tools.state == "foreign" else tools.state)]
        if not app.skill and app.config.is_dir():
            words.append("Would link the skill.")
        ready = tools.action == "would add" or no_cursor
        if ready and name not in self.direct:
            words.append(f"Would ask: {_question(app, no_cursor=no_cursor)}")
        self.out.part(" ".join(words), tall=False)
        if no_cursor:
            self.out.say(_NO_CURSOR)
        elif tools.state == "foreign":
            self.out.say(_foreign(tools, name))
        elif tools.action == "skipped" and name not in self.direct:
            self.out.say(self._run_it_once(app) if not app.config.is_dir() else f"{tools.shown}: {tools.note}")
        if name in self.direct:
            if no_cursor:
                tools = replace(tools, action="would add", note="Would create ~/.cursor first.")
            self.mcp[name] = tools
            self.out.say(tools.text())

    # Codex wake.

    def _codex_wake(self) -> None:
        look = self.codex
        if look.saved:
            self.out.say(f"Codex wake is off. {look.saved}")
        if look.offer is None:
            self.out.say(*look.refusal)
            return
        self.out.say(f"Codex found at {look.offer}")
        question = f"Use {look.offer} to deliver wakes to individually approved Codex chats? [y/N]"
        if self.args.dry_run:
            self.out.say(f"Would ask: {question}")
        elif not self.asks:
            self.out.say("To allow Codex wake: run board init in your own terminal.")
        elif self.out.ask(question):
            self.out.say(self._save_codex(look.offer))

    def _save_codex(self, program: Path) -> str:
        """Save the path only after the board's own check has started exactly that program."""
        target = self.paths.codex_path_file
        try:
            self.paths.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, name = mkstemp(dir=target.parent, prefix=".codex-path.")  # It is private from its first byte.
            trial = Path(name)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(f"{program}\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                reason = reason_for(probe_codex_version(trial, self.paths.home))
                if reason is not None:
                    return f"The Codex path was not saved. {CODEX_OFF[reason].wrong} {_REPAIR[reason]}, then run board init again."
                trial.replace(target)
            finally:
                trial.unlink(missing_ok=True)
        except (OSError, UnicodeError) as error:
            return f"Could not write the Codex path ({getattr(error, 'strerror', None) or 'I/O error'})."
        if install_look.runs(self.paths):
            return "Wrote the Codex path. Restart the board when no agent is in the middle of work: board down, then board up."
        return "Wrote the Codex path. The board uses it from its next start."


@dataclass(frozen=True)
class _State:
    """What stands on this computer at one moment, for everything that this command may change."""

    files: dict[str, tuple[bytes | str | None, ...]]
    copies: frozenset[Path]
    attached: bool | None

    def since(self, before: "_State") -> tuple[list[str], list[Path]]:
        """Name what is different from ``before``, and the copies of old settings that are new."""
        changed = [name for name, content in self.files.items() if content != before.files.get(name)]
        if self.attached and before.attached is False:
            changed.append("the project is attached to its channel")
        return changed, sorted(self.copies - before.copies)


def _content(path: Path) -> bytes | str | None:
    """Tell one state of a file or link from another. A file that cannot be read stands for itself."""
    try:
        if path.is_symlink() and path.is_dir():
            return os.readlink(path)
        return install_mcp.digest(path)
    except OSError as error:
        return error.strerror


def _what_lies_there(path: Path) -> str:
    """Name what the owner has in the place of the skill, without printing any content."""
    try:
        if not path.is_dir():
            return "A file of your own lies there."
        names = sorted(install_mcp.printable(item.name) for item in path.iterdir())
    except OSError:
        return "Something of your own lies there."
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return f"A folder of your own lies there. It holds {', '.join(names[:3])}{more}." if names else "An empty folder of your own lies there."


def _kept_copy(place: str) -> str:
    return f"Kept a copy of the old file at {place}"


def _places_lines(places: Places) -> list[str]:
    lines = [line for item in places.items for line in _attached_lines("Already attached", item)]
    return [*lines, f"and {places.more} more channel{'' if places.more == 1 else 's'}"] if places.more else lines


def _stands(app: App, tools: str) -> str:
    return f"{app.label}: skill {'on' if app.skill else 'off'}, board tools {tools}."


def _question(app: App, *, no_cursor: bool) -> str:
    if no_cursor:
        return "Create ~/.cursor and add the board tools to Grok Build? [y/N]"
    return f"Add the board tools to {app.label}?{' Cursor will see the tools too.' if app.tool == 'cursor' else ''} [y/N]"


def _foreign(tools: install_mcp.McpChange, name: str) -> str:
    return (
        f"{tools.shown} already has an agent-board entry. That entry was left as it is. "
        f"Remove or rename it yourself, then run board init --mcp {name}."
    )


def _attached_lines(label: str, place: Attached) -> list[str]:
    where = f"{label} {short(place.checkout)} to channel {place.channel} on branch {place.branch}."
    return [where, f"Lead: {place.lead}." if place.lead else "Lead seat open."]


def execute(args: Namespace, paths: Paths, output: Output) -> int:
    """Run `board init`. Whatever happens, the text ends with one line that names the next step."""
    install_attach.check(args)
    setup = _Setup(args, paths, output)
    try:
        code, step = setup.run()
    except KeyboardInterrupt:
        code, step = setup.stop()
    step = _harmless(step)
    setup.out.part(f"Next: {step}")
    if not setup.out.live:
        output.show(_payload(setup, step), setup.out.text)
    return code


def _payload(setup: _Setup, step: str) -> dict[str, object]:
    tools = setup.result.tools if setup.result is not None else ()
    payload: dict[str, object] = {"text": setup.out.text, "tools": [row.json() for row in tools], "next": step}
    if setup.binding is not None:
        payload["binding"] = setup.binding
    if changes := [setup.mcp[app] for app in setup.direct if app in setup.mcp]:
        payload["mcp"] = [change.json() for change in changes]
    return payload
