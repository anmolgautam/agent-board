"""Detect the host window from a supplied environment mapping without selecting an actor."""

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib

from .agent_kinds import KINDS as _KINDS
from .errors import BoardError, InvalidInput

# Vendors whose window id is proven stable and distinct for a helper (join spec §2, OJ-1/OJ-2).
# Empty in production: J0 has proven no host. Tests may monkeypatch it in-process only; no
# environment variable, file, argument, flag or persisted setting reads or changes it.
_ELIGIBLE: frozenset[str] = frozenset()


# Join spec §3: (kind, marker variable, required marker value or None for any nonempty value,
# window id candidate variable or None). Cursor IDE has no known marker.
_MARKERS: tuple[tuple[str, str, str | None, str | None], ...] = (
    ("claude", "CLAUDECODE", None, "CLAUDE_CODE_SESSION_ID"),
    ("codex", "CODEX_THREAD_ID", None, "CODEX_THREAD_ID"),
    ("cursor", "CURSOR_AGENT", "1", None),
    ("opencode", "OPENCODE_SESSION_ID", None, "OPENCODE_SESSION_ID"),
)

_DOMAIN = "agent-board/window"
_KEY_HEX = 32


class KindMismatch(BoardError):
    """A requested kind conflicts with the kind the host markers name."""

    code = "kind_mismatch"


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """What the supplied environment says about the host window.

    ``key`` is a domain-separated digest of the vendor window id, never the raw id. ``eligible``
    means implicit acting may use the key; it is never true with the empty production allow-list.
    """

    kind: str | None
    key: str | None = field(repr=False)
    eligible: bool
    ambiguous: bool


def detect_window(env: Mapping[str, str], requested_kind: str | None = None) -> WindowInfo:
    """Read host markers from ``env`` only, never from the process environment or files.

    One marker supplies the kind and, with a nonempty candidate id, the key. Several markers are
    ambiguous: no key, never eligible, and only a requested kind among them names the kind. A
    requested kind that conflicts with the markers raises ``KindMismatch``; one outside the board
    kinds raises ``InvalidInput``.
    """
    if requested_kind == "grok":
        requested_kind = "cursor"
    if requested_kind is not None and requested_kind not in _KINDS:
        raise InvalidInput()
    found = [(kind, candidate) for kind, marker, value, candidate in _MARKERS if _present(env, marker, value)]
    if len(found) > 1 and requested_kind != "opencode":
        # A chat started from an OpenCode shell inherits that shell's marker. Its own marker decides.
        found = [entry for entry in found if entry[0] != "opencode"]
    detected = tuple(kind for kind, _ in found)
    if requested_kind is not None and detected and requested_kind not in detected:
        raise KindMismatch(detected=",".join(detected), requested=requested_kind)
    if len(found) != 1:
        return WindowInfo(kind=requested_kind, key=None, eligible=False, ambiguous=len(found) > 1)
    kind, candidate = found[0]
    raw = env.get(candidate, "") if candidate is not None else ""
    key = _key(kind, raw) if raw else None
    return WindowInfo(kind=kind, key=key, eligible=key is not None and kind in _ELIGIBLE, ambiguous=False)


def _present(env: Mapping[str, str], marker: str, value: str | None) -> bool:
    current = env.get(marker)
    if not current:
        return False
    return value is None or current == value


def _key(kind: str, raw: str) -> str | None:
    """Digest the id, or None when it is not valid UTF-8 (a surrogate-escaped POSIX value)."""
    try:
        material = f"{_DOMAIN}\0{kind}\0{raw}".encode()
    except UnicodeEncodeError:
        # Treated as a missing id: no key, nothing raised, the value is neither kept nor logged.
        return None
    return hashlib.sha256(material).hexdigest()[:_KEY_HEX]
