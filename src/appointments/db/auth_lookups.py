"""Calls to the SECURITY DEFINER auth lookups of migration 0005."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class CompanyStatus:
    company_id: uuid.UUID
    status: str


@dataclass(frozen=True)
class CompanyUserStatus:
    user_id: uuid.UUID
    status: str


@dataclass(frozen=True)
class ApiKeyRecord:
    api_key_id: uuid.UUID
    company_id: uuid.UUID
    key_hash: bytes
    kind: str
    scopes: tuple[str, ...]
    allowed_origins: tuple[str, ...]
    expires_at: datetime
    revoked_at: datetime | None
    company_status: str
    last_used_at: datetime | None


async def company_by_organization(
    conn: AsyncConnection, organization_id: str
) -> CompanyStatus | None:
    row = (
        await conn.execute(
            text("SELECT company_id, status FROM auth_company_by_organization(:o)"),
            {"o": organization_id},
        )
    ).one_or_none()
    return None if row is None else CompanyStatus(row.company_id, row.status)


async def company_user_seen(
    conn: AsyncConnection, company_id: uuid.UUID, idp_subject: str, seen_at: datetime
) -> CompanyUserStatus | None:
    row = (
        await conn.execute(
            text("SELECT user_id, status FROM auth_company_user(:c, :s, :t)"),
            {"c": company_id, "s": idp_subject, "t": seen_at},
        )
    ).one_or_none()
    return None if row is None else CompanyUserStatus(row.user_id, row.status)


async def api_key_by_key_id(conn: AsyncConnection, key_id: str) -> ApiKeyRecord | None:
    row = (await conn.execute(text("SELECT * FROM auth_api_key(:k)"), {"k": key_id})).one_or_none()
    if row is None:
        return None
    return ApiKeyRecord(
        api_key_id=row.api_key_id,
        company_id=row.company_id,
        key_hash=bytes(row.key_hash),
        kind=row.kind,
        scopes=tuple(row.scopes),
        allowed_origins=tuple(row.allowed_origins),
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        company_status=row.company_status,
        last_used_at=row.last_used_at,
    )


async def touch_api_key(conn: AsyncConnection, api_key_id: uuid.UUID, used_at: datetime) -> None:
    """Runs in the key's tenant transaction (RLS allows the update)."""
    await conn.execute(
        text("UPDATE api_keys SET last_used_at = :t WHERE id = :i"),
        {"t": used_at, "i": api_key_id},
    )
