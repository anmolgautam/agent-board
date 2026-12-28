"""Every command the board names, in its help or in a message, is one the parser accepts.

The help check reads ``board --help``. The message check reads the source, finds each ``board ...``
mention in a string, fills the placeholders with sample values and parses the result.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
from pathlib import Path
import re

import pytest

from agent_board import cli_parser


SOURCE = Path(__file__).resolve().parents[1] / "src" / "agent_board"

# Words before "board" that make it a noun, not the start of a command.
_NOUN_BEFORE = frozenset({
    "a", "agent", "an", "another", "each", "local", "named", "newer", "no", "one", "that", "the", "this", "your",
})
# "board <word>" where the word is prose. Each needs a reason; a command that does not exist must not hide here.
PROSE = {
    "TEXT": "an SQL column called board",
    "call": "\"the next board call\"",
    "capacity": "\"wait for board capacity\"",
    "command": "\"run every board command\"",
    "home": "names the board's home folder",
    "membership": "\"requires board membership\"",
    "notices": "names the board's notices",
    "request": "\"no board request\"",
    "tools": "\"serve board tools\"",
}
# Mentions that are not parsed, with the reason. Key: (file, mention as read from the source).
# The last two sit in files another change owns; they are wrong and wait for it.
EXCEPTIONS = {
    ("store_roles.py", "board task assign {} --{}"): "the flag is --builder or --reviewer, chosen when it is printed",
    ("cli_pickup.py", "board wake enable"): "wrong: it needs --codex-thread or --claude-channel",
    ("cli_wait.py", "board task create ... --builder {}"): "wrong: it needs CHANNEL, --brief and --team",
}

_MENTION = re.compile(r"(?<![\w./~-])board[ \t]+(?=[-A-Za-z{<])")
_PLACEHOLDER = re.compile(r"""^(?:[A-Z][A-Z0-9:_@-]*|[CTQD]|DOC-N|T[0-9N]|e-N|\{[a-z]*\}\S*|[Ee]-\{[a-z]*\}|<[a-z]+>|\.\.\.|pass\|findings|on\|off)$""")


def _strings(path: Path) -> list[str]:
    """Return the file's string literals, with f-string holes as ``{}``; docstrings are left out."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped = {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
        and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
    }
    skipped |= {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            found.append("".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped:
            found.append(node.value)
    return found


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _words(text: str) -> list[tuple[str, bool]]:
    """Split a mention into words; the flag says the command cannot continue past that word."""
    words = []
    for match in re.finditer(r'"[^"]*"|[^\s"]+', text):
        word = match[0]
        if word.startswith('"'):
            words.append((word, False))
            continue
        bare = word if word == "..." else word.rstrip(".,;:)`'")
        words.append((bare, bare != word))
    return words


def _sample(action: argparse.Action, word: str) -> str:
    if not _PLACEHOLDER.match(word) and not word.startswith('"'):
        return word
    if word == "pass|findings":
        return "pass"
    if word == "on|off":
        return "on"
    if action.choices:
        return str(next(iter(action.choices)))
    return "1" if action.type in (int, float) else "x"


def _read_command(text: str) -> tuple[list[str], str]:
    """Return the argument list a mention spells, and the mention itself. ``text`` starts after "board "."""
    parser: argparse.ArgumentParser = cli_parser.parser()
    argv: list[str] = []
    used: list[str] = []
    positionals: list[argparse.Action] = []
    words = _words(text)
    index = 0
    while index < len(words):
        word, last = words[index]
        choices = _subcommands(parser)
        option = parser._option_string_actions.get(word)
        if choices and word in choices:
            parser = choices[word]
            argv.append(word)
            positionals = [a for a in parser._actions if not a.option_strings
                           and not isinstance(a, argparse._SubParsersAction)]
        elif word.startswith("-") and word != "--":
            argv.append(word)
            if option is None:
                used.append(word)
                break
            if option.nargs != 0 and not last and index + 1 < len(words):
                value, last = words[index + 1]
                argv.append(_sample(option, value))
                used.append(word)
                word = value
                index += 1
        elif positionals and (_PLACEHOLDER.match(word) or word.startswith('"') or word == "lead"
                              or word in (positionals[0].choices or ())):
            action = positionals[0]
            argv.append(_sample(action, word))
            if action.nargs not in ("*", "+", argparse.REMAINDER):
                positionals.pop(0)
        else:
            break
        used.append(word)
        index += 1
        if last:
            break
    return argv, "board " + " ".join(used)


def _command(rest: str) -> tuple[list[str], str]:
    """Read one mention; an unknown first word is kept, so the parser refuses it."""
    first = _words(rest.split("\n")[0])[0][0]
    if first not in _subcommands(cli_parser.parser()) and not first.startswith("-"):
        return [first], f"board {first}"
    return _read_command(rest)


def _refusal(argv: list[str]) -> str | None:
    """Parse and validate as the CLI does; return the usage text when it is refused."""
    if all(word.startswith("-") or index and argv[index - 1] == "--as" for index, word in enumerate(argv)):
        return None  # The selector prefix, with no command after it.
    parser = cli_parser.parser()
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            cli_parser.validate(parser, parser.parse_args(argv))
    except SystemExit:
        return stderr.getvalue().strip()
    return None


def _mentions() -> list[tuple[str, str, list[str]]]:
    """List every ``board ...`` command in the source's strings as (file, mention, arguments)."""
    found = []
    for path in sorted(SOURCE.rglob("*.py")):
        for text in _strings(path):
            if text == cli_parser._HELP_TRAILER:  # Its forms are checked with the rest of the help.
                continue
            for match in _MENTION.finditer(text):
                before = re.findall(r"[A-Za-z]+", text[:match.start()])
                if before and before[-1].lower() in _NOUN_BEFORE and text[match.start() - 1] == " ":
                    continue
                rest = re.split("`|</", text[match.end():])[0]
                words = _words(rest.split("\n")[0])
                if not words or words[0][0] in PROSE:
                    continue
                argv, mention = _command(rest)
                found.append((path.name, mention, argv))
    return found


def test_the_reader_finds_the_commands_it_should():
    mentions = {mention for _, mention, _ in _mentions()}
    assert "board task claim T --new-worktree --cause e-N" in mentions
    assert "board handoff T" in mentions
    assert len(mentions) > 60


def test_a_command_that_does_not_exist_is_refused():
    for text in ("leave", "task close T --merge-sha SHA", "tasks --next", "handoff."):
        argv, _ = _command(text)
        assert _refusal(argv) is not None


def test_every_command_named_in_a_message_parses():
    broken = []
    for name, mention, argv in _mentions():
        if (name, mention) in EXCEPTIONS:
            continue
        if _refusal(argv) is not None:
            broken.append(f"{name}: {mention}")
    assert not broken, "\n".join(sorted(set(broken)))
    unused = set(EXCEPTIONS) - {(name, mention) for name, mention, argv in _mentions() if _refusal(argv) is not None}
    assert not unused, f"remove the exceptions that are no longer needed: {sorted(unused)}"


def _help_forms() -> list[str]:
    """Return each command form that ``board --help`` lists."""
    help_text = cli_parser.parser().format_help()
    forms = [name for _, rows in cli_parser._HELP_SECTIONS for name, _ in rows]
    block = ""
    for line in help_text.split(cli_parser._HELP_TRAILER)[1:] or [cli_parser._HELP_TRAILER]:
        block = line
    for paragraph in block.split("\n\n"):
        title, _, body = paragraph.partition("\n")
        if not body or title.startswith("Run "):
            continue
        if "|" in body:
            joined = " ".join(body.split())
            head, *rest = [part.strip() for part in joined.split("|")]
            group = head.split()[0]
            forms.append(head)
            forms.extend(f"{group} {part}" for part in rest)
        else:
            forms.extend(part.strip() for part in re.split(r"\s{2,}", body.strip()) if part.strip())
    return forms


@pytest.mark.parametrize("form", _help_forms())
def test_every_form_in_help_parses(form):
    """The command path and each flag shown with it belong to one real command."""
    parser: argparse.ArgumentParser = cli_parser.parser()
    words = re.sub(r"\(.*?\)", "", form).split()
    for index, word in enumerate(words):
        if word.startswith("-"):
            assert word in parser._option_string_actions, f"{form}: {word} is not a flag of that command"
            continue
        assert word in _subcommands(parser), f"{form}: {word} is not a command"
        parser = _subcommands(parser)[word]


@pytest.mark.parametrize("name,text", [row for _, rows in cli_parser._HELP_SECTIONS for row in rows])
def test_every_flag_a_help_line_names_belongs_to_that_command(name, text):
    parser: argparse.ArgumentParser = cli_parser.parser()
    for word in name.split():
        parser = _subcommands(parser)[word]
    for flag in re.findall(r"--[a-z][a-z-]*", text):
        assert flag in parser._option_string_actions, f"board {name} has no {flag}"


@pytest.mark.parametrize("name", [
    "lead take", "task merged", "task done", "task cancel", "task next", "claim check",
    "decision ask", "decision answer", "listen", "pickup",
])
def test_help_lists_the_commands_of_the_normal_loop(name):
    assert name in _help_forms()
