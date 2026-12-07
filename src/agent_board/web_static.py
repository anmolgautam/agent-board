"""Load the packaged React build once at listener startup."""

from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
import logging
import re

from starlette.responses import Response

_LOG = logging.getLogger(__name__)
_HASHED = re.compile(r"[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,}\.[a-z0-9]+(?:\.map)?")
_IMMUTABLE = "private, max-age=31536000, immutable"
_TYPES = {
    "css": "text/css",
    "js": "text/javascript",
    "mjs": "text/javascript",
    "map": "application/json",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "otf": "font/otf",
    "png": "image/png",
    "ico": "image/vnd.microsoft.icon",
    "svg": "image/svg+xml",
    "webp": "image/webp",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "avif": "image/avif",
    "gif": "image/gif",
}
_EXTENSIONS = tuple("." + suffix for suffix in _TYPES)


@dataclass(frozen=True)
class Asset:
    """One local build resource with its media type and cache policy."""

    content: bytes
    media_type: str
    cache: str = "no-store"

    def response(self) -> Response:
        """Create a response after the owner cookie has been verified."""
        return Response(self.content, media_type=self.media_type, headers={"Cache-Control": self.cache, "Vary": "Cookie"})


def _linked(item: Traversable) -> bool:
    # Traversable includes virtual resources and does not require is_symlink.
    check = getattr(item, "is_symlink", None)
    return callable(check) and bool(check())


def load_build() -> dict[str, Asset]:
    """Read the static bundle independently of cwd, falling back on incomplete installs."""
    root = files("agent_board").joinpath("web_dist")
    try:
        index, theme, assets = root.joinpath("index.html"), root.joinpath("theme-init.js"), root.joinpath("assets")
        if any(_linked(item) for item in (root, assets, index, theme)) or not index.is_file() or not theme.is_file():
            _LOG.warning("web_dist_missing")
            return {}
        html = index.read_bytes()
        build = {"/index.html": Asset(html, "text/html"), "/theme-init.js": Asset(theme.read_bytes(), _TYPES["js"])}
        skipped = 0
        for item in assets.iterdir():
            media_type = _TYPES.get(item.name.rpartition(".")[2].lower())
            if not media_type or item.name.startswith(".") or _linked(item) or not item.is_file():
                skipped += 1
                continue
            cache = _IMMUTABLE if _HASHED.fullmatch(item.name) else "no-store"
            build["/assets/" + item.name] = Asset(item.read_bytes(), media_type, cache)
        if skipped:
            _LOG.warning("web_dist_skipped count=%d", skipped)
        refs = re.findall(r'(?:src|href)="([^"]+)"', html.decode("utf-8"))
        if any(p.startswith("/assets/") and p.endswith(".js") for p in refs) and all(p in build and build[p].content for p in refs):
            return build
    except (OSError, UnicodeDecodeError):
        pass
    _LOG.warning("web_dist_missing")
    return {}


def asset_path(path: str) -> bool:
    """Keep requests for missing assets out of the HTML fallback."""
    return path == "/assets" or path.startswith("/assets/") or path.lower().endswith(_EXTENSIONS)
