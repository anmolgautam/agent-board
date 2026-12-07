"""Canonical agent kinds and their display names."""

from dataclasses import dataclass
import re

from .errors import InvalidInput, NameTaken

KINDS = ("claude", "codex", "cursor", "opencode", "other")
CHOICES = (*KINDS, "grok")


def canonical_kind(kind: str) -> str:
    """Translate the Grok Build alias to its persistent identity."""
    if kind not in CHOICES:
        raise InvalidInput()
    return "cursor" if kind == "grok" else kind


def validate_tool(kind: str, tool: str | None) -> None:
    """Only generic agents may supply a bounded display name."""
    if tool is not None and (kind != "other" or not isinstance(tool, str) or not re.fullmatch(r"[A-Za-z0-9 .-]{1,40}", tool)):
        raise InvalidInput()


def kind_label(kind: str, tool: str | None) -> str:
    """Return the human-readable kind."""
    if kind == "other":
        return tool if tool and tool.strip() else "Other agent"
    return "Grok Build" if kind == "cursor" else kind


ROLES = ("lead", "coordinator", "builder", "reviewer", "designer", "planner", "security", "helper")
_BASE = re.compile(r"([a-z0-9]+)-(" + "|".join(ROLES) + r")(?:-([a-z]{2,20}))?")


def safe_suggestion(value: object) -> str | None:
    """Accept only bounded base names in public error hints."""
    if isinstance(value, str) and len(value) <= 32 and _BASE.fullmatch(value) and not value.startswith("owner"):
        return value
    return None


def tool_slug(tool: str | None) -> str:
    """Identify a generic tool by its first alphanumeric word."""
    match = re.search(r"[a-z0-9]+", (tool or "").lower())
    return match[0] if match else "other"


def _prefix(kind: str, tool: str | None) -> str:
    if kind == "other":
        slug = tool_slug(tool)
        # -lead is the shortest role suffix. Owner-prefixed names are protected.
        return "other" if slug in CHOICES or slug.startswith("owner") or len(slug) > 27 else slug
    return "grok" if kind == "cursor" else kind


@dataclass(frozen=True)
class JoinName:
    """Boundary policy for allocating a new identity inside the join transaction."""

    default_role: str
    role: str | None
    focus: str | None

    def base(self, name: str | None, kind: str, tool: str | None, *, exists: bool) -> str:
        """Validate the requested base, respecting existing legacy identities."""
        validate_tool(kind, tool)
        prefix = _prefix(kind, tool)
        parsed = _BASE.fullmatch(name.lower()) if name and name.isascii() else None
        role = self.role if self.role in ROLES else parsed[2] if parsed else self.default_role
        focus = self.focus if self.focus is not None else parsed[3] if parsed else None
        if focus is not None and focus.isascii():
            focus = focus.lower()
        base = f"{prefix}-{role}"
        expected = base + (f"-{focus}" if focus is not None else "")
        chosen = name.lower() if name is not None else expected
        if name is not None and exists and (not parsed or parsed[1] != prefix):
            raise NameTaken()
        if chosen != expected or not safe_suggestion(expected) or self.role not in (None, role) or (name is not None and not parsed):
            raise self._error(prefix, role, expected, 32)
        return chosen

    def twin(self, chosen: str, n: int) -> str:
        """Check the full numbered name against the identity limit."""
        twin = f"{chosen}-{n}"
        if len(twin) > 32:
            prefix, role, *_ = chosen.split("-")
            raise self._error(prefix, role, chosen, 32 - len(str(n)) - 1)
        return twin

    def _error(self, prefix: str, role: str, expected: str, limit: int) -> InvalidInput:
        for candidate in (expected, f"{prefix}-{role}", f"{prefix}-lead"):
            if len(candidate) <= limit and safe_suggestion(candidate):
                return InvalidInput(reason="vague_name", suggestion=candidate)
        return InvalidInput(reason="vague_name", suggestion=f"{prefix}-lead")
