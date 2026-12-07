"""Stable display colours for agent names. Nothing here is stored."""

from collections.abc import Iterable
from html import escape
import re

SLOTS = 16
_OFFSET = 0x811C9DC5
_PRIME = 0x01000193
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_TEAM = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
_MENTION = re.compile(
    r"(?<![\w@])@(team:[A-Za-z0-9_-]+|[A-Za-z0-9][A-Za-z0-9_-]*)",
    re.ASCII | re.IGNORECASE,
)
_ROLES = frozenset({"lead", "coordinator"})


def slot(name: str) -> int:
    """Return the palette slot for an agent name. ``owner`` is not hashed."""
    canonical = name.lower()
    hash_value = _OFFSET
    for byte in canonical.encode("ascii"):
        hash_value = ((hash_value ^ byte) * _PRIME) & 0xFFFFFFFF
    return hash_value % SLOTS


def colour_class(name: str) -> str:
    """Return the class suffix for a real agent, or nothing for owner and blank."""
    if not name or name.lower() == "owner":
        return ""
    return f" ac ac-{slot(name)}"


def mention(token: str, *, known: frozenset[str] = frozenset(), structured: bool = False) -> str | None:
    """Return a pill for one mention token, or None when the text must stay plain.

    ``structured`` is for a validated ask target. Free text never pills ``coordinator:<team>`` as one
    token, because the thread rule does not match that form.
    """
    key = token.lower()
    shown = "@" + escape(token)
    if key == "owner":
        return f'<span class="mn owner">{shown}</span>'
    if _is_role(key, structured=structured):
        return f'<span class="mn role">{shown}</span>'
    if _NAME.fullmatch(key) and key in known:
        return f'<span class="mn ac ac-{slot(key)}">{shown}</span>'
    return None


def _is_role(key: str, *, structured: bool) -> bool:
    """Return whether ``key`` is a whole role token, not merely a prefix."""
    if key in _ROLES:
        return True
    prefix, separator, name = key.partition(":")
    if separator != ":" or len(name) > 32 or _TEAM.fullmatch(name) is None:
        return False
    return prefix == "team" or (structured and prefix == "coordinator")


def mention_or_text(token: str, *, known: frozenset[str] = frozenset(), structured: bool = False) -> str:
    """Return a pill, or the escaped ``@token`` when the token is not a known name or role."""
    pill = mention(token, known=known, structured=structured)
    return pill if pill is not None else "@" + escape(token)


def name_tag(name: str, *, element: str = "span", base: str = "nm") -> str:
    """Return an escaped name. Owner and blank names get no agent colour."""
    classes = f"{base}{colour_class(name)}".strip()
    attr = f' class="{classes}"' if classes else ""
    return f"<{element}{attr}>{escape(name)}</{element}>"


def bold_actor(name: str | None, *, fallback: str = "System") -> str:
    """Return a coloured bold name, or a plain bold fallback when there is no actor."""
    if not name:
        return f"<b>{escape(fallback)}</b>"
    return name_tag(name, element="b", base="")


def known_names(values: Iterable[str | None]) -> frozenset[str]:
    """Return the lowercase names a page has already loaded."""
    return frozenset(value.lower() for value in values if value)


def colour_mentions(escaped: str, known: frozenset[str]) -> str:
    """Replace mentions in already-escaped text. The token alphabet is unchanged by escaping."""

    def replace(match: re.Match[str]) -> str:
        pill = mention(match.group(1), known=known)
        return pill if pill is not None else match.group(0)

    return _MENTION.sub(replace, escaped)
