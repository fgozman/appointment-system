"""API key lifecycle (SPEC 10.4, BR-23): create, rotate with grace period, revoke.

Keys are returned once and stored only as SHA-256 hashes.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.auth.principal import Principal
from appointments.db.models import ApiKey
from appointments.domain.api_keys import ApiKeyKind, generate_api_key
from appointments.errors import AppError, not_found
from appointments.ports.random import RandomSource
from appointments.services import security_events

DEFAULT_LIFETIME = timedelta(days=365)
MAX_LIFETIME = timedelta(days=730)
PUBLISHABLE_SCOPES = frozenset({"conversation"})


@dataclass(frozen=True)
class KeyRequest:
    name: str
    kind: ApiKeyKind
    scopes: list[str]
    allowed_origins: list[str]
    expires_at: datetime | None


def _invalid(detail: str) -> AppError:
    return AppError(422, "invalid_request", detail)


def check_request(request: KeyRequest, creator_scopes: frozenset[str], now: datetime) -> datetime:
    """BR-23 rules beyond the schema; returns the effective expiry."""
    scopes = set(request.scopes)
    if not scopes <= creator_scopes:
        raise _invalid("key scopes must be a subset of the creator's scopes")
    if request.kind == "publishable":
        if scopes != PUBLISHABLE_SCOPES:
            raise _invalid("publishable keys carry only the conversation scope")
        if not request.allowed_origins:
            raise _invalid("publishable keys need at least one allowed origin")
    elif request.allowed_origins:
        raise _invalid("allowed_origins applies to publishable keys only")
    expires_at = request.expires_at or now + DEFAULT_LIFETIME
    if expires_at <= now:
        raise _invalid("expires_at must be in the future")
    if expires_at > now + MAX_LIFETIME:
        raise _invalid("expires_at may be at most 730 days ahead")
    return expires_at


async def _insert(
    conn: AsyncConnection,
    random: RandomSource,
    principal: Principal,
    request: KeyRequest,
    expires_at: datetime,
    now: datetime,
    rotated_from_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    generated = generate_api_key(random, request.kind)
    row = (
        await conn.execute(
            insert(ApiKey)
            .values(
                company_id=principal.company_id,
                name=request.name,
                kind=request.kind,
                key_id=generated.key_id,
                key_hash=generated.key_hash,
                scopes=sorted(request.scopes),
                allowed_origins=request.allowed_origins,
                expires_at=expires_at,
                created_by=principal.record_id,
                rotated_from_id=rotated_from_id,
                created_at=now,
            )
            .returning(ApiKey)
        )
    ).mappings()
    return {**dict(row.one()), "key": generated.key}


async def create(
    conn: AsyncConnection,
    random: RandomSource,
    principal: Principal,
    source_ip: str | None,
    request: KeyRequest,
    now: datetime,
) -> dict[str, Any]:
    expires_at = check_request(request, principal.scopes, now)
    key = await _insert(conn, random, principal, request, expires_at, now)
    event = security_events.by(
        principal,
        "api_key_created",
        principal.company_id,
        source_ip,
        api_key_id=str(key["id"]),
        kind=request.kind,
        scopes=key["scopes"],
    )
    await security_events.record(conn, event, now)
    return key


async def _locked(conn: AsyncConnection, api_key_id: uuid.UUID) -> dict[str, Any]:
    row = (
        await conn.execute(select(ApiKey).where(ApiKey.id == api_key_id).with_for_update())
    ).mappings()
    found = row.one_or_none()
    if found is None:
        raise not_found()
    return dict(found)


async def rotate(
    conn: AsyncConnection,
    random: RandomSource,
    principal: Principal,
    source_ip: str | None,
    api_key_id: uuid.UUID,
    grace: timedelta,
    now: datetime,
) -> dict[str, Any]:
    """New key with the same settings; the old one stays valid for `grace`."""
    old = await _locked(conn, api_key_id)
    if old["revoked_at"] is not None or old["expires_at"] <= now:
        raise AppError(409, "invalid_transition", "only active keys can be rotated")
    request = KeyRequest(old["name"], old["kind"], old["scopes"], old["allowed_origins"], None)
    expires_at = check_request(request, principal.scopes, now)
    new = await _insert(
        conn, random, principal, request, expires_at, now, rotated_from_id=old["id"]
    )
    await conn.execute(
        update(ApiKey)
        .where(ApiKey.id == old["id"])
        .values(expires_at=min(old["expires_at"], now + grace))
    )
    event = security_events.by(
        principal,
        "api_key_rotated",
        principal.company_id,
        source_ip,
        api_key_id=str(new["id"]),
        rotated_from_id=str(old["id"]),
        grace_hours=grace.total_seconds() / 3600,
    )
    await security_events.record(conn, event, now)
    return new


async def revoke(
    conn: AsyncConnection,
    principal: Principal,
    source_ip: str | None,
    api_key_id: uuid.UUID,
    now: datetime,
) -> None:
    """Revoke at once; revoking a revoked key changes nothing."""
    key = await _locked(conn, api_key_id)
    if key["revoked_at"] is not None:
        return
    await conn.execute(update(ApiKey).where(ApiKey.id == api_key_id).values(revoked_at=now))
    event = security_events.by(
        principal, "api_key_revoked", principal.company_id, source_ip, api_key_id=str(api_key_id)
    )
    await security_events.record(conn, event, now)


async def list_keys(
    conn: AsyncConnection, limit: int, after: tuple[Any, ...] | None
) -> list[dict[str, Any]]:
    query = select(ApiKey).order_by(ApiKey.created_at.desc(), ApiKey.id.desc()).limit(limit)
    if after is not None:
        query = query.where(tuple_(ApiKey.created_at, ApiKey.id) < tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]
