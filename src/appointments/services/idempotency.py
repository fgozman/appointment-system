"""Idempotent creating POSTs (SPEC 10.1): same key + same body within 24 h returns the
stored response; same key + different request → `idempotency_mismatch`."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import IdempotencyKey

KEY_LIFETIME = timedelta(hours=24)


class IdempotencyMismatchError(Exception):
    pass


class IdempotencyKeyTakenError(Exception):
    """A concurrent request with the same key stored its response first."""


@dataclass(frozen=True)
class IdempotentRequest:
    key: uuid.UUID
    method: str
    path: str
    body_hash: bytes


@dataclass(frozen=True)
class StoredResponse:
    status: int
    body: dict[str, Any]


def body_hash(body: dict[str, Any]) -> bytes:
    """Hash of the parsed body: formatting and key order do not matter."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).digest()


async def find(
    conn: AsyncConnection, request: IdempotentRequest, now: datetime
) -> StoredResponse | None:
    """RLS scopes keys to the current company."""
    row = (
        await conn.execute(select(IdempotencyKey).where(IdempotencyKey.key == request.key))
    ).one_or_none()
    if row is None:
        return None
    if row.created_at <= now - KEY_LIFETIME:
        await conn.execute(delete(IdempotencyKey).where(IdempotencyKey.id == row.id))
        return None
    if (row.method, row.path, row.request_hash) != (
        request.method,
        request.path,
        request.body_hash,
    ):
        raise IdempotencyMismatchError
    return StoredResponse(row.response_status, row.response_body)


async def save(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    request: IdempotentRequest,
    response: StoredResponse,
    now: datetime,
) -> None:
    """Raises `IdempotencyKeyTakenError` when a concurrent first use of the key committed
    first (the insert waits for it); the caller rolls back and replays its response."""
    statement = (
        insert(IdempotencyKey)
        .values(
            company_id=company_id,
            key=request.key,
            method=request.method,
            path=request.path,
            request_hash=request.body_hash,
            response_status=response.status,
            response_body=response.body,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["company_id", "key"])
        .returning(IdempotencyKey.id)
    )
    if await conn.scalar(statement) is None:
        raise IdempotencyKeyTakenError
