"""Words for a refused tool input: which fields are missing, do not belong, or have a wrong form.

They name fields and never a value. The form of a field is read from the schema that the tool publishes.
"""

from collections.abc import Collection, Mapping, Sequence
import re

# Mode of board_join: the fields it needs, and those it may have. Every mode also takes ``kind`` and ``op_key``.
JOIN_MODES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "new": (("role", "channel"), ("team",)),
    "helper": (("as", "role", "channel"), ()),
    "resume": (("name", "handle"), ()),
}
_EVENT = "an event ID such as e-12"
_TASK = "a task ID such as T12"
_COMMIT = "the full commit ID from git rev-parse HEAD"
# How a field with a fixed form looks. ``board_tool.field`` goes before ``field``.
_FORMS = {
    "after": _EVENT, "cause": _EVENT, "event": _EVENT, "task": _TASK, "question": "a question ID such as Q-3",
    "ids": "a list of event IDs such as e-12", "commit": _COMMIT,
    "op_key": "8 to 48 letters, digits, dots, underscores or hyphens",
    "name": "the agent name alone, without @ and the handle", "handle": "the handle alone, without the name and @",
    "board_pending.after": "the next_after value of the page before",
    "board_read.before": _EVENT, "board_read.target": f"{_TASK} or {_EVENT}", "board_tasks.before": _TASK,
}
# The fields that choose which others a call takes.
_CHOOSERS = {"board_join": ("mode",), "board_tasks": ("next", "unrouted")}
_PLAIN = re.compile(r"[a-z]{1,16}(?:_[a-z]{1,16}){0,2}")
_LONG_ID = re.compile(r"(?:e-|Q-|T)([0-9]{19})")
_MAX_UNKNOWN = 4


def _join(words: Sequence[str], last: str = "and") -> str:
    return " ".join([", ".join(words[:-1]), last, words[-1]]) if len(words) > 1 else "".join(words)


def _takes(what: str, required: Sequence[str], optional: Sequence[str]) -> str:
    verb = "is" if len(optional) == 1 else "are"
    may = f"{_join(optional)} {verb} optional" if optional else ""
    if not required:
        return f"{what} needs no field; {may}." if may else f"{what} takes no field."
    return f"{what} takes {_join(required)}" + (f"; {may}." if may else ".")


def _mode_fields(mode: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    required, optional = JOIN_MODES[mode]
    return ("kind", *required), (*optional, "op_key")


def join_modes() -> str:
    """Say in one sentence for each mode what a join takes."""
    return " ".join(_takes(f'mode "{mode}"', *_mode_fields(mode)) for mode in JOIN_MODES)


def _choose(tool: str, args: Mapping[str, object]) -> tuple[str, Sequence[str], Sequence[str]] | None:
    """Return a tool's fields where they depend on another field: what to call the case, the required, and the optional."""
    if tool == "board_join" and isinstance(mode := args.get("mode"), str) and mode in JOIN_MODES:
        return f'mode "{mode}"', *_mode_fields(mode)
    if tool == "board_read" and isinstance(target := args.get("target"), str) and target.startswith("e-"):
        return "board_read of an event", ("as", "target"), ()
    if tool == "board_tasks":
        if args.get("next") is True:
            return "board_tasks with next", ("as",), ("channel",)
        if args.get("unrouted") is True:
            return "board_tasks with unrouted", ("as", "channel"), ("before",)
        return "board_tasks without next or unrouted", ("as",), ("channel", "all")
    return None


def _fits(rule: Mapping[str, object], value: object) -> bool:
    """Whether a value has the published form. The few other limits of the board are not checked here."""
    if "enum" in rule:
        return isinstance(value, str) and value in _strings(rule["enum"])
    match rule.get("type"):
        case "boolean":
            return isinstance(value, bool)
        case "integer":
            low, high = rule["minimum"], rule["maximum"]
            return type(value) is int and isinstance(low, int) and isinstance(high, int) and low <= value <= high
        case "array":
            items = rule["items"]
            return isinstance(value, list) and isinstance(items, dict) and all(_fits(items, item) for item in value)
    if not isinstance(value, str) or not value:
        return False
    number = _LONG_ID.fullmatch(value)
    pattern = rule.get("pattern")
    return (number is None or int(number[1]) < 2**63) and (not isinstance(pattern, str) or re.fullmatch(pattern, value) is not None)


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _form(tool: str, field: str, rule: Mapping[str, object]) -> str:
    if "enum" in rule:
        return _join(_strings(rule["enum"]), "or")
    if rule.get("type") == "boolean":
        return "true or false"
    if rule.get("type") == "integer":
        return f"a whole number from {rule['minimum']} to {rule['maximum']}"
    return _FORMS.get(f"{tool}.{field}") or _FORMS.get(field, "a text that is not empty")


def _unknown(names: Collection[str]) -> list[str]:
    """Name the fields that no tool has only when they are short and plain: they may hold anything."""
    plain = sorted(name for name in names if _PLAIN.fullmatch(name))[:_MAX_UNKNOWN]
    rest = len(names) - len(plain)
    return [*plain, *(["an unknown field"] if rest == 1 else ["unknown fields"] if rest else [])]


class InputWords:
    """What one refused call should have been."""

    def __init__(self, tool: str, schema: Mapping[str, object], args: Mapping[str, object]) -> None:
        properties = schema["properties"]
        self._rules: dict[str, Mapping[str, object]] = properties if isinstance(properties, dict) else {}
        self._tool, self._args = tool, args
        required: Sequence[str] = _strings(schema["required"])
        optional: Sequence[str] = [field for field in self._rules if field not in required]
        self._line = join_modes() if tool == "board_join" else _takes(tool, required, optional)
        allowed: Sequence[str] = list(self._rules)
        if (case := _choose(tool, args)) is not None:
            what, required, optional = case
            self._line = _takes(what, required, optional)
            allowed = [field for field in self._rules if field in (*required, *optional, *_CHOOSERS.get(tool, ()))]
        self._missing = [field for field in required if field not in args]
        # A flag that is off changes nothing.
        off = {field for field, rule in self._rules.items() if rule.get("type") == "boolean" and args.get(field) is False}
        extra = args.keys() - set(allowed) - off
        self._extra = [*(field for field in self._rules if field in extra), *_unknown(extra - self._rules.keys())]
        self._wrong = [field for field in allowed if field in args and not _fits(self._rules[field], args[field])]
        self.is_incomplete = bool(self._missing or self._extra)

    def text(self) -> str:
        """Say what the call takes and what to change. Without a visible fault the board refused a value itself."""
        steps = [self._line]
        if self._missing:
            steps.append(f"Add {_join(self._missing)}.")
        if self._extra:
            steps.append(f"Leave out {_join(self._extra)}.")
        if self._wrong:
            steps.append("Correct " + "; ".join(f"{f}: {_form(self._tool, f, self._rules[f])}" for f in self._wrong) + ".")
        if len(steps) == 1:
            free = [f for f in self._rules if f in self._args and f != "as" and self._rules[f].keys() <= {"type", "minLength", "description"}]
            steps.append(f"The board did not accept a value. Check {_join(free or [f for f in self._rules if f in self._args])}.")
        return " ".join(steps)


def too_long(args: Mapping[str, object], most_ids: int) -> str | None:
    """Say which field of a refused call to shorten."""
    ids = args.get("ids")
    if isinstance(ids, list) and len(ids) > most_ids:
        return f"Send at most {most_ids} event IDs in one call."
    return "Shorten text." if "text" in args else None
