"""Catalogue reads and writes: categories, services, resources (SPEC 10.2 Admin).

Queries never filter by company themselves: row-level security on `app.company_id`
(set from the principal) is what limits them to one tenant.
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Resource, Service, ServiceCategory


async def list_resources(conn: AsyncConnection) -> list[dict[str, Any]]:
    rows = await conn.execute(select(Resource).order_by(Resource.name, Resource.id))
    return [dict(r) for r in rows.mappings()]


async def list_service_categories(conn: AsyncConnection) -> list[dict[str, Any]]:
    rows = await conn.execute(
        select(ServiceCategory).order_by(ServiceCategory.sort_order, ServiceCategory.id)
    )
    return [dict(r) for r in rows.mappings()]


async def get_service(conn: AsyncConnection, service_id: uuid.UUID) -> dict[str, Any] | None:
    row = (await conn.execute(select(Service).where(Service.id == service_id))).mappings()
    found = row.one_or_none()
    return None if found is None else dict(found)
