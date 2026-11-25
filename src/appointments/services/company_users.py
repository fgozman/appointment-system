"""Company user accounts (SPEC 10.2 users, Flow E 5, BR-23): invitations through the IdP.

Runs on either the tenant connection (`app_api`, RLS) or the platform connection.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.auth.principal import Principal
from appointments.db.models import CompanyUser
from appointments.errors import AppError, already_exists, not_found
from appointments.ports.identity_provider import IdentityProviderPort
from appointments.services import security_events


async def invite(
    conn: AsyncConnection,
    idp: IdentityProviderPort,
    *,
    company_id: uuid.UUID,
    organization_id: str,
    email: str,
    roles: list[str],
    now: datetime,
) -> dict[str, Any]:
    """The IdP creates the account and emails the invitation; the row starts `invited`."""
    exists = await conn.scalar(
        select(func.count())
        .select_from(CompanyUser)
        .where(CompanyUser.company_id == company_id, CompanyUser.email == email)
    )
    if exists:
        raise already_exists("a user with this email already exists in the company")
    subject = await idp.invite_user(organization_id, email, roles)
    row = (
        await conn.execute(
            insert(CompanyUser)
            .values(
                company_id=company_id,
                idp_subject=subject,
                email=email,
                roles=sorted(roles),
                status="invited",
                invited_at=now,
                created_at=now,
                updated_at=now,
            )
            .returning(CompanyUser)
        )
    ).mappings()
    return dict(row.one())


ADMIN = "company_admin"


def _is_active_admin(user: dict[str, Any]) -> bool:
    return user["status"] == "active" and ADMIN in user["roles"]


async def list_users(
    conn: AsyncConnection, limit: int, after: tuple[Any, ...] | None
) -> list[dict[str, Any]]:
    query = select(CompanyUser).order_by(CompanyUser.email, CompanyUser.id).limit(limit)
    if after is not None:
        query = query.where(tuple_(CompanyUser.email, CompanyUser.id) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def _locked(conn: AsyncConnection, user_id: uuid.UUID) -> dict[str, Any]:
    row = (
        await conn.execute(select(CompanyUser).where(CompanyUser.id == user_id).with_for_update())
    ).mappings()
    found = row.one_or_none()
    if found is None:
        raise not_found()
    return dict(found)


async def _guard_last_admin(conn: AsyncConnection, user: dict[str, Any]) -> None:
    """Refuse a change that leaves the company without an active admin (Flow E 7).

    Locks the active admin rows so two concurrent demotions cannot both pass."""
    if not _is_active_admin(user):
        return
    admins = await conn.execute(
        select(CompanyUser.id)
        .where(CompanyUser.status == "active", CompanyUser.roles.contains([ADMIN]))
        .with_for_update()
    )
    if len(admins.all()) <= 1:
        raise AppError(422, "last_admin", "the company needs at least one active company_admin")


async def change(
    conn: AsyncConnection,
    idp: IdentityProviderPort,
    principal: Principal,
    source_ip: str | None,
    user_id: uuid.UUID,
    *,
    roles: list[str] | None,
    status: str | None,
    now: datetime,
) -> dict[str, Any]:
    user = await _locked(conn, user_id)
    after = {**user, "roles": roles or user["roles"], "status": status or user["status"]}
    if status == "active" and user["status"] == "invited":
        raise AppError(409, "invalid_transition", "invited users become active at first sign-in")
    if not _is_active_admin(after):
        await _guard_last_admin(conn, user)

    events: list[tuple[str, dict[str, Any]]] = []
    subject = user["idp_subject"]
    if roles is not None and sorted(roles) != sorted(user["roles"]):
        await idp.set_roles(subject, roles)
        events.append(("user_roles_changed", {"from": user["roles"], "to": sorted(roles)}))
    if status == "disabled" and user["status"] != "disabled":
        await idp.disable_user(subject)
        events.append(("user_disabled", {}))
    if status == "active" and user["status"] == "disabled":
        await idp.enable_user(subject)
        events.append(("user_enabled", {}))

    if events:
        await conn.execute(
            update(CompanyUser)
            .where(CompanyUser.id == user_id)
            .values(roles=sorted(after["roles"]), status=after["status"], updated_at=now)
        )
    for event_type, detail in events:
        event = security_events.by(
            principal, event_type, user["company_id"], source_ip, user_id=str(user_id), **detail
        )
        await security_events.record(conn, event, now)
    return await _locked(conn, user_id)


async def remove(
    conn: AsyncConnection,
    idp: IdentityProviderPort,
    principal: Principal,
    source_ip: str | None,
    user_id: uuid.UUID,
    organization_id: str,
    now: datetime,
) -> None:
    """Leave the organization and disable the account; the row stays for the audit trail
    (API keys reference their creator)."""
    user = await _locked(conn, user_id)
    await _guard_last_admin(conn, user)
    await idp.remove_member(organization_id, user["idp_subject"])
    await idp.disable_user(user["idp_subject"])
    await conn.execute(
        update(CompanyUser)
        .where(CompanyUser.id == user_id)
        .values(status="disabled", updated_at=now)
    )
    event = security_events.by(
        principal, "user_removed", user["company_id"], source_ip, user_id=str(user_id)
    )
    await security_events.record(conn, event, now)
