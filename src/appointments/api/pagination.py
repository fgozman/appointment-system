"""Cursor pagination (SPEC 10.1): `cursor` + `limit` (default 50, max 200) → `next_cursor`.

Cursors are opaque base64url JSON of the last item's sort key (keyset pagination), so
pages stay stable when rows are inserted before the cursor.
"""

import base64
import binascii
import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel

from appointments.api.errors import ApiError

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size (max 200)")]
Cursor = Annotated[str | None, Query(description="`next_cursor` of the previous page")]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


def encode_cursor(key: Sequence[Any]) -> str:
    raw = json.dumps([str(v) if isinstance(v, uuid.UUID) else v for v in key])
    return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()


def decode_cursor(cursor: str | None, types: tuple[type, ...]) -> tuple[Any, ...] | None:
    """The sort key encoded in `cursor`, converted to `types`; 422 when malformed."""
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        values = json.loads(raw)
        if not isinstance(values, list) or len(values) != len(types):
            raise ValueError("wrong shape")
        return tuple(_convert(t, v) for t, v in zip(types, values, strict=True))
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        raise ApiError(422, "invalid_request", "Malformed cursor") from None


def _convert(target: type, value: Any) -> Any:
    if target is uuid.UUID:
        return uuid.UUID(value)
    if target is datetime:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("expected an offset")
        return parsed
    if target is int and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError("expected an integer")
    if target is str and not isinstance(value, str):
        raise ValueError("expected a string")
    return value


def page[T](rows: list[T], limit: int, key: Any) -> tuple[list[T], str | None]:
    """Split `limit + 1` fetched rows into a page and the cursor of the next one."""
    if len(rows) <= limit:
        return rows, None
    items = rows[:limit]
    return items, encode_cursor(key(items[-1]))
