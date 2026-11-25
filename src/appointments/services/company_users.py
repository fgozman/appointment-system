"""Company user accounts (SPEC 10.2 users, Flow E 5, BR-23): invitations through the IdP.

Runs on either the tenant connection (`app_api`, RLS) or the platform connection.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import CompanyUser
from appointments.errors import already_exists
from appointments.ports.identity_provider import IdentityProviderPort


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
                roles=roles,
                status="invited",
                invited_at=now,
                created_at=now,
                updated_at=now,
            )
            .returning(CompanyUser)
        )
    ).mappings()
    return dict(row.one())
