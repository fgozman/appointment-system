"""Platform company administration (SPEC 10.2 Platform, Flow E 2-3, BR-19, BR-20).

Runs as `app_platform`, which can read companies, company users and security events only.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, tuple_, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.auth.principal import Principal
from appointments.db.errors import UNIQUE_VIOLATION, sqlstate
from appointments.db.models import Company
from appointments.errors import AppError, already_exists, not_found
from appointments.ports.identity_provider import IdentityProviderPort
from appointments.services import company_users, security_events


async def create(
    conn: AsyncConnection,
    idp: IdentityProviderPort,
    principal: Principal,
    source_ip: str | None,
    *,
    name: str,
    slug: str,
    time_zone: str,
    default_language: str,
    admin_email: str,
    now: datetime,
) -> dict[str, Any]:
    """Company row first (slug uniqueness before any IdP call), then organization and
    invitation; any failure rolls the whole transaction back."""
    try:
        async with conn.begin_nested():
            result = await conn.execute(
                insert(Company)
                .values(
                    name=name,
                    slug=slug,
                    time_zone=time_zone,
                    default_language=default_language,
                    created_at=now,
                    updated_at=now,
                )
                .returning(Company.id)
            )
            company_id: uuid.UUID = result.scalar_one()
    except DBAPIError as error:
        if sqlstate(error) == UNIQUE_VIOLATION:
            raise already_exists("slug is taken") from None
        raise
    org_id = await idp.create_organization(name, slug)
    await conn.execute(
        update(Company).where(Company.id == company_id).values(idp_organization_id=org_id)
    )
    await security_events.record(
        conn,
        security_events.by(principal, "company_created", company_id, source_ip, slug=slug),
        now,
    )
    await invite_admin(conn, idp, principal, source_ip, company_id, admin_email, now)
    return await get(conn, company_id)


async def invite_admin(
    conn: AsyncConnection,
    idp: IdentityProviderPort,
    principal: Principal,
    source_ip: str | None,
    company_id: uuid.UUID,
    email: str,
    now: datetime,
) -> dict[str, Any]:
    company = await get(conn, company_id)
    if not company["idp_organization_id"]:
        raise AppError(409, "no_company", "the company has no identity provider organization")
    user = await company_users.invite(
        conn,
        idp,
        company_id=company_id,
        organization_id=company["idp_organization_id"],
        email=email,
        roles=["company_admin"],
        now=now,
    )
    event = security_events.by(
        principal,
        "user_invited",
        company_id,
        source_ip,
        user_id=str(user["id"]),
        roles=user["roles"],
    )
    await security_events.record(conn, event, now)
    return user


async def get(conn: AsyncConnection, company_id: uuid.UUID) -> dict[str, Any]:
    row = (await conn.execute(select(Company).where(Company.id == company_id))).mappings()
    found = row.one_or_none()
    if found is None:
        raise not_found()
    return dict(found)


async def list_all(
    conn: AsyncConnection, limit: int, after: tuple[Any, ...] | None
) -> list[dict[str, Any]]:
    query = select(Company).order_by(Company.slug, Company.id).limit(limit)
    if after is not None:
        query = query.where(tuple_(Company.slug, Company.id) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def update_details(
    conn: AsyncConnection, company_id: uuid.UUID, changes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    await get(conn, company_id)
    if changes:
        await conn.execute(
            update(Company).where(Company.id == company_id).values(**changes, updated_at=now)
        )
    return await get(conn, company_id)


async def set_status(
    conn: AsyncConnection,
    principal: Principal,
    source_ip: str | None,
    company_id: uuid.UUID,
    *,
    suspend: bool,
    reason: str | None,
    now: datetime,
) -> dict[str, Any]:
    """Suspend or reactivate; a no-op (no event) when already in that state."""
    company = await get(conn, company_id)
    target = "suspended" if suspend else "active"
    if company["status"] == target:
        return company
    await conn.execute(
        update(Company)
        .where(Company.id == company_id)
        .values(
            status=target,
            suspended_at=now if suspend else None,
            suspended_reason=reason if suspend else None,
            updated_at=now,
        )
    )
    event_type = "company_suspended" if suspend else "company_reactivated"
    detail = {"reason": reason} if reason else {}
    await security_events.record(
        conn, security_events.by(principal, event_type, company_id, source_ip, **detail), now
    )
    return await get(conn, company_id)
