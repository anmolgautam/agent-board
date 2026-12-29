"""Agent Board's storage and workflow primitives."""

from functools import cache
from hashlib import sha256
from pathlib import Path

BUILD_HEADER = "Agent-Board-Build"
# The version of the board tools that a chat started with. The server does not read it yet.
TOOLS_HEADER = "Agent-Board-Tools"


@cache
def build_id() -> str:
    """Fingerprint installed Python sources and skill assets once per process."""
    root = Path(__file__).parent
    digest = sha256()
    try:
        skill = root / "skill"
        assets = (
            *skill.glob("*.md"),
            *skill.glob("references/*.md"),
            *skill.glob("scripts/*.sh"),
        )
        sources = sorted((*root.rglob("*.py"), *assets))
        if not sources:
            return "unknown"
        for source in sources:
            digest.update(source.relative_to(root).as_posix().encode("utf-8", "surrogateescape"))
            digest.update(b"\0")
            digest.update(sha256(source.read_bytes()).digest())
    except OSError:
        return "unknown"
    return digest.hexdigest()[:16]
