"""Bearer identities and one-time owner login for the local HTTP server."""

from email.message import Message
from hashlib import sha256
from hmac import compare_digest, digest as hmac_digest
from http.cookies import CookieError, SimpleCookie
import json
import math
import re
import secrets
import sqlite3
from threading import Lock

from .errors import BoardError, NotAllowed
from .paths import LocalFiles, Paths
from .store_identity import Session, window
from .store import Agent, Store


class Unauthorized(BoardError):
    """A request lacks a valid credential."""

    code = "unauthorized"


class RotationFailed(BoardError):
    """The terminal credential change did not commit."""

    code = "rotation_failed"


class RotationPending(BoardError):
    """The committed terminal credential still needs local publication."""

    code = "rotation_pending"


_CODE_SECONDS = 60
_COOKIE_SECONDS = 30 * 24 * 60 * 60
_MAX_BROWSERS = 5
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _read_cookies(paths: Paths | None) -> list[tuple[str, float]]:
    raw = paths.owner_cookies() if paths else None
    if raw is None:
        return []
    try:
        records = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    if not isinstance(records, list) or len(records) > _MAX_BROWSERS:
        return []
    result = []
    for record in records:
        if not isinstance(record, list) or len(record) != 2:
            return []
        digest, issued = record
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            return []
        if not isinstance(issued, float) or not math.isfinite(issued):
            return []
        result.append((digest, issued))
    return result


def _committed_pending(store: Store, paths: Paths) -> str | None:
    pending = paths.pending_owner()
    if pending is None:
        return None
    try:
        store.owner_for_token(pending)
    except NotAllowed:
        token = paths.owner_token()
        if token is None:
            raise LocalFiles() from None
        store.owner_for_token(token)
        paths.discard_pending_owner()
        return None
    return pending


def _publish(paths: Paths) -> None:
    try:
        paths.save_owner_cookies("[]")
        paths.publish_pending_owner()
    except (LocalFiles, OSError):
        raise RotationPending() from None


def _recover_owner(store: Store, paths: Paths) -> str:
    token = paths.owner_token()
    pending = _committed_pending(store, paths)
    if pending is not None:
        try:
            _publish(paths)
        except RotationPending:
            raise LocalFiles() from None
        return pending
    if token is None:
        token = store.bootstrap_owner()
        paths.save_owner_token(token)
    return token


class RequestAuth:
    """Authenticate owner terminal requests and manage bounded browser access."""

    def __init__(self, store: Store, owner_token: str | None, *, paths: Paths | None = None) -> None:
        if owner_token is None:
            if paths is None:
                raise LocalFiles()
            owner_token = _recover_owner(store, paths)
        self._owner = store.owner_for_token(owner_token)
        self._store = store
        self._paths = paths
        self._cookie_key = self._key(owner_token)
        self._pending: tuple[bytes, float] | None = None
        self._cookies = _read_cookies(paths)
        self._lock = Lock()

    @staticmethod
    def _key(token: str) -> bytes:
        # Bind persisted entries to the current owner generation.
        return hmac_digest(token.encode("ascii"), b"board owner browser", "sha256")

    def _cookie_digest(self, value: str, port: int) -> str:
        return hmac_digest(self._cookie_key, f"{port}:{value}".encode("ascii"), "sha256").hex()

    def owner_for_proof(self, token: str) -> Agent:
        """Validate an owner terminal proof with a uniform failure code."""
        with self._lock:
            return self._validate_owner(token)

    def _validate_owner(self, token: str) -> Agent:
        paths = self._paths
        if paths is not None:
            replacement = _committed_pending(self._store, paths)
            if replacement is not None:
                self._finish_rotation(paths, replacement)
        try:
            return self._store.owner_for_token(token)
        except NotAllowed:
            raise Unauthorized() from None

    def _rotate(self, token: str) -> None:
        paths = self._paths
        if paths is None:
            raise LocalFiles()
        replacement = secrets.token_urlsafe(32)
        try:
            paths.stage_owner(replacement)
            self._store.rotate_owner(token, replacement)
        except (BoardError, sqlite3.Error, OSError):
            raise RotationFailed() from None
        self._finish_rotation(paths, replacement)

    def _finish_rotation(self, paths: Paths, replacement: str) -> None:
        self._pending = None
        self._cookies = []
        self._cookie_key = self._key(replacement)
        _publish(paths)

    def open(self, token: str, *, rotate: bool = False) -> str:
        """Issue a short-lived browser code after authenticating the terminal."""
        with self._lock:
            self._validate_owner(token)
            if rotate:
                self._rotate(token)
            code = secrets.token_urlsafe(32)
            self._pending = (sha256(code.encode("ascii")).digest(), self._store._clock.now())
            return code

    def exchange(self, code: str, *, port: int) -> str:
        """Consume the current browser code and persist a bounded cookie digest."""
        with self._lock:
            now = float(self._store._clock.now())
            if self._pending is None or not code.isascii():
                raise Unauthorized()
            digest, issued = self._pending
            if not issued <= now < issued + _CODE_SECONDS:
                self._pending = None
                raise Unauthorized()
            if not compare_digest(sha256(code.encode("ascii")).digest(), digest):
                raise Unauthorized()
            self._pending = None
            session = secrets.token_urlsafe(32)
            next_cookies = [(d, t) for d, t in self._cookies if t <= now < t + _COOKIE_SECONDS]
            next_cookies = [*next_cookies, (self._cookie_digest(session, port), now)][-_MAX_BROWSERS:]
            if self._paths is not None:
                self._paths.save_owner_cookies(json.dumps(next_cookies))
            self._cookies = next_cookies

        name = f"board_owner_{port}"
        cookie = SimpleCookie()
        cookie[name] = session
        cookie[name]["path"] = "/"
        cookie[name]["httponly"] = True
        cookie[name]["samesite"] = "Strict"
        cookie[name]["max-age"] = str(_COOKIE_SECONDS)
        return cookie[name].OutputString()

    def browser_owner(self, headers: Message, port: int) -> Agent:
        """Resolve the browser cookie for this listener."""
        cookie = SimpleCookie()
        try:
            for value in headers.get_all("Cookie", []):
                cookie.load(value)
        except CookieError as error:
            raise Unauthorized() from error
        name = f"board_owner_{port}"
        if name not in cookie or not cookie[name].value.isascii():
            raise Unauthorized()
        with self._lock:
            digest = self._cookie_digest(cookie[name].value, port)
            now = self._store._clock.now()
            for expected, issued in self._cookies:
                if compare_digest(digest, expected) and issued <= now < issued + _COOKIE_SECONDS:
                    return self._owner
            raise Unauthorized()


def session_proof(headers: Message) -> Session:
    """Decode the explicit window selector and bearer secret."""
    values = headers.get_all("Authorization", [])
    if len(values) != 1:
        raise Unauthorized()
    scheme, _, value = values[0].partition(" ")
    selector, separator, secret = value.partition(".")
    if scheme.lower() != "bearer" or not separator:
        raise Unauthorized()
    name, handle = window(selector)
    return Session(name, handle, secret)
