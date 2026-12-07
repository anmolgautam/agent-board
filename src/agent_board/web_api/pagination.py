"""Shared web API page schemas and pagination."""

import base64
from collections.abc import Callable, Mapping, Sequence
import hmac
from hashlib import sha256
import json
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field

from ..store_common import MAX_MESSAGE_BYTES, MAX_PAGE_SIZE
from ..store_threads import AllBoards, BoardScope
from .errors import ApiError

MAX_CURSOR_BYTES = 512
RESPONSE_BYTE_BUDGET = 512 * 1024

type CursorKey = tuple[int | str, ...]
type CursorFilters = Mapping[str, int | str | bool | None]
BoardFilter = Annotated[str, Field(max_length=MAX_MESSAGE_BYTES)]


class PageQuery(BaseModel):
    """Exclusive cursor and bounded item limit common to list endpoints."""

    model_config = ConfigDict(extra="forbid")

    before: str | None = Field(default=None, max_length=MAX_CURSOR_BYTES)
    limit: int = Field(default=20, ge=1, le=MAX_PAGE_SIZE)


class BoardPageQuery(PageQuery):
    """Page parameters with an optional literal channel key."""

    board: BoardFilter | None = None


class Page[Item](BaseModel):
    """A page of complete items and its exclusive continuation, if any."""

    items: list[Item]
    next_cursor: str | None

    @classmethod
    def from_rows[Key](cls, rows: Sequence[tuple[Key, Item]], next_cursor: str | None) -> Self:
        """Build the concrete page from ordered key and item pairs."""
        return cls(items=[item for _, item in rows], next_cursor=next_cursor)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _base64(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def visibility_fingerprint(scope: BoardScope) -> str:
    """Return a stable fingerprint for the exact authorized board set."""
    return sha256(_json(None if isinstance(scope, AllBoards) else sorted(scope.channels))).hexdigest()


class CursorCodec:
    """Sign exclusive page keys for one process generation."""

    def __init__(self, key: bytes, generation: str) -> None:
        self._key = key
        self._generation = generation

    def _sign(self, payload: bytes, endpoint: str, filters: CursorFilters, direction: str, visibility: str) -> bytes:
        context = _json([self._generation, endpoint, dict(filters), direction, visibility])
        return _base64(hmac.digest(self._key, context + b"." + payload, "sha256"))

    def encode(self, *, endpoint: str, filters: CursorFilters, direction: str, visibility: str, key: CursorKey) -> str:
        """Encode a last key bound to the endpoint, filters, direction and visibility."""
        payload = _base64(_json(key))
        signature = self._sign(payload, endpoint, filters, direction, visibility)
        cursor = payload + b"." + signature
        if len(cursor) > MAX_CURSOR_BYTES:
            raise ApiError("response_too_large")
        return cursor.decode("ascii")

    def decode(self, cursor: str, *, endpoint: str, filters: CursorFilters, direction: str, visibility: str) -> CursorKey:
        """Verify a page cursor against the current request and return its last key."""
        if not cursor or len(cursor) > MAX_CURSOR_BYTES or not cursor.isascii():
            raise ApiError("invalid_cursor")
        payload, separator, signature = cursor.encode("ascii").partition(b".")
        if not separator or not hmac.compare_digest(signature, self._sign(payload, endpoint, filters, direction, visibility)):
            raise ApiError("invalid_cursor")
        try:
            raw = base64.b64decode(payload + b"=" * (-len(payload) % 4), altchars=b"-_", validate=True)
            key = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ApiError("invalid_cursor") from None
        if _base64(raw) != payload or not isinstance(key, list) or not key or any(type(part) not in (int, str) for part in key):
            raise ApiError("invalid_cursor")
        return tuple(key)

    def page[Key: (int, str)](
        self, *, scope: BoardScope, endpoint: str, filters: CursorFilters, direction: str,
        before: str | None, key_type: type[Key],
    ) -> tuple[Key | None, Callable[[Key], str]]:
        """Verify the current page key and return a signer bound to the same request."""
        visibility = visibility_fingerprint(scope)

        def sign(key: Key) -> str:
            return self.encode(endpoint=endpoint, filters=filters, direction=direction, visibility=visibility, key=(key,))

        if before is None:
            return None, sign
        key = self.decode(before, endpoint=endpoint, filters=filters, direction=direction, visibility=visibility)
        if len(key) != 1 or type(key[0]) is not key_type:
            raise ApiError("invalid_cursor")
        if isinstance(key[0], int) and not 0 < key[0] < 2**63:
            raise ApiError("invalid_cursor")
        return key[0], sign


def fit_page[Item, ResponseModel: BaseModel](
    items: Sequence[Item],
    *,
    limit: int,
    cursor_for: Callable[[Item], str],
    build: Callable[[list[Item], str | None], ResponseModel],
    byte_budget: int = RESPONSE_BYTE_BUDGET,
) -> ResponseModel:
    """Build the longest bounded prefix of already projected items that fits the response.

    Supply up to one row past the limit to signal continuation. The builder receives
    items in scan order and may change their display order. It must keep the envelope
    fields besides the item list and cursor constant.
    """
    size = min(limit, len(items))
    # Use the cursor-free envelope as a lower bound. Its size grows with each
    # full item, while cursor length may vary by item.
    low, high = 0, size
    while low < high:
        midpoint = (low + high + 1) // 2
        candidate = build(list(items[:midpoint]), None)
        if len(candidate.model_dump_json(by_alias=True).encode("utf-8")) <= byte_budget:
            low = midpoint
        else:
            high = midpoint - 1

    for count in range(low, 0, -1):
        cursor = cursor_for(items[count - 1]) if count < len(items) else None
        model = build(list(items[:count]), cursor)
        if len(model.model_dump_json(by_alias=True).encode("utf-8")) <= byte_budget:
            return model

    if not items:
        empty = build([], None)
        if len(empty.model_dump_json(by_alias=True).encode("utf-8")) <= byte_budget:
            return empty
    raise ApiError("response_too_large")
